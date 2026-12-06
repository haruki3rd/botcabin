# -*- coding: utf-8 -*-
"""codebuddy_driver.py —— CodeBuddy IDE 桌面驱动(v1:CDP 驱动第二个执行体)。

原理(全链验证):
  CodeBuddy IDE(VSCode fork/Electron)以 --remote-debugging-port 启动后,
  聊天面板在 webview iframe 的内层 frame(shell→frames[0])里。
  驱动流程:定位 shell target → 钻 frames[0] → 聚焦编辑器 → insertText
  → Enter 发送 → 轮询消息容器读回复。

与 WB 驱动(cdp_driver)的差异:
  - 端口 9223(WB 用 9222,两者可并存)
  - 聊天 DOM 在内层 frame,不在主文档
  - 发送用回车键(面板层叠,坐标点击不可靠)
  - 回复读取:轮询消息容器的最后一个非用户气泡(≠基线 → 新回复)
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import threading
import time
from pathlib import Path

from cdp_driver import _spawn_detached, _dbg  # 复用:脱离启动/日志

CB_PORT = 9223
CB_HOST = "127.0.0.1"  # 唯一允许的 CDP 地址(本机回环,常量)
CB_EXE_NAMES = ("CodeBuddy.exe", "CodeBuddy CN.exe")  # 国际版/国内版
CB_EXE_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/CodeBuddy" / "CodeBuddy.exe",
    Path.home() / "AppData/Local/Programs/CodeBuddy CN" / "CodeBuddy CN.exe",
    Path.home() / "AppData/Local/Programs/CodeBuddy CN" / "CodeBuddy.exe",
    Path(os.environ.get("ProgramFiles", "")) / "CodeBuddy CN" / "CodeBuddy CN.exe",
    Path(os.environ.get("ProgramFiles", "")) / "CodeBuddy CN" / "CodeBuddy.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "CodeBuddy CN" / "CodeBuddy.exe",
]
POLL_TIMEOUT = 180

# 回复净化(2026-11-29): chatMessageBox 容器里混着 UI 统计行,剥离后只留正文
import re as _re_mod

_STATS_LINE_RE = _re_mod.compile(
    r"^(TOKEN\s*(使用情况)?.*|输入 tokens.*|输出 tokens.*|缓存输入.*|"
    r"复制请求ID.*|回复统计.*|积分消耗.*|积分[:：]?.*|耗时[:：]?.*|"
    r"深度思考$|Agent 消息.*|消息 \d+.*|"
    r"模型$|Hy4\s*flash$|\d+\s*ms$|查看全部.*|展开.*|收起$|\d[\d,]*\s*tokens?$)",
    _re_mod.IGNORECASE)


def _clean_reply(val: str) -> str:
    """剥离消息容器里的 UI 统计行,只留对话正文。"""
    if not val:
        return val
    kept = [ln for ln in val.splitlines()
            if ln.strip() and not _STATS_LINE_RE.match(ln.strip())]
    return "\n".join(kept).strip()
_cb_lock = threading.Lock()


def _http_list() -> list:
    conn = http.client.HTTPConnection(CB_HOST, CB_PORT, timeout=5)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8"))
    conn.close()
    return pages


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(CB_HOST, CB_PORT, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


# 过渡/错误文案(轮询时跳过):服务端错误提示等,不是正常回复
# 过渡/错误文案(轮询时跳过)。v1.3.1 (2026-12-01 C1/C3 187s 实锤修复):
# 「已完成」移出 —— 它是任务完成后的**常驻徽章**(timeline 内持续显示),
# 不是过渡 toast; 留在表里会让每轮采集都判瞬态 → prev 永远重置 →
# 超时空收集(C2 偶发成功 = 那次 UI 恰未显示徽章)。
_TRANSIENT = ("准备中", "思考中", "加载中",
              "服务出现异常", "request illegal", "11140")


def _dbg_cb(msg: str) -> None:
    _dbg(msg)


# ---------- 进程/可执行发现 ----------

def _proc_image_path(name: str):
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.c_size_t(ctypes.sizeof(arr)),
                               ctypes.byref(cb)):
        return None
    for i in range(cb.value // ctypes.sizeof(ctypes.c_ulong)):
        pid = arr[i]
        if not pid:
            continue
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                if buf.value.lower().endswith("\\" + name.lower()):
                    return buf.value
        finally:
            k32.CloseHandle(h)
    return None


def cb_running() -> bool:
    return any(_proc_image_path(n) for n in CB_EXE_NAMES)


def _find_cb_exe():
    """CodeBuddy 可执行文件发现:进程路径 → 注册表卸载条目 → 常见路径兜底。"""
    for name in CB_EXE_NAMES:
        p = _proc_image_path(name)
        if p:
            return Path(p)
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for base in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                     r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                key = winreg.OpenKey(hive, base)
            except OSError:
                continue
            with key:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(key, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(key, sub) as sk:
                            display = (winreg.QueryValueEx(sk, "DisplayName")[0] or "")
                            if "codebuddy" not in display.lower():
                                continue
                            for vname in ("DisplayIcon", "InstallLocation"):
                                try:
                                    v = winreg.QueryValueEx(sk, vname)[0] or ""
                                except OSError:
                                    continue
                                cand = Path(v.strip('"').split(",")[0])
                                if cand.suffix.lower() == ".exe" and cand.exists():
                                    return cand
                    except OSError:
                        continue
    # 便携版/自定义目录:扫盘根浅层找 */CodeBuddy/CodeBuddy.exe
    import os
    for drive in ("C:\\", "D:\\", "E:\\"):
        if not os.path.isdir(drive):
            continue
        try:
            for d in os.listdir(drive):
                cand = os.path.join(drive, d, "CodeBuddy.exe")
                if os.path.isfile(cand):
                    return Path(cand)
                sub = os.path.join(drive, d, "CodeBuddy")
                if os.path.isdir(sub):
                    cand2 = os.path.join(sub, "CodeBuddy.exe")
                    if os.path.isfile(cand2):
                        return Path(cand2)
        except OSError:
            continue
    for c in CB_EXE_CANDIDATES:
        if c.exists():
            return c
    return None


def _kill_cb() -> None:
    import subprocess
    for name in CB_EXE_NAMES:
        subprocess.run(["taskkill", "/IM", name, "/F"],
                       capture_output=True, text=True, shell=False)


def _bring_to_front() -> None:
    """把 CodeBuddy 主窗口带到前台(按进程路径找窗口,标题无关)。"""
    import ctypes
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.c_size_t(ctypes.sizeof(arr)),
                               ctypes.byref(cb)):
        return
    pids = set()
    for i in range(cb.value // ctypes.sizeof(ctypes.c_ulong)):
        pid = arr[i]
        if not pid:
            continue
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                if "codebuddy" in buf.value.lower():
                    pids.add(pid)
        finally:
            k32.CloseHandle(h)
    if not pids:
        return

    proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    hit = []

    def _cb(hwnd, _lp):
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            title = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(hwnd, title, 128)
            hit.append((hwnd, bool(title.value.strip())))
        return 1

    user32.EnumWindows(proto(_cb), 0)
    titled = [h for h, t in hit if t]
    hwnds = titled or [h for h, _ in hit]
    if hwnds:
        user32.ShowWindow(hwnds[0], 9)  # SW_RESTORE
        time.sleep(0.2)
        user32.SetForegroundWindow(hwnds[0])
        time.sleep(0.3)


async def _dismiss_trust_dialog() -> None:
    """VSCode 工作区信任弹窗自动点「是」(如出现)。"""
    import websockets

    pages = _http_list()
    page = next((p for p in pages
                 if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
    if not page:
        return
    try:
        async with websockets.connect(page["webSocketDebuggerUrl"],
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": """
                    (() => {
                      const btn = [...document.querySelectorAll('button')]
                        .find(b => (b.textContent || '').trim() === '是'
                                || (b.textContent || '').trim().toLowerCase() === 'yes');
                      if (btn && btn.offsetParent !== null) { btn.click(); return 'clicked'; }
                      return 'none';
                    })()
                """,
                "returnByValue": True}}))
    except Exception:
        pass


def _run_dismiss_trust_dialog() -> None:
    """在同步/异步两种调用栈下都安全地执行信任弹窗处理。

    ensure_cb() 既可能从普通同步路径调用, 也可能从 send_and_collect 的
    事件循环里调用; 直接 asyncio.run 在后者会抛 RuntimeError, 且已创建的
    协程不会被 await(出现 "coroutine ... was never awaited")。
    """
    coro = _dismiss_trust_dialog()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    loop.create_task(coro)


def ensure_cb() -> str:
    """保证 CodeBuddy 以调试口运行、窗口在前台。"""
    if cdp_alive():
        _bring_to_front()
        return "cdp-ready"
    exe = _find_cb_exe()
    if not exe:
        raise RuntimeError("未找到 CodeBuddy 可执行文件(请确认已安装 CodeBuddy)")
    if cb_running():
        _dbg_cb("cb running without cdp -> restart")
        _kill_cb()
        time.sleep(3)
    argv = [str(exe), "--remote-debugging-port=%d" % CB_PORT]
    own_sid = 0
    try:
        import ctypes
        sid = ctypes.c_ulong()
        ctypes.windll.kernel32.ProcessIdToSessionId(
            ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(sid))
        own_sid = int(sid.value)
    except Exception:
        pass
    launched = False
    if own_sid == 0:
        try:
            from cdp_driver import _launch_in_user_session
            launched = _launch_in_user_session(exe, argv[1:])
        except Exception:
            launched = False
    if not launched:
        _spawn_detached(argv)
    _dbg_cb("cb launch user-session=%s" % launched)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            _bring_to_front()
            try:
                _run_dismiss_trust_dialog()
            except Exception:
                pass
            return "restarted-with-cdp"
    raise RuntimeError("CodeBuddy 启动后调试端口未就绪(等待超时)")


# ---------- CDP 交互 ----------

async def _find_chat_target():
    """从 /json/list 里找聊天面板所在的 shell iframe。

    判据:钻入 frames[0] 后 document 里有 contenteditable(聊天输入框)。
    必须在调用方的 event loop 内运行(send_and_collect 已在 loop 中,
    嵌套 asyncio.run 会抛 RuntimeError)。
    """
    import websockets

    pages = _http_list()
    iframes = [p for p in pages
               if p.get("type") == "iframe" and p.get("webSocketDebuggerUrl")]

    async def probe(ws_url: str) -> bool:
        try:
            async with websockets.connect(ws_url, max_size=10 * 1024 * 1024) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                          "params": {"expression": """
                (() => {
                  try { return !!window.frames[0].document.querySelector('[contenteditable=true]'); }
                  catch (e) { return false; }
                })()
            """, "returnByValue": True}}))
                while True:
                    m = json.loads(await ws.recv())
                    if m.get("id") == 1:
                        v = ((m.get("result") or {}).get("result") or {}).get("value")
                        return v is True
        except Exception:
            return False

    for f in iframes:
        if await probe(f["webSocketDebuggerUrl"]):
            return f
    return None


async def _open_chat_view() -> bool:
    """聊天侧栏被关(欢迎页空状态)时,点面板头部的 CodeBuddy 切换图标恢复。

    只点一次(图标是 toggle,重复点会再次关闭);点击后轮询 chat target 就绪。
    """
    import websockets

    pages = _http_list()
    page = next((p for p in pages
                 if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
    if not page:
        return False
    try:
        async with websockets.connect(page["webSocketDebuggerUrl"],
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": """
                    (() => {
                      const vis = x => { const r = x.getBoundingClientRect();
                          return r.width > 0 && r.height > 0; };
                      let b = [...document.querySelectorAll('[aria-label]')]
                        .find(x => {
                          const a = (x.getAttribute('aria-label') || '').trim();
                          return (a === 'CodeBuddy' || a === 'Chat' || a === '聊天')
                                 && vis(x);
                        });
                      if (!b) {
                        // 欢迎页空状态(2026-11-29 实测): 文字按钮「打开 Agents」
                        b = [...document.querySelectorAll('button, a, div[role=button], span')]
                          .filter(vis)
                          .find(x => {
                            const t = (x.innerText || '').trim();
                            return t === '打开 Agents' || t === 'Agents'
                                || t === '打开聊天' || t === 'New Chat';
                          });
                      }
                      if (!b) return null;
                      const r = b.getBoundingClientRect();
                      return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
                    })()
                """,
                "returnByValue": True}}))
            raw = None
            while True:
                m = json.loads(await ws.recv())
                if m.get("id") == 1:
                    raw = ((m.get("result") or {}).get("result") or {}).get("value")
                    break
            if not raw:
                return False
            p = json.loads(raw)
            await ws.send(json.dumps({"id": 2, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mousePressed", "x": p["x"],
                                                 "y": p["y"], "button": "left",
                                                 "clickCount": 1}}))
            await ws.send(json.dumps({"id": 3, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mouseReleased", "x": p["x"],
                                                 "y": p["y"], "button": "left",
                                                 "clickCount": 1}}))
    except Exception:
        return False
    # 等 chat target 就绪
    deadline = time.time() + 14
    while time.time() < deadline:
        await asyncio.sleep(1.5)
        if await _find_chat_target():
            return True
    return False


async def _cb_send_and_collect_async(text: str, timeout: float) -> str:
    import websockets

    target = await _find_chat_target()
    if not target:
        await _open_chat_view()
        target = await _find_chat_target()
    if not target:
        raise RuntimeError("未找到 CodeBuddy 聊天面板(自动恢复失败)")

    async with websockets.connect(target["webSocketDebuggerUrl"],
                                  max_size=30 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            await ws.send(json.dumps({"id": eid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await ws.recv())
                if m.get("id") == eid:
                    return m.get("result") or {}

        async def ev(expr):
            r = await call("Runtime.evaluate", {"expression": expr,
                                                "returnByValue": True})
            if "exceptionDetails" in r:
                raise RuntimeError(
                    (r["exceptionDetails"].get("exception") or {}).get("description", "")[:200])
            return (r.get("result") or {}).get("value")

        # 0) 前置 + 基线(发送前最后一条非用户气泡容器的文本)
        _bring_to_front()
        try:
            await call("Page.bringToFront")
        except Exception:
            pass
        await asyncio.sleep(0.5)

        base_info = await ev("""
            (() => {
              try {
                const d = window.frames[0].document;
                const boxes = [...d.querySelectorAll('[class*="chatMessageBox"]')];
                return JSON.stringify({
                  last: boxes.length ? (boxes[boxes.length - 1].innerText || '').trim() : '',
                  count: boxes.length
                });
              } catch (e) { return '{"last":"","count":0}'; }
            })()
        """) or "{}"
        try:
            base = json.loads(base_info)
        except Exception:
            base = {"count": 0, "last": ""}
        baseline = base.get("last", "")
        base_count = int(base.get("count", 0))

        # 1) 聚焦内层编辑器
        pick = await ev("""
            (() => {
              try {
                const ed = window.frames[0].document.querySelector('[contenteditable=true]');
                if (!ed) return 'none';
                ed.focus();
                return 'ok';
              } catch (e) { return 'err'; }
            })()
        """)
        if pick != "ok":
            raise RuntimeError("未找到 CodeBuddy 输入框(聊天面板可能未打开)")

        # 2) 输入
        await call("Input.insertText", {"text": text})
        await asyncio.sleep(0.4)

                # 3) 发送多级策略(前一级自检失败才走下一级):
        #    ① 内层 frame 的 JS keydown Enter(前端框架监听的主路径)
        #    ② CDP Input Enter(模拟真实按键)
        #    ③ 发送图标按钮点击(Craft 行右侧的箭头)
        enter_js = """
            (() => {
              try {
                const d = window.frames[0].document;
                const ed = d.querySelector('[contenteditable=true]');
                if (!ed) return 'no-ed';
                const ev = new KeyboardEvent('keydown',
                  {key: 'Enter', code: 'Enter', keyCode: 13, which: 13,
                   bubbles: true, cancelable: true});
                ed.dispatchEvent(ev);
                const ev2 = new KeyboardEvent('keyup',
                  {key: 'Enter', code: 'Enter', keyCode: 13, which: 13,
                   bubbles: true, cancelable: true});
                ed.dispatchEvent(ev2);
                return 'ok';
              } catch (e) { return 'err:' + String(e).slice(0, 60); }
            })()
        """
        pt = await ev("""
            (() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => (x.getAttribute('aria-label') === '发送'
                            || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                           && x.offsetParent !== null);
              if (!b) return null;
              const r = b.getBoundingClientRect();
              return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
            })()
        """)

        async def try_send(method: str) -> str:
            if method == "js-enter":
                return await ev(enter_js)
            if method == "cdp-enter":
                await call("Input.dispatchKeyEvent",
                           {"type": "keyDown", "key": "Enter", "code": "Enter",
                            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
                await call("Input.dispatchKeyEvent",
                           {"type": "keyUp", "key": "Enter", "code": "Enter",
                            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
                return "ok"
            if method == "click-send":
                if not pt:
                    return "no-btn"
                p = json.loads(pt)
                await call("Input.dispatchMouseEvent",
                           {"type": "mousePressed", "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
                await call("Input.dispatchMouseEvent",
                           {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
                return "ok"
            return "unknown"

        marker_json = json.dumps(text.strip()[:24])
        sent = "no"
        for method in ("js-enter", "cdp-enter", "click-send"):
            r = await try_send(method)
            await asyncio.sleep(1.5)
            sent = await ev("""
                (() => {
                  const m = __SENT__;
                  try {
                    const d = window.frames[0].document;
                    return [...d.querySelectorAll('[class*="userMessage"], [class*="user-bubble"]')]
                      .some(e => (e.innerText || '').includes(m)) ? 'ok' : 'none';
                  } catch (e) { return 'err'; }
                })()
            """.replace("__SENT__", marker_json))
            _dbg_cb("send via %s -> %s" % (method, sent))
            if sent == "ok":
                break
        if sent != "ok":
            raise RuntimeError("CodeBuddy 发送未生效(三级发送均无效)")

        # 4) 发送自检 v2

# 4) 发送自检:消息容器总数应增加(用户气泡入列;国内版编辑器不清空属正常)
        count_now = await ev("""
            (() => {
              try {
                const d = window.frames[0].document;
                return d.querySelectorAll('[class*="message"]').length;
              } catch (e) { return 0; }
            })()
        """)
        try:
            count_now = int(count_now or 0)
        except (TypeError, ValueError):
            count_now = 0
        if count_now <= base_count:
            await asyncio.sleep(2.5)
            count_now = await ev("""
                (() => {
                  try {
                    const d = window.frames[0].document;
                    return d.querySelectorAll('[class*="message"]').length;
                  } catch (e) { return 0; }
                })()
            """)
            try:
                count_now = int(count_now or 0)
            except (TypeError, ValueError):
                count_now = 0
            if count_now <= base_count:
                raise RuntimeError("CodeBuddy 发送未生效(消息容器未增加,可能未登录或界面拦截)")

        # 5) 轮询 AI 回复:chatMessageBox 容器(可能是整个会话容器,旧文本会前缀混入)。
        #    新回复判定:val != 发送前基线 且 非过渡态,稳定×2 才返回;
        #    命中后剥离基线前缀,只留新增部分,避免旧会话文本混入语音回复。
        #    v1.2 回退链(2026-11-29 VM 实测): 新版容器类名不同(chatMessageBox
        #    不存在)时,回退到 [class*="message"] 系列,再回退到 webview 自身
        #    body 尾部(天然无侧栏污染,与 Trae/WB 聊天域收集同思路)。
        deadline = time.time() + timeout
        prev = ""
        while time.time() < deadline:
            await asyncio.sleep(4)
            # v1.3.0 (2026-12-01): 不再硬编码 frames[0] —— webview 重载/
            # 重建时索引漂移, frames[0] 不可达即 catch 返回空, 收集超时
            # 空结果(VM 187s 实锤)。与模型选择器同策略: 遍历 frames 找
            # 含聊天 DOM 的那个, 主 document 兜底。
            val = await ev("""
                (() => {
                  const grab = (d) => {
                    const boxes = [...d.querySelectorAll('[class*="chatMessageBox"]')];
                    if (boxes.length) {
                      return (boxes[boxes.length - 1].innerText || '').trim();
                    }
                    const msgs = [...d.querySelectorAll('[class*="message"], [class*="response"], [class*="answer"]')]
                      .filter(e => e.offsetParent !== null && (e.innerText||'').trim().length > 0);
                    if (msgs.length) {
                      return (msgs[msgs.length - 1].innerText || '').trim();
                    }
                    return '';
                  };
                  try {
                    for (let i = 0; i < window.frames.length; i++) {
                      try {
                        const v = grab(window.frames[i].document);
                        if (v) return v;
                      } catch (e) {}
                    }
                    const top = grab(document);
                    if (top) return top;
                    return (document.body ? document.body.innerText : '').slice(-800);
                  } catch (e) { return ''; }
                })()
            """)
            if not val or any(t2 in val for t2 in _TRANSIENT):
                prev = ""
                continue
            if baseline and val == baseline:
                continue  # 画面没动,仍是发送前旧内容
            if val == prev:
                if baseline and val.startswith(baseline):
                    val = val[len(baseline):].strip() or val
                return _clean_reply(val)
            prev = val
        return ""


async def _select_model_async(name_prefix: str) -> str:
    """展开模型选择器,匹配免费/低价档并点击。

    所有 DOM 查询走 window.frames[0].document(聊天面板在内层 iframe)。
    选项匹配:① 含 0.00x → ② 全名前缀。
    """
    import websockets

    target = await _find_chat_target()
    if not target:
        await _open_chat_view()
        target = await _find_chat_target()
    if not target:
        raise RuntimeError("未找到 CodeBuddy 聊天面板(自动恢复失败)")

    async with websockets.connect(target["webSocketDebuggerUrl"],
                                  max_size=10 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            await ws.send(json.dumps({"id": eid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await ws.recv())
                if m.get("id") == eid:
                    return m.get("result") or {}

        # 找模型选择器按钮(宽匹配:button/combobox/模型名/倍率,rect 判可见,frame 兜底)
        rect_raw = await call("Runtime.evaluate", {"expression": """
            (() => {
              const tryDoc = (doc) => {
                const b = [...doc.querySelectorAll('button, [role="combobox"]')]
                  .find(x => {
                    const a = (x.getAttribute('aria-label') || '').toLowerCase();
                    const txt = (x.textContent || '').toLowerCase();
                    const r = x.getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && (
                      a.includes('model') || a.includes('select model')
                      || txt.includes('hy4') || txt.includes('0.15x')
                      || txt.includes('0.03x') || txt.includes('0.00x'));
                  });
                if (!b) return null;
                const r = b.getBoundingClientRect();
                return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                       cur: b.getAttribute('aria-label') || '',
                                       txt: (b.textContent || '').trim().slice(0, 30)});
              };
              let hit = tryDoc(document);
              if (!hit) {
                for (let i = 0; i < window.frames.length && !hit; i++) {
                  try { hit = tryDoc(window.frames[i].document); } catch (e) {}
                }
              }
              return hit;
            })()
        """, "returnByValue": True})
        raw = (rect_raw.get("result") or {}).get("value")
        if not raw:
            raise RuntimeError("未找到模型选择器按钮")
        p = json.loads(raw)
        current = p.get("cur", "") + " " + p.get("txt", "")
        # 已是免费档 → 不用切
        if "0.00x" in current:
            return "already:" + current

        # 点击展开下拉(先 ESC 清场,防旧下拉盖住按钮)
        await call("Input.dispatchKeyEvent",
                   {"type": "keyDown", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await call("Input.dispatchKeyEvent",
                   {"type": "keyUp", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.4)
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})
        await asyncio.sleep(1.5)

        # 枚举选项:叶子节点匹配 0.00x,fixed portal 的 offsetParent 为 null,
        # 所以可见性用 rect 尺寸判断(不用 offsetParent),扫描含全部子 frame
        result = await call("Runtime.evaluate", {"expression": """
            (() => {
              const NAME = __NAME__;
              const scan = (doc) => {
                const leaves = [...doc.querySelectorAll('*')].filter(e => !e.children.length);
                const byPrice = leaves.find(e => {
                  const t = (e.textContent || '').trim();
                  if (!/0[.]00x/.test(t)) return false;
                  const r = e.getBoundingClientRect();
                  return r.width > 0 && r.height > 0;
                });
                if (byPrice) {
                  const r = byPrice.getBoundingClientRect();
                  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                         label: (byPrice.textContent || '').trim().slice(0, 40)});
                }
                const byName = leaves.find(e => {
                  const t = (e.textContent || '').trim();
                  if (!t.startsWith(NAME)) return false;
                  const r = e.getBoundingClientRect();
                  return r.width > 0 && r.height > 0;
                });
                if (byName) {
                  const r = byName.getBoundingClientRect();
                  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                         label: (byName.textContent || '').trim().slice(0, 40)});
                }
                return null;
              };
              let hit = scan(document);
              if (!hit) {
                for (let i = 0; i < window.frames.length && !hit; i++) {
                  try { hit = scan(window.frames[i].document); } catch (e) {}
                }
              }
              return hit;
            })()
        """.replace("__NAME__", json.dumps(name_prefix)), "returnByValue": True})
        raw2 = (result.get("result") or {}).get("value")
        if not raw2:
            raise RuntimeError("模型下拉里没有匹配 " + name_prefix + " 的选项")
        p2 = json.loads(raw2)

        # 点击选项
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": p2["x"], "y": p2["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": p2["x"], "y": p2["y"],
                    "button": "left", "clickCount": 1})
        await asyncio.sleep(0.8)
        return "selected:" + p2["label"]


def select_model(name_prefix: str = "Hy4Free") -> str:
    """对外:自动选择免费/低价模型档。同步入口。"""
    ensure_cb()
    return asyncio.run(_select_model_async(name_prefix))


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT) -> str:
    """对外:投递任务并等待 CodeBuddy 完成,返回回复文本。同步入口。

    v1.0.2:首启/重启后聊天面板(webview 内层 frame)渲染较慢,实测会出现
    "未找到 CodeBuddy 聊天面板"的时序性误报 —— 面板类错误等待 8 秒重试,
    最多 4 次;其余错误照常抛出。"""
    with _cb_lock:
        last = None
        for attempt in range(1, 5):
            try:
                ensure_cb()
                return asyncio.run(_cb_send_and_collect_async(text, timeout))
            except Exception as e:
                last = e
                msg = str(e)
                if ("聊天面板" in msg or "chat" in msg.lower()) and attempt < 4:
                    _dbg_cb(f"chat panel not ready (attempt {attempt}/4), wait 8s retry")
                    time.sleep(8)
                    continue
                raise
        raise last  # pragma: no cover(循环内必 return 或 raise)


def stop() -> bool:
    """点聊天 UI 的「停止」按钮终止当前回合(控制面 stop 驱动半边)。

    返回 True=找到并点击;False=无运行中回合。
    """
    import websockets

    STOP_JS = (
        "(function(){"
        "const b=[...document.querySelectorAll('button')]"
        ".filter(e=>e.offsetParent!==null)"
        ".find(x=>{const a=(x.getAttribute('aria-label')||'').toLowerCase();"
        "const t=(x.innerText||'').trim();"
        "return a==='\u505c\u6b62'||a==='stop'||t==='\u505c\u6b62'"
        "||(/stop/i.test(a)&&a.length<12);});"
        "if(!b)return null;"
        "const r=b.getBoundingClientRect();"
        "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2});})()"
    )

    async def _go():
        pages = _http_list() if "_http_list" in dir() else []
        page = None
        for pp in pages:
            if pp.get("type") == "page" and pp.get("webSocketDebuggerUrl"):
                page = pp["webSocketDebuggerUrl"]
                break
        if not page:
            return False
        async with websockets.connect(page, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                      "params": {"expression": STOP_JS,
                                                 "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == 1:
                    res = (m.get("result") or {}).get("result", {})
                    pt = res.get("value")
                    break
            if not pt:
                return False
            p = json.loads(pt)
            await ws.send(json.dumps({"id": 2, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mousePressed",
                                                 "x": p["x"], "y": p["y"],
                                                 "button": "left",
                                                 "clickCount": 1}}))
            await ws.send(json.dumps({"id": 3, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mouseReleased",
                                                 "x": p["x"], "y": p["y"],
                                                 "button": "left",
                                                 "clickCount": 1}}))
            return True

    try:
        return asyncio.run(_go())
    except Exception:
        return False
