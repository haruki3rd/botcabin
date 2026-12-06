# -*- coding: utf-8 -*-
"""trae_driver.py —— Trae CN 桌面端驱动(v1.1.1:工作区启动 + 自动确认 + 稳定判停)。

原理(实测):
  Trae CN(字节,VSCode fork)以 --remote-debugging-port=9225 启动后,
  聊天输入框 = 主文档 .chat-input-v2-input-box-editable(contenteditable div);
  发送 = CDP Input.insertText(可信文本) + Input.dispatchKeyEvent(可信回车);
  回复 = 轮询 document.body.innerText 尾部(文本稳定后返回)。

v1.1.1 关键修复(实测结论):
  1) 沙箱限制: Trae agent 默认 filesystem.default=read_only,工作区外写入被拒。
     必须带工作区目录启动(exe --remote-debugging-port=9225 <ws>)。
     驱动固定使用 ~/TraeWorkspace;ws_flag(data/trae_ws_flag.json)记录
     "当前调试实例是否由本驱动带工作区启动",不是则重启补工作区。
  2) 首启引导/信任对话框: 轮询期间自动点击 确认/允许/信任/Trust 类按钮。
  3) 回复判停: 旧逻辑 len>200 立即返回(页面文本天然超 200);
     改为 连续 3 次(15s)尾部长度无增长 且 已有回复 时返回。

与 CodeBuddy 驱动的差异:
  - 端口 9225(独立,可与 CB 9223 并存)
  - 聊天在主文档(无内层 frame)
  - 输入用 CDP Input.insertText(JS execCommand 不被 ProseMirror 接受)

安全边界:固定 127.0.0.1:9225;只投任务文本、只收结论文本。
"""
import asyncio
import http.client
import json
import threading
import time
from pathlib import Path

from cdp_driver import _dbg  # 复用:调试日志

TRADE_PORT = 9225
TRADE_HOST = "127.0.0.1"
TRADE_EXE_NAMES = ("Trae CN.exe", "Trae.exe")
TRADE_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/Trae CN" / "Trae CN.exe",
    Path.home() / "AppData/Local/Programs/Trae" / "Trae.exe",
]
POLL_TIMEOUT = 180
_trae_lock = threading.Lock()

# v1.1.1: 固定工作区(沙箱放行写入的前提)
TRAE_WORKSPACE = Path.home() / "TraeWorkspace"
WS_FLAG = Path(__file__).resolve().parent.parent / "data" / "trae_ws_flag.json"

# 轮询期间自动点掉的对话框(信任/授权/确认)
_CONFIRM_JS = (
    "(function(){const kws=['\u786e\u8ba4','\u5141\u8bb8','\u6279\u51c6','\u4fe1\u4efb',"
    "'trust','confirm','allow','authorize'];"
    "const btns=document.querySelectorAll('button,[role=button],.monaco-button,div[class*=button]');"
    "for(const b of btns){const r=b.getBoundingClientRect();"
    "if(r.width<5||r.height<5)continue;"
    "const t=(b.innerText||'').trim();if(!t||t.length>40)continue;"
    "const tl=t.toLowerCase();"
    "if(kws.some(function(k){return tl.indexOf(k)>=0;})){b.click();return 'clicked:'+t;}}"
    "return 'none';})()"
)

# v1.2.0 聊天域尾部(2026-11-29): 从输入框向上找聊天面板(高>400)取尾部,
# 隔离设置面板/侧栏文本污染(body 尾部曾被"账号/用量管理/每日签到"占满)。
_CHAT_PANEL_TAIL_JS = (
    # v1.3.0 (2026-12-01 C1 实锤修复): 面板 tail 含输入区工具栏
    # ("@ 添加上下文，/ 使用命令和技能"/时间戳), 短回复时 marker 段
    # 尾部全是它。改为只拼「输入区容器之前」的兄弟节点(=消息列表);
    # 结构变化时回退旧行为, 不致空收集。
    "(function(){"
    "const ed=document.querySelector('.chat-input-v2-input-box-editable');"
    "let p=ed;while(p&&p.parentElement){p=p.parentElement;"
    "const r=p.getBoundingClientRect();if(r.height>400)break;}"
    "if(!(p&&p.getBoundingClientRect().height>400))"
    "return (document.body.innerText||'').slice(-600);"
    "let ib=ed;while(ib&&ib.parentElement!==p)ib=ib.parentElement;"
    "if(!ib)return (p.innerText||'').slice(-900);"
    "let acc='';"
    "for(const c of p.children){if(c===ib)break;acc+=(c.innerText||'')+'\\n';}"
    "if(!acc.trim())return (p.innerText||'').slice(-900);"
    "return acc.slice(-900);})()"
)


def _dbg_trae(msg: str) -> None:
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


