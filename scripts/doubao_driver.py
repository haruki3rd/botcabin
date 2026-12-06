# -*- coding: utf-8 -*-
"""doubao_driver.py —— 豆包桌面版驱动(v1:CDP 9227,ProseMirror 聊天界面)。

实测(2026-11-25):
  - 豆包桌面版 = Chromium 147 内核(--remote-debugging-port=9227 可用)
  - 主聊天页 target: doubao://doubao-chat/chat
  - 输入框: .tiptap.ProseMirror(contenteditable,placeholder「发消息或创建任务...」)
  - 模型选择器: 输入区右下「豆包 2.1 Lite / 低」按钮
  - 有「本地电脑」Agent 开关 + 「按需确认」审批模式(可调用本机文件与工具)

注入方式: ProseMirror 对 Input.insertText 不敏感(实测只进 1 字符),
改用 execCommand('insertText') + 兜底直接派发 beforeinput/input 事件。

安全边界:固定 127.0.0.1:9227;只投任务文本、只收结论文本。
"""
import asyncio
import http.client
import json
import os
import threading
import time
from pathlib import Path

from cdp_driver import _dbg  # 复用:调试日志

DOUBAO_PORT = 9227
DOUBAO_HOST = "127.0.0.1"
DOUBAO_EXE_CANDIDATES = [
    Path.home() / "AppData/Local/Doubao" / "Doubao.exe",
    Path.home() / "AppData/Local/Programs/Doubao" / "Doubao.exe",
    Path(os.environ.get("ProgramFiles", "")) / "Doubao" / "Doubao.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Doubao" / "Doubao.exe",
]
POLL_TIMEOUT = 180
_doubao_lock = threading.Lock()

# 免费/最低档(实测显示「豆包 2.1 Lite / 低」)
DOUBAO_CHEAPEST = "Lite"

# 自动点掉的对话框(信任/授权/确认)
_CONFIRM_JS = (
    "(function(){const kws=['\u786e\u8ba4','\u5141\u8bb8','\u6279\u51c6','\u4fe1\u4efb',"
    "'trust','confirm','allow','authorize'];"
    "const btns=document.querySelectorAll('button,[role=button]');"
    "for(const b of btns){const r=b.getBoundingClientRect();"
    "if(r.width<5||r.height<5)continue;"
    "const t=(b.innerText||'').trim();if(!t||t.length>40)continue;"
    "const tl=t.toLowerCase();"
    "if(kws.some(function(k){return tl.indexOf(k)>=0;})){b.click();return 'clicked:'+t;}}"
    "return 'none';})()"
)

_FIND_INPUT_JS = """
    (() => {
      const vis = e => e.offsetParent !== null;
      const eds = [...document.querySelectorAll('.tiptap.ProseMirror, div[contenteditable="true"]')]
        .filter(vis);
      if (!eds.length) return null;
      eds.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width);
      const e = eds[0];
      const r = e.getBoundingClientRect();
      if (r.width < 50 || r.height < 10) return null;
      return JSON.stringify({x: Math.round(r.x + r.width / 2),
                             y: Math.round(r.y + r.height / 2),
                             w: Math.round(r.width), h: Math.round(r.height)});
    })()
"""


def _dbg_doubao(msg: str) -> None:
    _dbg(msg)


def _proc_image_path(name: str):
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb)):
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


def doubao_running() -> bool:
    return bool(_proc_image_path("Doubao.exe"))


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(DOUBAO_HOST, DOUBAO_PORT, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


def _find_doubao_exe():
    for name in ("Doubao.exe",):
        p = _proc_image_path(name)
        if p:
            return Path(p)
    # 注册表卸载项: 兼容非标准安装盘/目录(DisplayIcon 常指向 icon.ico
    # 或 app\Doubao.exe; InstallLocation 可能为空)。
    roots = []
    try:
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
                                display = str(
                                    (winreg.QueryValueEx(sk, "DisplayName")[0] or ""))
                                for vname in ("InstallLocation", "DisplayIcon"):
                                    try:
                                        v = str(
                                            (winreg.QueryValueEx(sk, vname)[0] or "")).strip()
                                    except OSError:
                                        continue
                                    raw = v.strip('"').split(",")[0]
                                    low = raw.lower()
                                    if ("doubao" not in low
                                            and "doubao" not in display.lower()
                                            and "豆包" not in display):
                                        continue
                                    cand = Path(raw)
                                    root = cand if cand.is_dir() else cand.parent
                                    if root not in roots:
                                        roots.append(root)
                        except OSError:
                            continue
    except Exception:
        pass
    for root in roots:
        for rel in ("app/Doubao.exe", "Doubao.exe"):
            p = root / rel
            if p.is_file():
                return p
    for c in DOUBAO_EXE_CANDIDATES:
        if c.exists():
            return c
    return None


def _shell_launch(exe: Path, params: str) -> None:
    """ShellExecuteW 分离启动(不经 shell)。"""
    import ctypes
    r = ctypes.windll.shell32.ShellExecuteW(None, "open", str(exe), params, None, 1)
    if r <= 32:
        raise RuntimeError("ShellExecute failed rc=%s" % r)


def _launch_doubao(exe: Path) -> None:
    params = "--remote-debugging-port=%d" % DOUBAO_PORT
    own_sid = 1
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
            launched = bool(_launch_in_user_session(exe, [params]))
        except Exception:
            launched = False
    if not launched:
        _shell_launch(exe, params)
    _dbg_doubao("doubao launch")


def _kill_doubao() -> None:
    import subprocess
    subprocess.run(["taskkill", "/IM", "Doubao.exe", "/F"],
                   capture_output=True, text=True, shell=False)


def ensure_doubao() -> str:
    """保证豆包以调试口运行且窗口存在(需重启才能带上 CDP 参数)。

    僵尸态防护(2026-11-25 实测):窗口被关但 Electron 进程未退时 CDP 仍存活,
    必须连窗口一起校验,否则后续真鼠标操作全部落空。
    """
    if cdp_alive() and _find_main_hwnd():
        return "cdp-ready"
    exe = _find_doubao_exe()
    if not exe:
        raise RuntimeError("未找到豆包可执行文件(请确认已安装豆包桌面版)")
    if doubao_running():
        _dbg_doubao("doubao running without cdp/window -> restart")
        _kill_doubao()
        time.sleep(4)
    _launch_doubao(exe)
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive() and _find_main_hwnd():
            time.sleep(4)  # 等页面渲染
            return "cdp-ready"
    raise RuntimeError("豆包调试口未能启动")


def _chat_url():
    conn = http.client.HTTPConnection(DOUBAO_HOST, DOUBAO_PORT, timeout=6)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8", "replace"))
    conn.close()
    for p in pages:
        if p.get("type") == "page" and "doubao-chat/chat" in (p.get("url") or ""):
            return p["webSocketDebuggerUrl"]
    for p in pages:
        if p.get("type") == "page" and "doubao" in (p.get("url") or ""):
            return p["webSocketDebuggerUrl"]
    raise RuntimeError("豆包无可驱动页面")


async def _doubao_send_async(text: str, timeout: float) -> str:
    import websockets
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 20
            while asyncio.get_event_loop().time() < dl:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                except asyncio.TimeoutError:
                    return None
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")
            return None

        # 1) 等输入框
        pt = None
        for _ in range(12):
            box = await call("Runtime.evaluate", {"expression": _FIND_INPUT_JS,
                                                  "returnByValue": True})
            if box:
                pt = json.loads(box)
                break
            try:
                await call("Runtime.evaluate", {"expression": _CONFIRM_JS,
                                                "returnByValue": True})
            except Exception:
                pass
            await asyncio.sleep(2)
        if not pt:
            raise RuntimeError("豆包输入框未就绪")

        # 2) 发送前快照
        pre = str(await call("Runtime.evaluate", {
            "expression": "document.body.innerText", "returnByValue": True}) or "")
        marker = text.strip()[:20]

        # 3) 聚焦 + 注入(ProseMirror 用 execCommand)
        for ev in ("mousePressed", "mouseReleased"):
            await call("Input.dispatchMouseEvent",
                       {"type": ev, "x": pt["x"], "y": pt["y"],
                        "button": "left", "clickCount": 1})
        await asyncio.sleep(0.6)
        inj = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const ed = document.querySelector('.tiptap.ProseMirror')
                          || document.querySelector('div[contenteditable="true"]');
                  if (!ed) return 'no-editor';
                  ed.focus();
                  const ok = document.execCommand('insertText', false, __TEXT__);
                  return ok ? 'exec-ok' : 'exec-fail';
                })()
            """.replace("__TEXT__", json.dumps(text)), "returnByValue": True})
        _dbg_doubao("inject: %s" % inj)
        await asyncio.sleep(0.8)
        got = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const ed = document.querySelector('.tiptap.ProseMirror')
                          || document.querySelector('div[contenteditable="true"]');
                  return ed ? (ed.innerText || '').trim().length : -1;
                })()
            """, "returnByValue": True})
        if not got or int(got) < 3:
            # 兜底:直接改 DOM 再派发 input 事件
            await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const ed = document.querySelector('.tiptap.ProseMirror')
                              || document.querySelector('div[contenteditable="true"]');
                      if (!ed) return 'no-editor';
                      ed.focus();
                      const p = ed.querySelector('p') || ed;
                      p.textContent = __TEXT__;
                      ed.dispatchEvent(new InputEvent('input', {bubbles: true,
                                                                data: __TEXT__,
                                                                inputType: 'insertText'}));
                      return 'dom-set';
                    })()
                """.replace("__TEXT__", json.dumps(text)), "returnByValue": True})
            await asyncio.sleep(0.8)

        # 4) 发送(回车)
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

        # 5) 发送生效校验(编辑器清空 + 正文变化)
        sent = False
        for stage in (1, 2, 3):
            await asyncio.sleep(3)
            st = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const ed = document.querySelector('.tiptap.ProseMirror')
                              || document.querySelector('div[contenteditable="true"]');
                      const edText = ed ? (ed.innerText || '') : '';
                      const body = document.body.innerText || '';
                      return JSON.stringify({editorLen: edText.trim().length,
                                             bodyHas: body.includes(__MARK__),
                                             changed: body !== __PRE__});
                    })()
                """.replace("__MARK__", json.dumps(marker)).replace("__PRE__", json.dumps(pre)),
                "returnByValue": True})
            try:
                d = json.loads(st or "{}")
            except Exception:
                d = {}
            if d.get("editorLen", 1) == 0 and (d.get("bodyHas") or d.get("changed")):
                sent = True
                _dbg_doubao("send verified at stage-%d" % stage)
                break
            if stage == 2:
                # 升级:点发送按钮
                await call("Runtime.evaluate", {
                    "expression":
                        "(()=>{const b=[...document.querySelectorAll('button')]"
                        ".find(x=>{const a=(x.getAttribute('aria-label')||'')+(x.title||'');"
                        "return (/send|\\u53d1\\u9001/i.test(a))&&x.offsetParent!==null;});"
                        "if(b){b.click();return 'clicked';}return 'none';})()",
                    "returnByValue": True})
        if not sent:
            raise RuntimeError("豆包发送未生效(编辑器未清空或正文无变化)")

        # 6) 轮询回复(两级收集, 2026-11-30 自 magpie-community/doubao-work 移植):
        #    ① React fiber 直读 [data-testid=receive_message] 的
        #      content_blocks_v2(block_type 10000=文本/10040=思考,
        #      ext.is_finish=完成)——流式可靠,不受虚拟化影响;
        #    ② 兜底: body innerText 尾部+稳定判停(旧版本容器)。
        #    额度耗尽识别(「本月额度已用完」→429 语义, 含重置时间)。
        pre_tail = pre[-600:]
        busy_marks = ("\u6b63\u5728\u8c03\u5ea6\u8d44\u6e90", "\u6013\u4e2d",
                      "\u6b63\u5728\u6013\u8003", "\u751f\u6210\u4e2d")
        sent_at = time.time()
        deadline = time.time() + timeout
        best = ""
        last_len = -1
        stable = 0
        FIBER_READ = """
            (() => {
              const els = [...document.querySelectorAll('[data-testid=receive_message]')];
              if (!els.length) return JSON.stringify({none: 1});
              const el = els[els.length - 1];
              const k = Object.keys(el).find(k => k.startsWith('__reactFiber'));
              if (!k) return JSON.stringify({noFiber: 1});
              let f = el[k], found = null;
              for (let i = 0; f && i < 40; i++) {
                const p = f.memoizedProps;
                if (p && p.message && p.message.message_id
                    && p.message.content_blocks_v2) { found = p.message; break; }
                f = f.return;
              }
              if (!found) return JSON.stringify({noMsg: 1});
              const blocks = found.content_blocks_v2 || [];
              const think = new Set(blocks.filter(b => b.block_type === 10040)
                                        .map(b => b.block_id));
              let text = '';
              for (const b of blocks) {
                if (b.block_type === 10000 && !think.has(b.parent_id)) {
                  let c = b.content;
                  if (typeof c === 'string') {
                    try { c = JSON.parse(c); } catch (e) {}
                  }
                  if (c && c.text_block && typeof c.text_block.text === 'string')
                    text += c.text_block.text;
                  else if (c && typeof c.text === 'string') text += c.text;
                  else if (typeof c === 'string') text += c;
                  else text += JSON.stringify(c || '').slice(0, 400);
                }
              }
              const ext = found.ext || {};
              return JSON.stringify({text: text, mid: found.message_id,
                finished: ext.is_finish === '1' ||
                  !!(found.final_status && found.final_status.session)});
            })()
        """
        # 新鲜度(2026-11-30 实测修正): 豆包**复用同一条 receive_message**
        # 流式更新本轮回复(mid 永不变),正确信号=文本内容变化。
        try:
            fv0 = await call("Runtime.evaluate", {"expression": FIBER_READ,
                                                  "returnByValue": True})
            fd0 = json.loads(fv0 or "{}")
            pre_mid = fd0.get("mid") or ""
            pre_text = fd0.get("text") or ""
        except Exception:
            pre_mid = pre_text = ""
        while time.time() < deadline:
            await asyncio.sleep(1.5)
            # ① fiber 直读( magpie doubao-work 移植): 只认**新 message_id**
            #    且完成的回复(旧回复防重)
            import os as _os
            _dbg_row = None
            # ① fiber 直读( magpie doubao-work 移植): 只认**新 message_id**
            #    且完成的回复(旧回复防重)
            try:
                fv = await call("Runtime.evaluate", {"expression": FIBER_READ,
                                                     "returnByValue": True})
                fd = json.loads(fv or "{}")
            except Exception:
                fd = {}
            if fd.get("text") is not None and not fd.get("noMsg"):
                txt = fd["text"]
                if "额度已用完" in txt:
                    raise RuntimeError(
                        "豆包额度已用完(订阅配额耗尽, 429 语义, 按北京时间重置)")
                fresh = (txt != pre_text)  # 内容变化=本轮新回复
                elapsed = time.time() - sent_at
                if txt.strip() and fd.get("finished") and fresh \
                        and elapsed > 8:
                    best = txt
                    _dbg_doubao("fiber collect: %d chars (finished, fresh)"
                                % len(txt))
                    break
                if txt.strip() and fresh:
                    best = txt  # 流式中,持续刷新
                if _os.environ.get("DB_POLL_DEBUG"):
                    print("[poll] fiber len=%d fin=%s fresh=%s elapsed=%.0f"
                          % (len(txt), fd.get("finished"), fresh, elapsed),
                          flush=True)
                # 同问题同答案的边缘(txt==pre_text): 45s 后按完成受理
                if (txt.strip() and fd.get("finished") and not fresh
                        and elapsed > 45 and txt != pre_tail):
                    best = txt
                    _dbg_doubao("fiber collect (same-answer edge): %d chars"
                                % len(txt))
                    break
                continue
            # ② 兜底: innerText 尾部+稳定判停(旧版本)
            try:
                await call("Runtime.evaluate", {"expression": _CONFIRM_JS,
                                                "returnByValue": True})
            except Exception:
                pass
            tail = str(await call("Runtime.evaluate", {
                "expression": "document.body.innerText.slice(-800)",
                "returnByValue": True}) or "")
            if _os.environ.get("DB_POLL_DEBUG"):
                print("[poll] fallback tail=%d best=%d stable=%d"
                      % (len(tail), len(best), stable), flush=True)
            if len(tail) > len(best):
                best = tail
            if len(tail) == last_len and any(b in tail for b in busy_marks):
                stable = 0  # 排队/思考期长度不变≠完成
            elif len(tail) == last_len:
                stable += 1
            else:
                stable = 0
            last_len = len(tail)
            if stable >= 3 and best and best != pre_tail \
                    and time.time() - sent_at > 15:
                break
        low = best.lower()
        for mark in ("out of credits", "not enough credits", "额度不足",
                     "余额不足", "额度已用完"):
            if mark in low:
                raise RuntimeError("豆包额度不足(%s)" % mark)
        return best


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT) -> str:
    """对外:投递任务并等待豆包回复。同步入口。"""
    with _doubao_lock:
        ensure_doubao()
        return asyncio.run(_doubao_send_async(text, timeout))