def trae_running() -> bool:
    return any(_proc_image_path(n) for n in TRADE_EXE_NAMES)


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(TRADE_HOST, TRADE_PORT, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


def _find_trae_exe():
    for name in TRADE_EXE_NAMES:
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
                            if "trae" not in display.lower():
                                continue
                            for vname in ("DisplayIcon", "InstallLocation"):
                                try:
                                    v = (winreg.QueryValueEx(sk, vname)[0] or "").strip()
                                except OSError:
                                    continue
                                cand = Path(v.strip('"').split(",")[0])
                                if cand.suffix.lower() == ".exe" and cand.exists():
                                    return cand
                                if cand.is_dir():
                                    for name in TRADE_EXE_NAMES:
                                        e = cand / name
                                        if e.exists():
                                            return e
                    except OSError:
                        continue
    for c in TRADE_CANDIDATES:
        if c.exists():
            return c
    return None


def _kill_trae() -> None:
    import subprocess
    for name in TRADE_EXE_NAMES:
        subprocess.run(["taskkill", "/IM", name, "/F"],
                       capture_output=True, text=True, shell=False)


def _shell_launch(exe: Path, params: str) -> None:
    """ShellExecuteW 分离启动(Windows 原生,不经 shell,无命令拼接)。"""
    import ctypes
    r = ctypes.windll.shell32.ShellExecuteW(None, "open", str(exe), params, None, 1)  # SW_SHOWNORMAL
    if r <= 32:
        raise RuntimeError("ShellExecute failed rc=%s" % r)


def _launch_trae(exe: Path):
    """带固定工作区启动(沙箱只放行工作区内写入的前提)。

    v1.1.3 自包含:session 0 守护里走 schtasks /IT 转交(cdp_driver 辅助);
    用户会话里 ShellExecuteW 原生分离启动。"""
    try:
        TRAE_WORKSPACE.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    params = '--remote-debugging-port=%d "%s"' % (TRADE_PORT, TRAE_WORKSPACE)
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
            launched = bool(_launch_in_user_session(exe, [
                "--remote-debugging-port=%d" % TRADE_PORT, str(TRAE_WORKSPACE)]))
        except Exception:
            launched = False
    if not launched:
        _shell_launch(exe, params)
    _dbg_trae("trae launch ws=%s" % TRAE_WORKSPACE)


def _ws_ready() -> bool:
    """当前 9225 实例是否由本驱动带工作区启动过。"""
    try:
        data = json.loads(WS_FLAG.read_text(encoding="utf-8"))
        return data.get("workspace") == str(TRAE_WORKSPACE)
    except Exception:
        return False


def _mark_ws() -> None:
    try:
        WS_FLAG.parent.mkdir(parents=True, exist_ok=True)
        WS_FLAG.write_text(json.dumps({"workspace": str(TRAE_WORKSPACE)},
                                      ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def ensure_trae() -> str:
    """保证 Trae 以调试口+固定工作区运行。"""
    if cdp_alive() and _ws_ready():
        return "cdp-ready"
    exe = _find_trae_exe()
    if not exe:
        raise RuntimeError("未找到 Trae 可执行文件(请确认已安装 Trae)")
    if trae_running():
        _dbg_trae("trae running (cdp=%s ws_flag=%s) -> restart with workspace"
                  % (cdp_alive(), _ws_ready()))
        _kill_trae()
        time.sleep(3)
    _launch_trae(exe)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            _mark_ws()
            return "cdp-ready"
    raise RuntimeError("Trae 调试口未能启动")


async def _page_url():
    conn = http.client.HTTPConnection(TRADE_HOST, TRADE_PORT, timeout=5)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8"))
    conn.close()
    cands = [p for p in pages if p.get("type") == "page"
             and p.get("webSocketDebuggerUrl")]
    if not cands:
        raise RuntimeError("Trae 无可驱动页面")
    # 优先 workbench 主窗口(vscode-file://),排除安装器/更新页(file:///)
    for p in cands:
        if (p.get("url") or "").startswith("vscode-file://"):
            return p["webSocketDebuggerUrl"]
    return cands[0]["webSocketDebuggerUrl"]


def _wait_page_ready(timeout_s: float = 45.0) -> bool:
    """等 workbench 页面注册(冷启动竞态: CDP 端口先起, 页面晚 ~20s)。

    自主签到没有 verify_claims 那样的外层重试, 必须在驱动内等待,
    否则会以「Trae 无可驱动页面」误判失败并回落聊天派发。
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            asyncio.run(_page_url())
            return True
        except Exception:
            time.sleep(3)
    return False


async def _trae_send_async(text: str, timeout: float) -> str:
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 20
            while asyncio.get_event_loop().time() < dl:
                m = json.loads(await asyncio.wait_for(
                    ws.recv(), timeout=max(dl - asyncio.get_event_loop().time(), 0.1)))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")

        # 等待聊天输入框就绪(首启信任对话框/工作区加载会挡住 UI)
        # 视图恢复(2026-11-29 实测): 停在设置页时收集到的是设置文本而非回复。
        # 检测设置页特征 → Escape 退出 → 再等聊天框。
        ready = False
        for _ in range(12):
            rv = await call("Runtime.evaluate", {
                "expression":
                    "!!document.querySelector('.chat-input-v2-input-box-editable')",
                "returnByValue": True})
            if rv is True:
                ready = True
                break
            try:
                settings_hit = await call("Runtime.evaluate", {
                    "expression":
                        "/(系统代理|默认打开方式|导入后将覆盖)/.test("
                        "document.body.innerText||'')",
                    "returnByValue": True})
                if settings_hit is True:
                    # 设置页是编辑器 Tab(VSCode 系): Ctrl+W 关 Tab 回聊天;
                    # Escape 对编辑器 Tab 无效(实测)。
                    for mod in (2,):  # Ctrl
                        for typ in ("keyDown", "keyUp"):
                            await call("Input.dispatchKeyEvent",
                                       {"type": typ, "modifiers": mod,
                                        "key": "w", "code": "KeyW",
                                        "windowsVirtualKeyCode": 87})
                    _dbg("trae settings view detected -> Ctrl+W close tab")
            except Exception:
                pass
            try:
                await call("Runtime.evaluate",
                           {"expression": _CONFIRM_JS, "returnByValue": True})
            except Exception:
                pass
            await asyncio.sleep(3)
        if not ready:
            raise RuntimeError("Trae 聊天输入框未就绪(可能停在信任/引导对话框)")

        # 注:Trae 不用快捷键新建任务 —— 实测 Ctrl+Alt+N 会把视图切到设置面板
        # (v1.1.7 撤回)。任务送达即用当前会话,回复用"与发送前不同"作防护。

        # 聚焦输入框(真实点击)
        box = await call("Runtime.evaluate", {
            "expression":
                "(()=>{const e=document.querySelector('.chat-input-v2-input-box-editable');"
                "const r=e.getBoundingClientRect();"
                "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()",
            "returnByValue": True})
        pt = json.loads(box)
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": pt["x"], "y": pt["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": pt["x"], "y": pt["y"],
                    "button": "left", "clickCount": 1})
        await asyncio.sleep(0.5)

        # v1.1.5 发送前快照(实测教训:不校验发送就会把旧会话尾巴当结论)
        # v1.2.0: 与收集同域(聊天面板尾部),基线/收集域一致才可比
        pre = str(await call("Runtime.evaluate", {
            "expression": _CHAT_PANEL_TAIL_JS, "returnByValue": True}) or "")
        marker = text.strip()[:20]

        # 可信文本插入
        await call("Input.insertText", {"text": text})
        await asyncio.sleep(0.5)

        async def try_send():
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent",
                           {"type": typ, "key": "Enter", "code": "Enter",
                            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

        # 发送生效校验(三级):回车 → 发送按钮 → 再回车。
        # v1.1.8 修正:编辑器清空可能早于首次采样(实测任务已执行却判"未生效")。
        # 判据改为「编辑器已空 且 (正文含 marker 或 正文相对发送前有变化)」;
        # 编辑器空 = 文字已提交(无论气泡是否渲染出 marker)。
        sent = False
        await try_send()
        for stage in (1, 2, 3):
            await asyncio.sleep(3)
            st = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const M = __MARK__;
                      const ed = document.querySelector('.chat-input-v2-input-box-editable');
                      const edText = ed ? (ed.innerText || '') : '';
                      const body = document.body.innerText || '';
                      return JSON.stringify({
                        bodyHas: body.includes(M),
                        editorHas: edText.includes(M),
                        editorLen: edText.trim().length,
                        bodyChanged: body !== __PRE__
                      });
                    })()
                """.replace("__MARK__", json.dumps(marker)).replace("__PRE__", json.dumps(pre)),
                "returnByValue": True})
            try:
                d = json.loads(st or "{}")
            except Exception:
                d = {}
            # 提交成功:编辑器不含 marker(文字已发出) 且 (正文命中 marker 或正文已变化)
            if not d.get("editorHas") and (d.get("bodyHas") or d.get("bodyChanged")):
                sent = True
                _dbg_trae("send verified at stage-%d (editor=%s bodyHas=%s changed=%s)"
                          % (stage, d.get("editorLen"), d.get("bodyHas"), d.get("bodyChanged")))
                break
            if stage == 1:
                # 升级:点发送按钮(双语 aria-label / 邻近输入框的按钮)
                await call("Runtime.evaluate", {
                    "expression":
                        "(()=>{const b=[...document.querySelectorAll('button')]"
                        ".find(x=>{const a=(x.getAttribute('aria-label')||'');"
                        "return (/send|\\u53d1\\u9001/i.test(a))&&x.offsetParent!==null;});"
                        "if(b){b.click();return 'clicked';}return 'none';})()",
                    "returnByValue": True})
            elif stage == 2:
                await try_send()
        if not sent:
            raise RuntimeError("Trae 发送未生效(回车/发送按钮均无效,输入框未提交)")

        # 轮询回复:自动确认 + 文本稳定判停。v1.1.6:只认与发送前不同的内容
        # (旧历史列表文本恒定,曾被误当结论返回)。
        # v1.2.1 聊天域收集(2026-11-29): body 尾部会被设置面板/侧栏文本占满
        # (实测 ok=True 但回复里全是"账号/用量管理/每日签到")。从输入框向上
        # 找聊天面板(h>400)取其尾部;找不到面板时退回 body 尾部。
        pre_tail = pre[-600:]
        deadline = time.time() + timeout
        best = ""
        prev_seg_key = ""
        stable = 0
        while time.time() < deadline:
            await asyncio.sleep(5)
            try:
                await call("Runtime.evaluate",
                           {"expression": _CONFIRM_JS, "returnByValue": True})
            except Exception:
                pass
            tail = str(await call("Runtime.evaluate", {
                "expression": _CHAT_PANEL_TAIL_JS, "returnByValue": True}) or "")
            # v1.2.1 锚定修复(2026-11-29 VM 实锤): 历史里挂着 11-24 的旧
            # "Abnormally stopped"失败,"取最长文本"会选中旧历史→误判额度
            # 不足(而账号实际有额度,当晚新探测"8"/"6"都成功)。改为锚定
            # 发送标记: 只看 marker 最后出现位置之后的段落,对段落判稳定。
            idx = tail.rfind(marker) if marker else -1
            seg = tail[idx:] if idx >= 0 else ""
            seg_key = seg[-400:]
            if seg and seg_key == prev_seg_key:
                stable += 1
            else:
                stable = 0
            prev_seg_key = seg_key
            if marker in tail and stable >= 3 and seg.strip():
                best = seg
                break
            if stable >= 6 and best and best != pre_tail and not best.startswith(marker):
                best = tail[-400:]
                break
        # v1.2.1 段落净化: 去掉任务回显行与 UI 噪声行,只留 TRAE 的回复
        # v1.3.0 补输入框工具栏中文变体与时间戳行(2026-12-01 C1 实锤)
        import re as _re
        UI_NOISE = ("TRAE", "Thought", "思考过程", "Generated by AI", "Auto",
                    "Manual Approval", "Ready for Update", "Restart to Update",
                    "Agent", "Seed-Code", "DeepSeek", "Kimi", "GLM", "Qwen",
                    "MiniMax", "豆包", "@ for context", "自动审批", "IDE",
                    "@ 添加上下文", "添加上下文", "使用命令和技能",
                    "/ 使用命令和技能", "使用命令和技能 ")
        _ts_re = _re.compile(r"^\d{1,2}:\d{2}$")
        lines = []
        for ln in (best or "").splitlines():
            t = ln.strip()
            if not t or t in UI_NOISE or t.replace("%", "").isdigit() \
                    or _ts_re.match(t) \
                    or marker and t.startswith(marker[:16]):
                continue
            # 工具栏组合行("@ 添加上下文，/ 使用命令和技能"可能粘成一整行)
            if "添加上下文" in t and "使用命令" in t:
                continue
            lines.append(t)
        best = "\n".join(lines).strip() or (best or "")
        # v1.1.4: 额度/异常识别 —— 只对**锚定段**判定(2026-11-29 教训:
        # 历史里的旧失败文本会污染全量判定,把有额度的账号误报没额度)
        low = best.lower()
        for mark in ("out of credits", "not enough credits",
                     "abnormally stopped", "insufficient"):
            if mark in low:
                raise RuntimeError("Trae 本轮回复含异常标记(%s),任务未执行" % mark)
        # 注: 不做"设置页文本"纯度检查——设置面板文本常驻 body 尾部(分屏),
        # 聊天正常时也会命中(2026-11-29 误伤实测)。视图正确性由发送校验
        # (编辑器已提交)+ ready 阶段的 Ctrl+W 恢复保证。
        return best


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT) -> str:
    """对外:投递任务并等待 Trae 完成,返回回复文本。同步入口。"""
    with _trae_lock:
        ensure_trae()
        return asyncio.run(_trae_send_async(text, timeout))