# ---------------- 模型选择(v2,2026-11-25 真鼠标方案调通) ----------------
# 面板实测(输入框上方;点击芯片「模型名/低」弹出,行尾是计费倍率):
#   自动(小额免费) / 豆包 2.1 Lite(0.01x 限时优惠) / 豆包 2.1 Pro(0.65x,需订阅)
#   / DeepSeek V4.1 Flash(0.01x 限时优惠) / GLM 5.4(0.80x) / Qwen 4 Max(0.47x)
#   / Kimi K3.1 Pro(0.95x) / Kimi K3.1 Pro 高速(1.44x) / Kimi K3(1.48x)
#   / GLM 5.3(0.80x) / GLM 5.3 Flash(0.08x)
# 关键结论(逐条视觉截图验证):
#   1) React 校验 isTrusted:CDP 合成点击/JS click 点面板行全部无效,只有
#      SendInput 真鼠标生效(点 Pro 行即弹「升级豆包订阅」,证明事件到达)。
#   2) 坐标换算:physical = (window.screenX/Y + outer-inner 边框修正 + 视口xy) × dpr
#      (ClientToScreen 返回窗口原点而非视口原点,差一根标题栏高度,勿用)。
#   3) 芯片点击开面板需窗口前台;加面板探测(存在 0.xx 倍率行)+ 3 次重试。
#   4) 验证:点选后读回芯片文本(DOM),并配合截图目检。
DOUBAO_MODELS = {
    "lite": "\u8c46\u5305 2.1 Lite",
    "pro": "\u8c46\u5305 2.1 Pro",
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "ds flash": "DeepSeek V4.1 Flash",
    "glm-5.4": "GLM 5.4",
    "qwen-4-max": "Qwen 4 Max",
    "kimi-k3.1-pro": "Kimi K3.1 Pro",
    "kimi-k3": "Kimi K3",
    "glm-5.3": "GLM 5.3",
    "glm-5.3-flash": "GLM 5.3 Flash",
}