# ---------------- 模型选择(v1.1.6) ----------------
# 实测 Trae CN 模型下拉(2026-11-24,倍率):
#   Seed-Code 0.06x(专属补贴,最便宜) / DeepSeek-V4.1-Flash 0.06x(闲时)
#   / MiMo-V2.6-Flash 0.06x / Seed-2.1-Turbo 0.20x / GLM-5.3-Flash 0.08x
#   / Qwen3.8-Flash 0.08x / MiniMax-M3.1-Flash 0.09x / Seed-2.1-Pro 0.80x ...
# 注: Trae 无 0.00x 免费档,最便宜即 0.06x 补贴档。
TRAE_CHEAPEST = "Seed-Code"


async def _select_model_async(name: str) -> str:
    """点开聊天下方模型芯片 → 选目标模型 → 回读芯片文本验证。"""
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")
            return None

        async def click_at(x, y):
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": x, "y": y, "button": "left", "clickCount": 1})

        # 1) 找模型芯片(v1.1.9:用实测确认的精确类名 icd-model-select-trigger,
        #    兜底才用品牌词扫描 —— 之前按 y 坐标+品牌猜,会点到工具栏容器)
        chip = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const vis = e => e.offsetParent !== null;
                  let e = document.querySelector('button.icd-model-select-trigger');
                  if (!e || !vis(e)) {
                    const brand = /^(Seed-|Sonus|DeepSeek|GLM-|Kimi|Doubao|Qwen|MiMo|MiniMax|Step-)/i;
                    const hits = [...document.querySelectorAll('button,div,span')].filter(x => {
                      if (!vis(x)) return false;
                      const t = (x.innerText || '').trim();
                      const r = x.getBoundingClientRect();
                      return t && t.length < 40 && r.y > 400 && brand.test(t)
                          && r.width > 30 && r.width < 400 && r.height > 12 && r.height < 70;
                    });
                    hits.sort((a, b) => b.getBoundingClientRect().y - a.getBoundingClientRect().y);
                    e = hits[0];
                  }
                  if (!e) return null;
                  const r = e.getBoundingClientRect();
                  return JSON.stringify({text: (e.innerText || '').trim(),
                                         x: Math.round(r.x + r.width / 2),
                                         y: Math.round(r.y + r.height / 2)});
                })()
            """, "returnByValue": True})
        if not chip:
            raise RuntimeError("未找到 Trae 模型芯片")
        c0 = json.loads(chip)
        if name.lower() in c0["text"].lower():
            _dbg_trae("model already " + c0["text"])
            return "already:" + c0["text"]

        await click_at(c0["x"], c0["y"])
        await asyncio.sleep(1.6)

        # 2) 在展开的下拉里找目标选项(文本以目标名开头,含倍率的整行)
        target = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const vis = e => e.offsetParent !== null;
                  const NAME = __NAME__;
                  const rows = [...document.querySelectorAll('div,li,[role=option]')].filter(e => {
                    if (!vis(e)) return false;
                    const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (!t || t.length > 90) return false;
                    const r = e.getBoundingClientRect();
                    return r.width > 80 && r.height > 16 && t.startsWith(NAME);
                  });
                  if (!rows.length) return null;
                  rows.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
                  const e = rows[0];
                  const r = e.getBoundingClientRect();
                  return JSON.stringify({label: (e.innerText || '').trim().slice(0, 40),
                                         x: Math.round(r.x + r.width / 2),
                                         y: Math.round(r.y + r.height / 2)});
                })()
            """.replace("__NAME__", json.dumps(name)), "returnByValue": True})
        if not target:
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent", {"type": typ, "key": "Escape",
                                                      "code": "Escape",
                                                      "windowsVirtualKeyCode": 27})
            raise RuntimeError("Trae 模型下拉里没有 %s" % name)
        tgt = json.loads(target)
        await click_at(tgt["x"], tgt["y"])
        await asyncio.sleep(1.2)

        # 3) 回读芯片验证(精确类名,兜底品牌扫描)
        for _ in range(5):
            chk = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const vis = e => e.offsetParent !== null;
                      const b = document.querySelector('button.icd-model-select-trigger');
                      if (b && vis(b)) return (b.innerText || '').trim();
                      const brand = /^(Seed-|Sonus|DeepSeek|GLM-|Kimi|Doubao|Qwen|MiMo|MiniMax|Step-)/i;
                      const hits = [...document.querySelectorAll('button,div,span')].filter(x => {
                        if (!vis(x)) return false;
                        const t = (x.innerText || '').trim();
                        const r = x.getBoundingClientRect();
                        return t && t.length < 40 && r.y > 400 && brand.test(t)
                            && r.width > 30 && r.width < 400 && r.height < 70;
                      });
                      if (!hits.length) return '';
                      hits.sort((a, b2) => b2.getBoundingClientRect().y - a.getBoundingClientRect().y);
                      return (hits[0].innerText || '').trim();
                    })()
                """, "returnByValue": True})
            if chk and name.lower() in str(chk).lower():
                _dbg_trae("model VERIFIED: %s (clicked %s)" % (chk, tgt["label"]))
                return "verified:" + str(chk)
            await asyncio.sleep(1)
        raise RuntimeError("Trae 模型切换未生效(芯片仍为 %s)" % chk)


def select_model(name: str = TRAE_CHEAPEST) -> str:
    """对外:切换 Trae 模型(默认最便宜的 Seed-Code 0.06x)。同步入口。"""
    with _trae_lock:
        ensure_trae()
        return asyncio.run(_select_model_async(name))


_CHIP_TEXT_JS = r"""
  (() => {
    const vis = e => e.offsetParent !== null;
    const b = document.querySelector('button.icd-model-select-trigger');
    if (b && vis(b)) return (b.innerText || '').trim();
    const brand = /^(Seed-|Sonus|DeepSeek|GLM-|Kimi|Doubao|Qwen|MiMo|MiniMax|Step-)/i;
    const hits = [...document.querySelectorAll('button,div,span')].filter(x => {
      if (!vis(x)) return false;
      const t = (x.innerText || '').trim();
      const r = x.getBoundingClientRect();
      return t && t.length < 40 && r.y > 400 && brand.test(t)
          && r.width > 30 && r.width < 400 && r.height > 12 && r.height < 70;
    });
    if (!hits.length) return '';
    hits.sort((a, b2) => b2.getBoundingClientRect().y - a.getBoundingClientRect().y);
    return (hits[0].innerText || '').trim();
  })()
"""


def current_model() -> str:
    """读当前模型芯片文本(切换失败时如实记录实际档; 读不到返回空串)。"""
    async def _go():
        import websockets
        url = await _page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            await ws.send(json.dumps(
                {"id": 1, "method": "Runtime.evaluate",
                 "params": {"expression": _CHIP_TEXT_JS,
                            "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == 1:
                    res = (m.get("result") or {}).get("result", {})
                    return res.get("value") or ""
    try:
        return asyncio.run(_go()).strip()
    except Exception:
        return ""


# ---------------- 每日签到(头像菜单 win32 真点击) ----------------
# 2026-12-01 实测协议(全流程截图验证, Credits 564→664):
#   聊天派发不可用 —— Trae agent 以账号安全为由拒绝代签;
#   入口: 顶栏头像(.icube-user-profile-wrapper) → 下拉菜单 → 「签到」按钮;
#   头像菜单是独立 BrowserWindow(CDP 不可见), 必须系统级真鼠标点击;
#   签到按钮视口坐标 = (头像x - 21, 162)(菜单固定布局, 2026-12-01 实测);
#   验证: 顶栏 Credits aria-label 余额变化(+100)。
_WIN_METRICS_JS = ("JSON.stringify({ax:(function(){var e=document.querySelector"
                   "('.icube-user-profile-wrapper');if(!e)return null;"
                   "var r=e.getBoundingClientRect();return r.x+r.width/2;})(),"
                   "sx: window.screenX, sy: window.screenY,"
                   "ow: window.outerWidth, oh: window.outerHeight,"
                   "iw: window.innerWidth, ih: window.innerHeight,"
                   "dpr: window.devicePixelRatio})")

_CREDITS_JS = ("JSON.stringify({credits: Number((document.querySelector"
               "('.icube-titlebar-cn-free-upgrade-button')"
               "?.getAttribute('aria-label')||'').replace(/[^\\d.]/g,''))||null})")


def _find_trae_hwnd():
    """Trae 主窗口句柄(最大可见窗口, 进程 exe 含 trae)。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    best = [None, 0]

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
            if "trae" not in buf.value.lower():
                return True
        finally:
            kernel32.CloseHandle(h)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best[1]:
            best[0], best[1] = hwnd, area
        return True

    user32.EnumWindows(enumproc(cb), 0)
    return best[0]