# 档位链(按性价比排序;切换失败/需订阅自动落到下一个):
#   simple → Lite 最省;medium → DS Flash(代码/推理强,当前 0.01x 促销);
#   complex → Qwen 4 Max(0.47x 综合强)→ Kimi(0.95x)→ DS Flash 兜底(免费可用)
DOUBAO_TIERS = {
    "simple": ["\u8c46\u5305 2.1 Lite", "DeepSeek V4.1 Flash"],
    "medium": ["DeepSeek V4.1 Flash", "GLM 5.3 Flash", "\u8c46\u5305 2.1 Lite"],
    "complex": ["Qwen 4 Max", "Kimi K3.1 Pro", "DeepSeek V4.1 Flash"],
}

_SUBSCRIBE_MARK = "\u5347\u7ea7\u8c46\u5305\u8ba2\u9605"  # 「升级豆包订阅」弹窗

_WIN_METRICS_JS = ("JSON.stringify({sx: window.screenX, sy: window.screenY,"
                   "ow: window.outerWidth, oh: window.outerHeight,"
                   "iw: window.innerWidth, ih: window.innerHeight,"
                   "dpr: window.devicePixelRatio})")

_CHIP_TEXT_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  // 2026-12-05 修正: 历史消息里也含模型名(如"Kimi K3"), 会污染匹配 ——
  // 限定输入框区域(视口下方 35%); 且取 width 最大的命中 = 整芯片
  // (含档位后缀), 最窄命中会丢掉「高」等档位行导致验证永远失败
  const hits = [...document.querySelectorAll('button,div,span')].filter(e => {
    if (!vis(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen)\s*[A-Za-z]?\s*[\d]/.test(t)
        && t.length < 40 && r.width > 40 && r.width < 400
        && r.height > 14 && r.height < 80
        && r.y > window.innerHeight * 0.65;
  });
  if (!hits.length) return '';
  hits.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width);
  return (hits[0].innerText || '').trim().replace(/\n/g, ' ');
})()
"""

_CHIP_XY_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const hits = [...document.querySelectorAll('button,div,span')].filter(e => {
    if (!vis(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen)\s*[A-Za-z]?\s*[\d]/.test(t)
        && t.length < 40 && r.width > 40 && r.width < 400
        && r.height > 14 && r.height < 80
        && r.y > window.innerHeight * 0.65;
  });
  if (!hits.length) return null;
  hits.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
  const e = hits[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({text: (e.innerText || '').trim().replace(/\n/g, ' '),
                         x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2)});
})()
"""

_PANEL_OPEN_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const rows = [...document.querySelectorAll('div')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 150 || r.width > 600 || r.height < 20 || r.height > 90) return false;
    return /\d\.\d{1,2}x/.test((e.innerText || '').trim());
  });
  return rows.length > 0;
})()
"""

_FIND_ROW_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const NAME = __NAME__;
  const rows = [...document.querySelectorAll('div')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 150 || r.width > 600 || r.height < 20 || r.height > 90) return false;
    const t = (e.innerText || '').trim().replace(/\s+/g, ' ');
    return t.startsWith(NAME) && /\d+\.\d{1,2}x/.test(t);
  });
  if (!rows.length) return null;
  rows.sort((a, b) => a.getBoundingClientRect().height - b.getBoundingClientRect().height);
  const e = rows[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({vp_x: Math.round(r.x + r.width / 2),
                         vp_y: Math.round(r.y + r.height / 2),
                         text: (e.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 45)});
})()
"""