def _phys_screen(m, vx, vy):
    """视口 CSS 坐标 → 物理屏幕坐标(边框修正 × dpr, 同 doubao 套路)。"""
    border = (m["ow"] - m["iw"]) / 2.0
    return (int((m["sx"] + border + vx) * m["dpr"]),
            int((m["sy"] + (m["oh"] - m["ih"] - border) + vy) * m["dpr"]))


def _win_click(px, py) -> None:
    """系统级真点击(SetCursorPos + mouse_event);独立窗口菜单只认这个。"""
    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(px), int(py))
    time.sleep(0.4)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.12)
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    time.sleep(0.3)


def _locate_button_near(px, py, half_w=55, half_h=32):
    """在预期点附近搜索签到按钮色块的真实中心(跨分辨率校准层)。

    菜单相对头像有 ±10px 级漂移(2026-12-01 三窗口尺寸实测), 固定偏移
    不可靠。检测规则: 按钮是与深色菜单背景差异>40 的圆角色块
    (亮态「签到」近白 / 灰态「已签到」中灰, 两者都认)。
    返回物理坐标或 None。
    """
    try:
        from PIL import ImageGrab
    except Exception:
        # 无 Pillow: 像素定位层不可用, 交回估算点/放弃(IPC 主通道不受影响)
        return None
    shot = ImageGrab.grab().convert("L")
    x0, y0 = int(px - half_w), int(py - half_h)
    x1, y1 = int(px + half_w), int(py + half_h)
    region = shot.crop((x0, y0, x1, y1))
    w, h = region.size
    pxs = region.load()
    # 背景色 = 区域四角中值(菜单深底)
    corners = [pxs[3, 3], pxs[w - 4, 3], pxs[3, h - 4], pxs[w - 4, h - 4]]
    bg = sorted(corners)[1]
    xs, ys, n = 0, 0, 0
    for yy in range(h):
        for xx in range(w):
            if abs(pxs[xx, yy] - bg) > 40:
                xs += xx
                ys += yy
                n += 1
    if n < 200:  # 按钮至少应有几百个差异像素
        return None
    # 防误判: 色块占比过高(整片区域都是异色=没开菜单/盖了别的窗)
    if n > (w * h) * 0.55:
        return None
    return (x0 + xs / n, y0 + ys / n)


# ---------------- 原生 IPC 签到(v2.10, 2026-12-05) ----------------
# Trae 新版把签到收进主进程 IPC(2026-12 实测, 旧版头像点击路径的
# 积分芯片已被 UI 更新隐藏: .icube-titlebar-cn-free-upgrade-button
# 带 hidden 类, aria-label 为空, _CREDITS_JS 恒为 null)。
# 主窗口/沙箱窗口均暴露 window.vscode.ipcRenderer, 可直接 invoke:
#   fetchCheckinCreditsStatus → {status:200, data:{checked_in, credits,
#                                extra_credits, enable, ...}}
#   claimCheckinCredits       → {status:200, data:{code:0,...},
#                                beijingDayKey}
# 优点: 服务端状态镜像, 不依赖像素/余额读数, claim 幂等。
_IPC_STATUS = "vscode:sandbox::main-invoke-fetchCheckinCreditsStatus"
_IPC_CLAIM = "vscode:sandbox::main-invoke-claimCheckinCredits"

_IPC_JS = """(async () => {
  try {
    const r = await window.vscode.ipcRenderer.invoke('%s');
    return JSON.stringify({ok: true, r});
  } catch (e) {
    return JSON.stringify({ok: false, err: String(e).slice(0, 200)});
  }
})()"""