# 推理强度(2026-12-05): 模型面板底部的「推理强度 低 ›」行, 点开有
# 低/中/高/极高/最高 五档 —— 模型之外的独立维度(用户点名要求可控)。
_EFFORT_ROW_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const rows = [...document.querySelectorAll('div,button,[role=menuitem]')].filter(e => {
    if (!vis(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    return t.startsWith('推理强度') && t.length < 24
        && r.width > 80 && r.height > 20;
  });
  if (!rows.length) return null;
  rows.sort((a, b) => a.getBoundingClientRect().height - b.getBoundingClientRect().height);
  const e = rows[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({vp_x: Math.round(r.x + r.width / 2),
                         vp_y: Math.round(r.y + r.height / 2),
                         text: (e.innerText || '').trim().slice(0, 20)});
})()
"""

_EFFORT_OPT_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const LEVEL = __LEVEL__;
  const rows = [...document.querySelectorAll('div,[role=menuitem],[role=radio],li')].filter(e => {
    if (!vis(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    // 精确匹配档位名(单行, 不含子文本), 二级菜单项
    return t === LEVEL && r.width > 20 && r.width < 400 && r.height > 16;
  });
  if (!rows.length) return null;
  rows.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
  const e = rows[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({vp_x: Math.round(r.x + r.width / 2),
                         vp_y: Math.round(r.y + r.height / 2),
                         text: (e.innerText || '').trim().slice(0, 20)});
})()
"""


def _find_main_hwnd():
    """豆包主窗口句柄(最大可见窗口);Win32 EnumWindows。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    result = []

    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return True
            if "doubao" not in buf.value.lower():
                return True
        finally:
            kernel32.CloseHandle(h)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w, hh = r.right - r.left, r.bottom - r.top
        if w > 200 and hh > 200:
            result.append((hwnd, w * hh))
        return True

    user32.EnumWindows(enumproc(cb), 0)
    if not result:
        return None
    result.sort(key=lambda t: t[1], reverse=True)
    return result[0][0]


def _ensure_fg(hwnd) -> None:
    import ctypes
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
        time.sleep(1)
    user32.SetForegroundWindow(hwnd)
    time.sleep(1.2)


def _phys(mm: dict, vx, vy):
    """视口 CSS 坐标 → 物理屏幕坐标(边框修正 × dpr)。"""
    border = (mm["ow"] - mm["iw"]) / 2.0
    return (int((mm["sx"] + border + vx) * mm["dpr"]),
            int((mm["sy"] + (mm["oh"] - mm["ih"] - border) + vy) * mm["dpr"]))


def _real_click(px, py) -> None:
    """SendInput 级真实点击(mouse_event);React 只认 isTrusted 事件。"""
    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(px), int(py))
    time.sleep(0.4)
    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.12)
    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP


def _verify_key(name: str) -> str:
    """芯片读回验证用的判别词(豆包系模型同姓,取档位词)。"""
    if "Lite" in name:
        return "Lite"
    if name.endswith("Pro") and name.startswith("\u8c46\u5305"):
        return "Pro"
    return name.split()[0]


def _resolve_doubao_model(name: str) -> str:
    key = (name or "").strip().lower()
    if key in DOUBAO_MODELS:
        return DOUBAO_MODELS[key]
    for full in DOUBAO_MODELS.values():
        if key and key in full.lower():
            return full
    return name  # 允许直接传面板全名


def _named_doubao_model(text: str) -> str | None:
    """用户点名豆包模型(别名 → 面板全名);与 router 别名风格一致。"""
    t = (text or "").lower()
    if any(v in t for v in ("deepseek flash", "ds flash", "v4.1")):
        return "DeepSeek V4.1 Flash"
    if any(v in t for v in ("glm flash", "glm5.3 flash")):
        return "GLM 5.3 Flash"
    if ("qwen" in t) or ("\u901a\u4e49" in text):
        return "Qwen 4 Max"
    if "kimi" in t:
        return "Kimi K3.1 Pro"
    if any(v in t for v in ("glm5.4", "glm 5.4")):
        return "GLM 5.4"
    if any(v in t for v in ("glm", "glm5.3")):
        return "GLM 5.3"
    if ("\u514d\u8d39" in text) or ("lite" in t):
        return "\u8c46\u5305 2.1 Lite"
    if ("pro" in t) and ("\u8c46\u5305" in text or "doubao" in t):
        return "\u8c46\u5305 2.1 Pro"
    return None


def model_chain_for(text: str, complexity: str = "simple") -> list:
    """豆包模型档位链:点名优先,否则按复杂度档,含兜底顺序。"""
    named = _named_doubao_model(text)
    if named:
        chain = [named]
        for m in DOUBAO_TIERS.get(complexity, DOUBAO_TIERS["simple"]):
            if m not in chain:
                chain.append(m)
        return chain
    return list(DOUBAO_TIERS.get(complexity, DOUBAO_TIERS["simple"]))


async def _switch_model_async(full_name: str) -> str:
    """真实鼠标切换豆包模型;成功返回 "verified:<芯片文本>"。"""
    import websockets
    hwnd = _find_main_hwnd()
    if not hwnd:
        raise RuntimeError("豆包窗口未找到(无法真实点击)")
    _ensure_fg(hwnd)
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                except asyncio.TimeoutError:
                    return None
                if m.get("id") == eid[0]:
                    return (m.get("result") or {}).get("result", {}).get("value")
            return None

        async def ev(expr):
            return await call("Runtime.evaluate",
                              {"expression": expr, "returnByValue": True})

        mm = json.loads(await ev(_WIN_METRICS_JS) or "{}")
        if not mm.get("ow"):
            raise RuntimeError("豆包窗口度量读取失败")

        async def esc_panel():
            """Escape 关面板/子菜单,保证每次尝试都从干净状态开始(实测教训:
            面板开着时芯片点击点落在面板内部,toggle 行为混沌还会误选模型行)。"""
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent",
                           {"type": typ, "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
            await asyncio.sleep(0.8)

        # 已是目标档 → 直接返回
        cur = await ev(_CHIP_TEXT_JS)
        if cur and _verify_key(full_name) in str(cur):
            _dbg_doubao("model already %s" % cur)
            return "already:%s" % cur

        await esc_panel()

        # 1) 真鼠标点芯片开面板(带重试;每次重试先 Escape 清场)
        xy = await ev(_CHIP_XY_JS)
        if not xy:
            raise RuntimeError("未找到豆包模型选择器芯片")
        c0 = json.loads(xy)
        px, py = _phys(mm, c0["x"], c0["y"])
        opened = False
        for attempt in range(3):
            _ensure_fg(hwnd)
            await esc_panel()
            _real_click(px, py)
            await asyncio.sleep(2.2)
            if await ev(_PANEL_OPEN_JS) is True:
                opened = True
                _dbg_doubao("panel open (attempt %d)" % (attempt + 1))
                break
            await asyncio.sleep(2.0)  # 上一个任务渲染中时,等页面静止再试
        if not opened:
            raise RuntimeError("豆包模型面板未能打开(重试 3 次)")

        # 2) 找目标行(视口坐标)
        row = await ev(_FIND_ROW_JS.replace("__NAME__", json.dumps(full_name)))
        if not row:
            await esc_panel()
            raise RuntimeError("豆包模型列表里没有 %s" % full_name)
        rd = json.loads(row)

        # 3) 真鼠标点行
        rpx, rpy = _phys(mm, rd["vp_x"], rd["vp_y"])
        _real_click(rpx, rpy)
        await asyncio.sleep(2.5)

        # 4) 订阅墙检测(点选需订阅模型会弹「升级豆包订阅」)
        body = str(await call("Runtime.evaluate", {
            "expression": "(document.body.innerText||'').includes(%s)"
                          % json.dumps(_SUBSCRIBE_MARK), "returnByValue": True}) or "")
        if body == "True":
            await esc_panel()
            raise RuntimeError("%s 需升级豆包订阅(当前账号不可用)" % full_name)

        # 5) 读回芯片验证(最多 4 次)
        key = _verify_key(full_name)
        txt = ""
        for _ in range(4):
            chk = await ev(_CHIP_TEXT_JS)
            txt = str(chk or "")
            if key in txt:
                _dbg_doubao("model VERIFIED: %s (clicked %s)" % (txt, rd["text"]))
                return "verified:" + txt
            await asyncio.sleep(1)
        await esc_panel()
        raise RuntimeError("豆包模型切换未生效(仍为 %s)" % (txt or "未知"))


def select_model(name: str = DOUBAO_CHEAPEST) -> str:
    """对外:切换豆包模型档。支持别名(lite/pro/ds flash/kimi/qwen/glm...)
    或面板全名;需订阅的档位抛 RuntimeError(含「订阅」字样)。"""
    with _doubao_lock:
        ensure_doubao()
        return asyncio.run(_switch_model_async(_resolve_doubao_model(name)))


def select_model_chain(text: str, complexity: str = "simple") -> str | None:
    """对外:按点名/复杂度依次尝试档位链,返回实际生效的模型全名。

    全部失败返回 None(不抛,不阻断投递——豆包保持当前档也能干活)。
    """
    chain = model_chain_for(text, complexity)
    last_err = ""
    for m in chain:
        try:
            r = select_model(m)
            _dbg_doubao("chain -> %s (%s)" % (m, r))
            return m
        except Exception as e:
            last_err = str(e)
            _dbg_doubao("chain skip %s: %s" % (m, e))
            continue
    _dbg_doubao("chain all failed: %s" % last_err)
    return None


# ---------------- 推理强度(2026-12-05, M-7) ----------------
# 豆包模型面板底部有独立「推理强度 低›」项, 二级菜单 低/中/高/极高/最高
# —— 模型之外的独立维度(用户点名要可控)。
_EFFORT_LEVELS = {"low": "低", "medium": "中", "high": "高",
                  "ultra": "极高", "max": "最高"}


async def _select_effort_async(effort: str) -> str:
    """切豆包推理强度档;成功返回 "verified:<芯片文本>"。复用模型切换的
    真实鼠标基建(esc 清场 → 点芯片开面板 → 点「推理强度」→ 点档位 → 回读)。"""
    import websockets
    level = _EFFORT_LEVELS.get((effort or "").lower())
    if not level:
        raise RuntimeError("不支持的推理强度档: %s(可选 low/medium/high/ultra/max)"
                           % effort)
    hwnd = _find_main_hwnd()
    if not hwnd:
        raise RuntimeError("豆包窗口未找到(无法真实点击)")
    _ensure_fg(hwnd)
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(),
                                                          timeout=10))
                except asyncio.TimeoutError:
                    return None
                if m.get("id") == eid[0]:
                    return (m.get("result") or {}).get("result", {}).get("value")
            return None

        async def ev(expr, await_promise: bool = False):
            return await call("Runtime.evaluate",
                              {"expression": expr, "returnByValue": True,
                               "awaitPromise": await_promise})

        mm = json.loads(await ev(_WIN_METRICS_JS) or "{}")
        if not mm.get("ow"):
            raise RuntimeError("豆包窗口度量读取失败")

        async def esc_panel():
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent",
                           {"type": typ, "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
            await asyncio.sleep(0.8)

        await esc_panel()

        # 1) 点芯片开模型面板(复用模型切换的坐标+开面板检测)
        xy = await ev(_CHIP_XY_JS)
        if not xy:
            raise RuntimeError("未找到豆包模型选择器芯片")
        c0 = json.loads(xy)
        px, py = _phys(mm, c0["x"], c0["y"])
        opened = False
        for attempt in range(3):
            _ensure_fg(hwnd)
            await esc_panel()
            _real_click(px, py)
            await asyncio.sleep(2.2)
            if await ev(_PANEL_OPEN_JS) is True:
                opened = True
                break
            await asyncio.sleep(2.0)
        if not opened:
            raise RuntimeError("豆包模型面板未能打开(重试 3 次)")

        # 2) 已是目标档 → 直接返回(推理强度行文本形如「推理强度 高 ›」)
        cur_row = await ev(_EFFORT_ROW_JS)
        cur_txt = str((json.loads(cur_row) if cur_row else {}).get("text", ""))
        if level in cur_txt:
            await esc_panel()
            _dbg_doubao("effort already %s" % cur_txt)
            return "already:%s" % cur_txt

        # 3) 点「推理强度」行 → 二级菜单。
        #    注意: 二级菜单是 hover 展开 —— win32 真实点击会移动系统光标,
        #    光标离开父行瞬间菜单关闭(实测教训); 必须用**元素级 PointerEvent
        #    序列**(不移动真实光标, 菜单保持展开)。
        er = await ev(_EFFORT_ROW_JS)
        if not er:
            await esc_panel()
            raise RuntimeError("模型面板里没有「推理强度」项")
        ed = json.loads(er) if isinstance(er, str) else er

        # 4) 点目标档位 —— 一步式元素级点击: hover 父行保持二级菜单展开
        #    → 点档位(真实光标不动; 二级菜单 hover 前不存在, 不预检)
        # 元素级点击: 在目标元素上派发完整 pointer 序列(在页面内一步完成
        # hover 父行 → 子菜单 → 档位, 期间真实光标不动)
        click_js = r"""
          (async () => {
            const sleep = ms => new Promise(r => setTimeout(r, ms));
            const vis = e => e.offsetParent !== null;
            const fire = (el, cx, cy) => {
              const o = {bubbles: true, cancelable: true, view: window,
                         clientX: cx, clientY: cy, button: 0, isPrimary: true,
                         pointerId: 1, pointerType: 'mouse', detail: 1};
              for (const t of ['pointerover','pointerenter','pointermove',
                               'pointerdown','mousedown','pointerup',
                               'mouseup','click']) {
                const C = t.startsWith('pointer') ? PointerEvent : MouseEvent;
                el.dispatchEvent(new C(t, o));
              }
            };
            // ① hover 父行「推理强度」(保持其展开)
            const rows = [...document.querySelectorAll('div,button,[role=menuitem]')]
              .filter(e => { if (!vis(e)) return false;
                const t = (e.innerText || '').trim();
                return t.startsWith('推理强度') && t.length < 24
                    && e.getBoundingClientRect().height > 20; });
            if (!rows.length) return JSON.stringify({noRow: true});
            rows.sort((a, b) => a.getBoundingClientRect().height - b.getBoundingClientRect().height);
            const parent = rows[0];
            const pr = parent.getBoundingClientRect();
            fire(parent, pr.x + pr.width/2, pr.y + pr.height/2);
            // ② 等二级菜单展开动画
            await sleep(900);
            // ③ 点目标档位(最窄内层元素, 避开 h-38 外层容器)
            const LEVEL = __LEVEL__;
            const els = [...document.querySelectorAll('div')]
              .filter(e => { if (!vis(e)) return false;
                const t = (e.innerText || '').trim();
                if (t !== LEVEL) return false;
                const r = e.getBoundingClientRect();
                return r.width > 40 && r.width < 400 && r.height > 16
                    && r.height < 60; });
            if (!els.length) return JSON.stringify({noOpt: true});
            els.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
            const opt = els[0];
            const or_ = opt.getBoundingClientRect();
            fire(opt, or_.x + or_.width/2, or_.y + or_.height/2);
            return JSON.stringify({ok: true, level: LEVEL,
                                   parentY: Math.round(pr.y)});
          })()
        """.replace("__LEVEL__", json.dumps(level))
        res = await ev(click_js, await_promise=True)
        res_d = res if isinstance(res, dict) else json.loads(res or "{}")
        if not res_d.get("ok"):
            await esc_panel()
            raise RuntimeError("推理强度点击失败: %s" % res_d)
        await asyncio.sleep(2.2)

        # 5) Escape 关面板 + 回读芯片验证(芯片末词 = 档位名)
        await esc_panel()
        txt = ""
        for _ in range(6):
            chk = await ev(_CHIP_TEXT_JS)
            txt = str(chk or "")
            parts = txt.split()
            if parts and parts[-1] == level:
                _dbg_doubao("effort VERIFIED: %s (%s)" % (txt, level))
                return "verified:" + txt
            await asyncio.sleep(1.2)
        raise RuntimeError("豆包推理强度切换未生效(芯片仍为 %s)" % (txt or "未知"))


def select_effort(effort: str = "medium") -> str:
    """对外:切换豆包推理强度(low/medium/high/ultra/max → 低/中/高/极高/最高)。
    同步入口;失败抛 RuntimeError。"""
    with _doubao_lock:
        ensure_doubao()
        return asyncio.run(_select_effort_async(effort))


# ---------------- 每日签到(接口型) ----------------
# 2026-12-01 实测协议:
#   commonQuery 直接复用 App 自身 /alice/ 请求的 query(msToken/a_bogus 随取随用);
#   checkin 必须 Content-Type: application/json + body '{}' —— 裸 POST 静默失败({});
#   已签判据: landing/get 无 daily_signin 卡片(签到后卡片隐藏,按钮法不可靠)。
# 2026-12-02 重要修正: **a_bogus 签名与 query 绑定** —— entries[0] 的
# query 复用到 checkin 不一定兼容(服务端校验收紧时报 710010702
# system error)。改为按 path 分组收集 query, 逐个尝试直到 code=0。
_CHECKIN_JS = r"""
  (async () => {
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    // 按 path 分组收集 query(a_bogus 与 query 绑定, 逐个尝试)
    const byPath = {};
    for (const e of performance.getEntriesByType('resource')) {
      if (!e.name.includes('/alice/') || !e.name.includes('?')) continue;
      try {
        const u = new URL(e.name);
        // 2026-12-06: 保留每个 path 的**最新** query。旧逻辑保留第一条,
        // App 开机数小时后 a_bogus 已过期, 复用时服务端报 710010702;
        // 手动点击会生成新 a_bogus 所以能成功。
        byPath[u.pathname] = u.search;
      } catch (err) {}
    }
    const paths = Object.keys(byPath);
    if (!paths.length)
      return JSON.stringify({ok: false, err: 'no_alice_entries'});
    // v2.11(2026-12-06): 单请求 6s 超时 + 整体 20s 预算 —— 实测上游
    // 某 query 的 landing/get 可无响应挂死, awaitPromise 会拖到 CDP
    // 30s 超时(用户侧表现为签到异常且无原因)。宁可快速失败走 UI 兜底。
    const t0 = Date.now();
    const left = () => Date.now() - t0 < 20000;
    const hdrs = {'Content-Type': 'application/json'};
    const post = (path, q) => {
      const ac = new AbortController();
      const tid = setTimeout(() => ac.abort(), 6000);
      return fetch('https://www.doubao.com' + path + q,
        {method: 'POST', credentials: 'include', headers: hdrs,
         body: '{}', signal: ac.signal})
        .then(r => r.json())
        .finally(() => clearTimeout(tid));
    };

    // ① 查状态(任一 query 可用的 landing/get)
    let g = null;
    for (const p of paths) {
      if (!left()) break;
      try {
        g = await post('/alice/ug/campaign/landing/get', byPath[p]);
        if (g && (g.data !== undefined)) break;
      } catch (err) {}
      await sleep(500);
    }
    if (!g) return JSON.stringify({ok: false, err: 'get_fail_all_queries'});
    const card = (g?.data?.landing_cards || [])
      .find(c => c.card_code === 'daily_signin');
    if (!card)
      return JSON.stringify({ok: true, already: true, source: 'no_card'});
    const btn = card.buttons?.[0]?.content || '';
    if (!/立即签到/.test(btn))
      return JSON.stringify({ok: true, already: true, source: 'button:' + btn});

    // ② 签到: 遍历 query 直到 code=0(a_bogus 兼容性不可预知)
    const tries = [];
    let last = null;
    for (const p of paths) {
      if (!left()) break;
      try {
        const c = await post('/alice/ug/campaign/landing/checkin', byPath[p]);
        tries.push({from: p.slice(-30), code: c?.code});
        if (c?.code === 0 && c?.data?.checked_in === true) {
          const d = c.data;
          return JSON.stringify({ok: true, already: false,
                                 date: d.checkin_date,
                                 streak: d.continuous_days,
                                 reward: d.reward_amount,
                                 via_query: p.slice(-30)});
        }
        if (c?.code === 0) {
          // code=0 但无 checked_in 字段 → 可能已签, 查一次状态确认
          const g2 = await post('/alice/ug/campaign/landing/get', byPath[p]);
          const c2 = (g2?.data?.landing_cards || [])
            .find(x => x.card_code === 'daily_signin');
          if (!c2)
            return JSON.stringify({ok: true, already: true,
                                   source: 'no_card_after_checkin'});
        }
        last = c;
      } catch (err) {
        tries.push({from: p.slice(-30), err: String(err).slice(0, 50)});
      }
      await sleep(600);
    }
    return JSON.stringify({ok: false, err: 'not_checked_all_queries',
                           budget: left() ? 0 : 1,
                           tries: tries.slice(0, 6)});
  })()
"""


async def _checkin_async() -> dict:
    import websockets
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            mid = eid[0]
            await ws.send(json.dumps({"id": mid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == mid:
                    return m

        # 2026-12-06: 等页面/网络就绪。自动签到常在冷启动后立刻执行,
        # 此时 performance 里还没有 /alice/ 请求(query/a_bogus 未生成),
        # 旧逻辑直接报 no_alice_entries; 手动签到因页面已加载所以成功。
        probe = ("JSON.stringify({ready: document.readyState,"
                 " n: performance.getEntriesByType('resource')"
                 ".filter(e => e.name.includes('/alice/')).length})")
        for _ in range(12):
            try:
                pr = await call("Runtime.evaluate",
                                {"expression": probe, "returnByValue": True})
                pv = (pr.get("result") or {}).get("result", {}).get("value")
                st = json.loads(pv) if pv else {}
            except Exception:
                st = {}
            if st.get("ready") == "complete" and int(st.get("n") or 0) >= 5:
                break
            await asyncio.sleep(2)

        r = await call("Runtime.evaluate", {"expression": _CHECKIN_JS,
                                            "returnByValue": True,
                                            "awaitPromise": True})
        res = (r.get("result") or {}).get("result", {})
        raw = res.get("value")
        try:
            return json.loads(raw) if raw else {"ok": False, "err": "empty"}
        except (ValueError, TypeError):
            return {"ok": False, "err": "bad_json", "raw": str(raw)[:200]}


def checkin() -> dict:
    """豆包每日签到(接口型优先, UI 点击兜底)。返回
    {ok, already, date, streak, reward} / {ok:False, err}。"""
    with _doubao_lock:
        ensure_doubao()
        try:
            r = asyncio.run(_checkin_async())
        except Exception as exc:
            r = {"ok": False, "err": "checkin_exc:%s" % exc}
        # UI 点击兜底: 接口型失败(冷启动 no_alice_entries / a_bogus 过期
        # 710010702 / 服务端收紧)都走一次头像菜单「立即签到」真点击。
        # 2026-12-06: 旧逻辑只在 not_checked* 时兜底, 冷启动 no_alice_entries
        # 和 checkin_exc 会直接失败; 手动点击却成功。
        if not r.get("ok"):
            try:
                import doubao_ui_checkin
                ui = asyncio.run(
                    doubao_ui_checkin.run_async(_chat_url()))
                if ui.get("ok"):
                    r = ui
                    r["via"] = "ui_click"
                else:
                    # v2.10: 保存 UI 兜底失败原因(诊断上游 710010702 用)
                    r["ui_fallback"] = ui
            except Exception as exc:
                r["ui_fallback"] = {"ok": False, "err": str(exc)[:120]}
                _dbg_doubao("ui fallback exc: %s" % str(exc)[:80])
        _dbg_doubao("checkin -> %s" % r)
        return r


def visibility() -> dict:
    """运行/CDP/窗口可见性(配置页执行体卡数据源,v2.3)。"""
    import winproc
    exe = "Doubao.exe"
    running = winproc.proc_running(exe)
    alive = cdp_alive(timeout=0.8)
    visible = bool(winproc.find_window(exe)) if (running or alive) else False
    return {"running": running or alive, "cdp": alive, "visible": visible}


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
        url = _chat_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                      "params": {"expression": STOP_JS,
                                                 "returnByValue": True}}))
            pt = None
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == 1:
                    res = (m.get("result") or {}).get("result", {})
                    pt = res.get("value")
                    break
            if not pt:
                return False
            pnt = json.loads(pt)
            for ev in ("mousePressed", "mouseReleased"):
                await ws.send(json.dumps(
                    {"id": 2, "method": "Input.dispatchMouseEvent",
                     "params": {"type": ev, "x": pnt["x"], "y": pnt["y"],
                                "button": "left", "clickCount": 1}}))
            return True

    try:
        return asyncio.run(_go())
    except Exception:
        return False