async def _ipc_status_async() -> dict:
    """只读: IPC 查积分状态(不做签到动作); 失败返回 {}。"""
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=10 * 1024 * 1024) as ws:
        await ws.send(json.dumps(
            {"id": 1, "method": "Runtime.evaluate",
             "params": {"expression": _IPC_JS % _IPC_STATUS,
                        "returnByValue": True, "awaitPromise": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if m.get("id") == 1:
                res = (m.get("result") or {}).get("result", {})
                try:
                    j = json.loads(res.get("value") or "{}")
                except (ValueError, TypeError):
                    return {}
                r = j.get("r") or {}
                if j.get("ok") and r.get("status") == 200:
                    return r.get("data") or {}
                return {}


def credits_status() -> dict:
    """对外只读: Trae 积分余额/签到状态 {credits, checked_in, ...};
    Trae 未运行或 IPC 不可用返回 {}(调用方优雅降级)。"""
    try:
        return asyncio.run(_ipc_status_async())
    except Exception:
        return {}


async def _ipc_checkin_async() -> dict:
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=10 * 1024 * 1024) as ws:
        eid = [0]

        async def ev(expr):
            eid[0] += 1
            mid = eid[0]
            await ws.send(json.dumps(
                {"id": mid, "method": "Runtime.evaluate",
                 "params": {"expression": expr, "returnByValue": True,
                            "awaitPromise": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == mid:
                    res = (m.get("result") or {}).get("result", {})
                    return res.get("value")

        async def ipc(channel):
            raw = await ev(_IPC_JS % channel)
            try:
                j = json.loads(raw or "{}")
            except (ValueError, TypeError):
                return {"ok": False, "err": "bad_json"}
            if not j.get("ok"):
                return {"ok": False, "err": j.get("err") or "ipc_error"}
            r = j.get("r") or {}
            if r.get("status") != 200:
                return {"ok": False, "err": "ipc_status_%s" % r.get("status")}
            return {"ok": True, "r": r}

        st = await ipc(_IPC_STATUS)
        if not st.get("ok"):
            return {"ok": False, "err": "ipc_unavailable:%s" % st.get("err")}
        data = (st["r"].get("data") or {})
        day = st["r"].get("beijingDayKey") or data.get("beijing_day_key")
        if data.get("checked_in") is True or data.get("did_checked_in") is True:
            return {"ok": True, "already": True, "via": "ipc",
                    "credits": data.get("credits"),
                    "reward": data.get("extra_credits"),
                    "day": day, "source": "ipc_status"}
        # 未签: 调 claim(幂等), 再查一次状态确认
        cl = await ipc(_IPC_CLAIM)
        if not cl.get("ok"):
            return {"ok": False, "err": "ipc_claim:%s" % cl.get("err")}
        day = cl["r"].get("beijingDayKey") or day
        code = (cl["r"].get("data") or {}).get("code")
        if code not in (0, None):
            return {"ok": False, "err": "ipc_claim_code_%s" % code}
        st2 = await ipc(_IPC_STATUS)
        if st2.get("ok"):
            d2 = st2["r"].get("data") or {}
            day = st2["r"].get("beijingDayKey") or day
            if d2.get("checked_in") is True or d2.get("did_checked_in") is True:
                return {"ok": True, "already": False, "via": "ipc",
                        "credits": d2.get("credits"),
                        "reward": d2.get("extra_credits"),
                        "day": day, "source": "ipc_claim"}
        return {"ok": False, "err": "ipc_claim_unconfirmed"}


async def _checkin_async() -> dict:
    import ctypes
    import websockets
    url = await _page_url()

    async def read_metrics_credits():
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                      "params": {"expression": _CREDITS_JS,
                                                 "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                if m.get("id") == 1:
                    raw = (m.get("result") or {}).get("result", {}).get("value")
                    return json.loads(raw or "{}")

    before = (await read_metrics_credits()).get("credits")

    async with websockets.connect(url, open_timeout=10,
                                  max_size=10 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                  "params": {"expression": _WIN_METRICS_JS,
                                             "returnByValue": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
            if m.get("id") == 1:
                raw = (m.get("result") or {}).get("result", {}).get("value")
                break
    mm = json.loads(raw or "{}")
    if not mm.get("ax"):
        return {"ok": False, "err": "no_avatar"}
    if not before:
        return {"ok": False, "err": "no_credits_readout"}

    hwnd = _find_trae_hwnd()
    if not hwnd:
        return {"ok": False, "err": "no_window"}
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
        time.sleep(1)
    user32.SetForegroundWindow(hwnd)
    time.sleep(1.2)

    # 清场: Esc 关掉残留面板(用量管理/消息中心等, 2026-12-01 跨尺寸实验
    # 教训 —— 面板开着会挡按钮区域并吃掉头像点击焦点)

    async def esc_clear():
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            for mid, t in ((99, "keyDown"), (100, "keyUp")):
                await ws.send(json.dumps(
                    {"id": mid, "method": "Input.dispatchKeyEvent",
                     "params": {"type": t, "key": "Escape", "code": "Escape",
                                "windowsVirtualKeyCode": 27}}))
        await asyncio.sleep(1.2)

    # 整轮重试(2026-12-01 跨尺寸实验: 菜单弹出不稳于面板/焦点干扰,
    # 定位层本身跨尺寸稳定 —— 校准恒定 drift(-17,+3)):
    #   Esc 清场 → 真点头像 → 偏移估位+局部搜索校准 → 命中即点
    apx, apy = _phys_screen(mm, mm["ax"], 20)
    est_x, est_y = _phys_screen(mm, mm["ax"] - 21, 162)
    target = None
    for round_i in range(3):
        if round_i:
            await esc_clear()
        _win_click(apx, apy)
        time.sleep(1.8)
        for _ in range(2):
            target = _locate_button_near(est_x, est_y)
            if target:
                break
            time.sleep(0.8)
        if target:
            break
    if not target:
        user32.SetCursorPos(est_x, est_y - 200)
        time.sleep(0.3)
        return {"ok": False,
                "err": "button_not_located(菜单未弹出或布局漂移超界, 已试3轮)"}
    _win_click(*target)
    time.sleep(3)

    after = (await read_metrics_credits()).get("credits")
    if after is None:
        return {"ok": False, "err": "no_credits_after"}
    if before is not None and after > before:
        return {"ok": True, "already": False, "reward": int(after - before),
                "credits": after}
    # 余额未变: 可能今天已签过(菜单按钮为已签态, 点了无害)
    return {"ok": True, "already": True, "credits": after,
            "note": "credits_unchanged"}


def checkin() -> dict:
    """Trae 每日签到: 原生 IPC 优先(v2.10), 旧版头像菜单点击兜底。返回
    {ok, already, reward, credits, via, day} / {ok:False, err}。"""
    with _trae_lock:
        ensure_trae()
        if not _wait_page_ready():
            return {"ok": False, "err": "trae_page_not_ready(45s)"}
        try:
            r = asyncio.run(_ipc_checkin_async())
        except Exception as exc:
            r = {"ok": False, "err": "ipc_exc:%s" % exc}
        if not r.get("ok"):
            _dbg_trae("ipc checkin unavailable (%s) -> avatar fallback"
                      % str(r.get("err"))[:80])
            try:
                r2 = asyncio.run(_checkin_async())
                if r2.get("ok"):
                    r2["via"] = "avatar_click"
                    r = r2
                else:
                    r["ui_fallback"] = r2
            except Exception as exc2:
                r["ui_fallback"] = {"ok": False, "err": str(exc2)[:120]}
        _dbg_trae("checkin -> %s" % r)
        return r


def visibility() -> dict:
    """运行/CDP/窗口可见性(配置页执行体卡数据源,v2.3)。"""
    import winproc
    exe = "Trae CN.exe"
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
        url = await _page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            async def call(method, params=None):
                await ws.send(json.dumps({"id": 1, "method": method,
                                          "params": params or {}}))
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                    if m.get("id") == 1:
                        res = (m.get("result") or {}).get("result", {})
                        return res.get("value")

            pt = await call("Runtime.evaluate",
                            {"expression": STOP_JS, "returnByValue": True})
            if not pt:
                return False
            p = json.loads(pt)
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
            return True

    try:
        return asyncio.run(_go())
    except Exception:
        return False
