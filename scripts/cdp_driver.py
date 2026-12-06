# -*- coding: utf-8 -*-
"""cdp_driver.py —— WorkBuddy 桌面端驱动(v0.9 路由器的第一个执行体)。

原理(已在本机全链验证):
  WB 以 --remote-debugging-port 启动后,本机进程可经 CDP(调试协议)
  完全驱动其界面:定位输入框 → 模拟键盘输入任务 → 点击发送 → 轮询回复。
  对 WB 而言,这些输入与用户本人打字无异——零注入、零数据库写入、零信任依赖。

职责边界:
  - 只投任务文本、只收结果文本;不进入 WB 的存储/配置/自动化体系;
  - WB 生命周期由本驱动管理(未运行则带调试口启动);
  - 单并发:WB 单会话,同一时刻只投一条任务(路由层保证)。

安全边界:
  - CDP HTTP 请求使用固定常量 host/port(127.0.0.1:9222)与白名单路径,
    不存在由外部输入构造的请求目标;
  - 进程操作仅限固定可执行文件名 WorkBuddyAI.exe,参数列表调用。
依赖:websockets(桥既有依赖,零新增);http.client/JSON 标准库。
"""
from __future__ import annotations

import asyncio
import ctypes
import http.client
import json
import re
import time
from pathlib import Path
import threading

CDP_PORT = 9222

import agent_fork  # noqa: E402  (FR-C11 分叉检测/自动应答)

# 分叉等待词(模块级: 忙碌预检豁免/守望者/应答闸共用)
_FORK_WAIT_MARKS = ("等待你的回答", "你希望我怎么处理",
                    "请选择", "等你下一步指令")
CDP_HOST = "127.0.0.1"  # 唯一允许的 CDP 地址(本机回环,常量)
CDP_PATH_VERSION = "/json/version"
CDP_PATH_LIST = "/json/list"
CDP_ALLOWED_PATHS = (CDP_PATH_VERSION, CDP_PATH_LIST)
# WB 可执行名:新版(独立发行)为 WorkBuddy.exe,旧版为 WorkBuddyAI.exe —— 双名兼容
WB_EXE_NAMES = ("WorkBuddy.exe", "WorkBuddyAI.exe")
# 兜底候选:仅在"进程发现"与"注册表发现"都落空时使用(常见默认安装位)
WB_EXE_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/WorkBuddy" / "WorkBuddy.exe",
    Path.home() / "AppData/Local/Programs/WorkBuddyAI" / "WorkBuddyAI.exe",
]
POLL_TIMEOUT = 180  # 单任务回复等待上限(秒)
_cdp_lock = threading.Lock()  # 同一时刻只允许一个 CDP 操作
_MAX_RETRY = 1  # deliver 失败重试次数(WB 偶发未响应)
# WB 界面里的过渡/占位文案(不是任务回复):轮询时跳过,等真实内容
TRANSIENT_MARKS = ("已完成", "准备中", "正在启动", "加载中", "思考中",
                   "请稍候", "正在输入", "运行环境")


def _dbg(msg: str) -> None:
    """CDP 驱动调试日志:追加到 data/bridge.log(与 relay 同文件,失败静默)。"""
    try:
        log = Path(__file__).resolve().parent.parent / "data" / "bridge.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write("[%s] [cdp] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _http_json(path: str, timeout: float = 5.0):
    """CDP HTTP 端点请求:host/port 为常量,path 限白名单,无动态目标。"""
    if path not in CDP_ALLOWED_PATHS:
        raise ValueError("CDP path 不在白名单")
    conn = http.client.HTTPConnection(CDP_HOST, CDP_PORT, timeout=timeout)
    try:
        conn.request("GET", path)
        return json.loads(conn.getresponse().read().decode("utf-8"))
    finally:
        conn.close()


def cdp_alive(timeout: float = 4.0) -> bool:
    """调试端口是否就绪。"""
    try:
        return bool(_http_json(CDP_PATH_VERSION, timeout=timeout))
    except Exception:
        return False


def _proc_image_path(name: str) -> str | None:
    """按进程名取运行中进程的 exe 完整路径(ctypes 纯调用,零外部依赖)。"""
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb)):
        return None
    count = cb.value // ctypes.sizeof(ctypes.c_ulong)
    for i in range(count):
        h = k32.OpenProcess(0x1000, False, arr[i])  # PROCESS_QUERY_LIMITED_INFORMATION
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


def _find_wb_exe() -> Path | None:
    """定位 WB 可执行文件(三层发现,WB 升级换名/换位置都能跟):
    ① 运行中进程的真实路径(最准:装在哪都能拿到) →
    ② 注册表卸载条目(DisplayIcon/InstallLocation,覆盖一切正规安装) →
    ③ 已知路径兜底。"""
    for name in WB_EXE_NAMES:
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
                            if "workbuddy" not in display.lower():
                                continue
                            for vname in ("DisplayIcon", "InstallLocation"):
                                try:
                                    v = winreg.QueryValueEx(sk, vname)[0] or ""
                                except OSError:
                                    continue
                                cand = Path(v.strip('"').split(",")[0])
                                if cand.suffix.lower() == ".exe" and cand.exists():
                                    return cand
                                if cand.is_dir():
                                    for name in WB_EXE_NAMES:
                                        e = cand / name
                                        if e.exists():
                                            return e
                    except OSError:
                        continue
    for c in WB_EXE_CANDIDATES:
        if c.exists():
            return c
    return None


def wb_running() -> bool:
    return any(_proc_image_path(n) for n in WB_EXE_NAMES)


def _kill_wb() -> None:
    """结束全部 WB 进程(新旧 exe 名都覆盖)。"""
    import subprocess
    for name in WB_EXE_NAMES:
        subprocess.run(["taskkill", "/IM", name, "/F"],
                       capture_output=True, text=True, shell=False)


def _find_wb_hwnd() -> int:
    """枚举顶层窗口,按属主进程的 exe 名匹配 WB 主窗口(标题无关)。
    Electron 应用清一色 Chrome_WidgetWin_1 窗口类,标题也随版本改,
    只有"窗口属主进程是谁"是稳定的。返回主窗口句柄(优先有标题的),没有则 0。"""
    import ctypes
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    wanted = {n.lower() for n in WB_EXE_NAMES}
    hits = []  # (hwnd, has_title)

    proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

    def _owner_is_wb(hwnd) -> bool:
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return False
            return buf.value.rsplit("\\", 1)[-1].lower() in wanted
        finally:
            k32.CloseHandle(h)

    def _cb(hwnd, _lparam):
        if _owner_is_wb(hwnd):
            title = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, title, 64)
            hits.append((hwnd, bool(title.value.strip())))
        return 1  # 继续枚举

    user32.EnumWindows(proto(_cb), 0)
    if not hits:
        return 0
    titled = [h for h, t in hits if t]
    return (titled or [h for h, _ in hits])[0]


def _has_wb_window() -> bool:
    """WB 主窗口是否存在(含最小化;托盘真退出则 False)。"""
    return bool(_find_wb_hwnd())


def _wait_page_ready(timeout: float = 20.0) -> None:
    """等 WB 页面渲染完成。

    ensure_wb 重启 WB 后页面有一个加载窗口期:此刻 markdown 容器尚未渲染,
    基线查询会读到空串 → poll 把上一任务的旧回复误判为新回复(基线≠旧文本)。
    故 CDP 就绪后再等 readyState=complete + 渲染沉降,才允许进入投递。"""
    import asyncio

    async def _wait() -> None:
        import websockets
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                url = await _page()
                async with websockets.connect(url, max_size=1024 * 1024) as ws:
                    r = await _cdp_call(ws, 1, "Runtime.evaluate", {
                        "expression": "document.readyState",
                        "returnByValue": True})
                    if (r.get("result") or {}).get("value") == "complete":
                        await asyncio.sleep(2.5)  # 会话内容渲染沉降
                        return
            except Exception:
                pass
            time.sleep(1.5)

    asyncio.run(_wait())


def ensure_wb() -> str:
    """保证 WB 以调试口运行、窗口在前台、页面渲染完成。返回状态说明。"""
    import subprocess
    if cdp_alive():
        if _has_wb_window():
            _bring_to_front()
            _wait_page_ready()
            return "cdp-ready"
        # 有调试口但主窗口不在(托盘退出/被关):渲染进程随即挂起,输入与轮询都不可靠 → 重启
        _kill_wb()
        time.sleep(3)
    exe = _find_wb_exe()
    if not exe:
        raise RuntimeError("未找到 WorkBuddy 可执行文件(请确认已安装 WorkBuddy)")
    if wb_running():
        # 在跑但没开调试口:必须重启才能开通道
        _kill_wb()
        time.sleep(3)
    subprocess.Popen([str(exe), f"--remote-debugging-port={CDP_PORT}"],
                     shell=False)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            _bring_to_front()
            _wait_page_ready()
            return "restarted-with-cdp"
    raise RuntimeError("WorkBuddy 启动后调试端口未就绪(等待超时)")


async def _cdp_call(ws, eid: int, method: str, params: dict | None = None) -> dict:
    payload = json.dumps({"id": eid, "method": method, "params": params or {}})
    await ws.send(payload)
    while True:
        raw = await ws.recv()
        msg = json.loads(raw)
        if msg.get("id") == eid:
            return msg.get("result") or {}


async def _page():
    pages = _http_json(CDP_PATH_LIST)
    page = next((p for p in pages
                 if p.get("type") == "page"
                 and (("WorkBuddy" in (p.get("title") or ""))
                      or "renderer/index.html" in (p.get("url") or ""))), None)
    if not page:
        raise RuntimeError("WorkBuddy 主页面未找到(应用可能未完成启动)")
    return page["webSocketDebuggerUrl"]




def _bring_to_front():
    """把 WB 主窗口带到前台(先还原再前置;最小化窗口直接前置会被系统拒绝)。"""
    hwnd = _find_wb_hwnd()
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.2)
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        time.sleep(0.3)


# 读取最后一条消息文本(deliver 取基线与 poll 读结果共用同一查询)。
# 策略:对每个消息容器(message/turn,嵌套时外层列表也会命中)分别计算正文
# (innerText 逐行剔除发件人名/状态徽章/时间戳/加载占位),取最后一个非空 body。
# 嵌套结构下最后一个非空 body 即最内层的回复正文;叶子块方案在不同 UI 版本下不稳定。
# 回复读齐(deliver 取发送前快照数组,poll 找快照之外的新回复)。
# 快照架构:等值比较单基线太脆——WB 重启竞态/渲染空窗时基线可能为空,旧回复
# 就会被当成新回复。改为:发送前收集全部回复体正文做快照数组;poll 从最新往
# 回找「不在快照里的正文」。占位:__SENT__(任务原文前 24 字,过滤用户气泡行)。
# 聊天主列过滤(v1.1.2):侧栏任务预览卡也用 markdown 类,曾把别的任务的预览
# 文本误当回复(实测:吧唧延迟任务的预览被当成主页任务结论)。以输入框为锚:
# 只认与聊天输入框同列、位于其上方的元素。
_REPLY_BODY_ARRAY_JS = """
    (() => {
      const SENT = __SENT__;
      // 模型芯片噪声(T02 实测): 模型切换后芯片文本("Hy4 flash"/"自动")混进
      // 回复容器,短数字回复被顶掉。按模型名特征整行剔除。
      const MODEL_CHIP_RE = /(deepseek|kimi|glm[-\\s]?\\d|豆包\\s?\\d|doubao|minimax|qwen|hy\\s?\\d|mistral|gemini|claude|gpt[-\\s]?\\d|\\bflash\\b|\\blite\\b)/i;
      const clean = s => (s || '').split('\\n').map(x => x.trim()).filter(x =>
        (x.length > 1 || /^\\d+$/.test(x))   // 单字符纯数字回复("2")要保留(T02 实测教训)
        && x !== '自动'
        && !(SENT && x.includes(SENT))
        && !MODEL_CHIP_RE.test(x)
        && !/^(已完成|准备中|思考中|进行中|正在)/.test(x)
        && !/^(WorkBuddy AI|WorkBuddy|You|用户|助手)$/.test(x)
        && !/^\\d{1,2}:\\d{2}$/.test(x)
        && !/^\\d+(\\.\\d+)?\\s*(s|秒|分|分钟)$/.test(x)).join('\\n');
      const inputEl = [...document.querySelectorAll('div[contenteditable="true"]')]
        .filter(e => e.offsetParent !== null)
        .sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top)[0];
      const ir = inputEl ? inputEl.getBoundingClientRect() : null;
      const inChat = el => {
        if (!ir) return true;
        const r = el.getBoundingClientRect();
        if (r.width < 80 || r.height < 8) return false;
        return r.right > ir.left - 40 && r.bottom <= ir.top + 30;
      };
      const bodies = [];
      const mds = [...document.querySelectorAll('[class*="markdown"]')].filter(inChat);
      for (let i = mds.length - 1; i >= 0; i--) {
        const b = clean(mds[i].innerText);
        if (b) bodies.push(b);
      }
      if (!bodies.length) {
        const turns = [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
          .filter(e => !/self/i.test((e.className || '').toString())).filter(inChat);
        for (const e of turns) {
          const b = clean(e.innerText);
          if (b) bodies.push(b);
        }
      }
      return bodies;
    })()
"""


def _reply_query(marker_json: str = '""', snapshot_json: str = "") -> str:
    """回复查询双形态:
    deliver(不带 snapshot_json)→ 返回全部回复体数组(发送前快照);
    poll(带 marker+snapshot_json)→ 返回首个不在快照里的新回复(字符串)。"""
    inner = _REPLY_BODY_ARRAY_JS.replace("__SENT__", marker_json)
    if not snapshot_json:
        return inner
    return ("((arr) => { const OLD = " + snapshot_json + ";"
            " for (const b of arr) { if (OLD.indexOf(b) === -1) return b; }"
            " return ''; })(" + inner + ")")


async def _select_model_inline(call, ev, name_prefix: str) -> str:
    """在**当前 ws 会话内**选模型(必须在「新建任务」之后、输入文本之前调用——
    新任务会把模型重置回默认档,先切后建等于白切,实测教训 v1.1.2)。

    实现用 JS 直点 DOM(btn.click()/option.click()),不用 CDP 坐标点击——
    实测坐标点击对 WB 的 dropdown 完全无效(attempt did not stick),而 DOM
    click 一次到位。点击后回读 aria-label 硬验证,不验证=不知道真假。"""
    get_cur = """
        (() => {
          const b = [...document.querySelectorAll('button')]
            .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                     || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                     && x.offsetParent !== null);
          if (!b) return null;
          return JSON.stringify({ cur: b.getAttribute('aria-label') });
        })()
    """
    js_click = """
        (async () => {
          const sleep = ms => new Promise(r => setTimeout(r, ms));
          const findBtn = () => [...document.querySelectorAll('button')]
            .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                     || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                     && x.offsetParent !== null);
          const btn = findBtn();
          if (!btn) return JSON.stringify({err: 'no-selector'});
          btn.click();
          await sleep(900);
          const NAME = __NAME__;
          const base = NAME.replace(/free$/i, '');
          // v1.1.3: 当前 WB 版本下拉项 = .cr-model-selector__item(无 role=option);
          // 裸 li 兜底会把会话聊天消息当选项点错(WB 校准任务实测),故精确类优先,
          // 旧结构选择器次之,裸 li 已移除。
          const items = [...document.querySelectorAll(
            '.cr-model-selector__item, [role="option"], [role="menuitem"], [class*="dropdown"] li, [class*="popover"] li')]
            .filter(e => e.offsetParent !== null && (e.textContent || '').trim());
          const hit = items.find(e => e.textContent.trim().startsWith(NAME))
                  || (base !== NAME ? items.find(e => e.textContent.trim().startsWith(base)) : null);
          if (!hit) return JSON.stringify({err: 'no-option', n: items.length});
          const label = hit.textContent.trim().slice(0, 40);
          hit.click();
          // 回读等待:aria-label 更新有延迟,轮询最多 3s(实测 800ms 读到旧值/空)
          for (let i = 0; i < 6; i++) {
            await sleep(500);
            const b2 = findBtn();
            const cur = b2 ? (b2.getAttribute('aria-label') || '') : '';
            if (cur.indexOf(NAME) >= 0 || cur.indexOf(base) >= 0) {
              return JSON.stringify({clicked: label, after: cur});
            }
          }
          const b3 = findBtn();
          return JSON.stringify({clicked: label,
                                 after: b3 ? b3.getAttribute('aria-label') : ''});
        })()
    """.replace("__NAME__", json.dumps(name_prefix))

    # 就绪等待:新建任务刚点完时选择器可能还没渲染(v1.1.2 实测 1 次未找到)
    p = None
    for _ in range(10):
        rect = await ev(get_cur)
        if rect:
            p = json.loads(rect)
            break
        await asyncio.sleep(1)
    if not p:
        raise RuntimeError("未找到模型选择器(新建任务后 10s 内未渲染)")
    current = p.get("cur", "")
    if name_prefix in current:
        _dbg("model already " + current)
        return "already:" + current

    for attempt in (1, 2):
        r = await call("Runtime.evaluate",
                       {"expression": js_click, "returnByValue": True,
                        "awaitPromise": True})
        try:
            d = json.loads(r or "{}")
        except Exception:
            d = {}
        if d.get("err"):
            _dbg("model js-click err(%d): %s" % (attempt, d.get("err")))
            await asyncio.sleep(1.5)
            continue
        after = str(d.get("after") or "")
        if name_prefix in after:
            _dbg("model VERIFIED(in-session): %s" % after)
            return "verified:" + after
        _dbg("model js-click attempt %d did not stick (after=%s)" % (attempt, after[:40]))
        await asyncio.sleep(1.5)
    raise RuntimeError("模型切换未生效(DOM 点击后 aria-label 未变化): " + name_prefix)


# WB 工作中检测:代理还在跑任务时(工具执行/生成中),输入区会出现停止按钮或
# 加载指示;据此区分「中间叙述」与「最终结论」,避免提前截断(v1.1.2 实测教训:
# WB 中途 narrate 停顿 10s 即被误认为结论,真结论 5 分钟后才出)。
_WORKING_JS = """
    (() => {
      const stop = [...document.querySelectorAll('button,[role=button]')].find(e => {
        const s = ((e.getAttribute('aria-label') || '') + ' ' + (e.title || '') + ' '
                   + (e.textContent || '')).trim();
        return /^(停止|stop|中断|终止)$/i.test(s) && e.offsetParent !== null;
      });
      const loading = [...document.querySelectorAll(
        '[class*="loading"],[class*="streaming"],[class*="thinking"],[class*="running"]')]
        .some(e => e.offsetParent !== null);
      return JSON.stringify({ stop: !!stop, loading: loading });
    })()
"""


async def _deliver_async(text: str, model_pref: str | None = None,
                         follow_up: bool = False) -> list:
    """投递任务文本;返回发送前的回复快照数组(poll 据此只认新回复)。

    model_pref 非空时,在「新建任务」之后、输入文本之前,于同一会话内切模型
    (顺序不可颠倒:新建任务会重置模型档位)。
    follow_up=True: 跳过「新建任务」,在**当前会话**续发——Run-to-Done 跟进
    (v1.1.0):不重置上下文,前序产出继续可用。"""
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True})
            if "exceptionDetails" in r:
                raise RuntimeError(r["exceptionDetails"]["exception"]
                                   .get("description", "")[:200])
            return r.get("result", {}).get("value")

        # 0) 唤醒渲染进程:窗口前置(Win32)+ 页面前置(CDP)。后台挂起状态下输入不可靠。
        _bring_to_front()
        try:
            await call("Page.bringToFront")
        except Exception:
            pass
        await asyncio.sleep(0.5)

        # 0.2) 忙碌感知(v3.0, 2026-11-28 三实验修正): WB 是多任务并行+
        # 同会话消息排队模型——运行中投新任务不打断(实验A: 计时继续)、
        # 注入消息被排队吸收回合后执行(实验B: "实验B注入成功"落盘)、
        # 并行新会话发送完全可靠(实验C)。旧版"忙碌等 600s"是过度保守,
        # 曾造成矩阵卡死与假失败。此处只记录,不再等待/拒绝。
        try:
            wj0 = await ev(_WORKING_JS)
            w0 = json.loads(wj0 or "{}")
            if w0.get("stop") or w0.get("loading"):
                _dbg("WB busy (a task is running) — dispatching in parallel "
                     "(WB supports concurrent tasks)")
        except Exception:
            pass

        # 0.4) 每次投递都先「新建任务」——命令进全新会话,不与旧任务上下文串线。
        # follow_up 模式跳过本步(Run-to-Done:同会话续发,上下文延续)。
        # 新会话验证(2026-11-28 实测教训): 点击会**静默失败**(任务发进旧会话,
        # 收集到旧分叉文本,分叉应答误射)。判定: 新会话聊天列 0 个 markdown 容器;
        # 不新则换法重开(JS 点击 → Ctrl+Alt+N → 坐标点击),3 次仍不新则如实报错。
        if follow_up:
            _dbg("follow_up: skip new-task, continue current session")
        else:
            fresh = False
            for try_i in range(3):
                newt = await ev("""
                (() => {
                  const hit = [...document.querySelectorAll('button, a, [role=button], [title], span')]
                    .filter(e => e.offsetParent !== null)
                    .find(e => {
                      const s = ((e.textContent || '') + ' ' + (e.title || '')).trim();
                      return s === '新建任务' || s === '新的任务' || s === '新对话'
                          || s === '新建对话' || s === 'New Task' || s === '新任务';
                    });
                  if (!hit) return 'no-btn';
                  hit.click();
                  return 'clicked';
                })()
            """)
                await asyncio.sleep(1.8)
                if newt != "clicked":
                    # 兜底: 快捷键 Ctrl+Alt+N(WB 侧栏标注的 New Task 快捷键)
                    _dbg("new-task button not found, trying Ctrl+Alt+N")
                for typ in ("keyDown", "keyUp"):
                    await call("Input.dispatchKeyEvent",
                               {"type": typ, "modifiers": 3, "key": "n", "code": "KeyN",
                                "windowsVirtualKeyCode": 78, "nativeVirtualKeyCode": 78})
                await asyncio.sleep(1.8)
                mds_n = await ev("""
                    (() => {
                      const mds = [...document.querySelectorAll('[class*="markdown"]')]
                        .filter(e => e.offsetParent !== null);
                      const eds = [...document.querySelectorAll(
                          'div[contenteditable="true"]')]
                        .filter(e => e.offsetParent !== null);
                      return JSON.stringify({ mds: mds.length, eds: eds.length });
                    })()
                """)
                try:
                    cnt = json.loads(mds_n or "{}")
                except Exception:
                    cnt = {}
                if cnt.get("eds") and not cnt.get("mds"):
                    fresh = True
                    break
                _dbg("new-task attempt %d not fresh (mds=%s eds=%s), retry"
                     % (try_i + 1, cnt.get("mds"), cnt.get("eds")))
            if not fresh:
                raise RuntimeError(
                    "无法进入全新会话(新建任务点击未生效),拒绝投递——防止串进旧会话")

        # 0.42) 新会话就绪等待(v1.1.2):编辑器出现才算就绪(固定 sleep 会撞上
        # 渲染空窗,实测 01:18:52 模型选择器未找到即此因)。
        ready = False
        for _ in range(10):
            rv = await ev("!![...document.querySelectorAll('div[contenteditable=\"true\"]')]"
                          ".filter(e => e.offsetParent !== null).length")
            if rv is True:
                ready = True
                break
            await asyncio.sleep(1)
        if not ready:
            _dbg("new-task editor not ready after 10s (proceeding anyway)")

        # 0.45) 同会话内切模型(必须在新建任务之后:新任务会把模型重置回默认档)。
        if model_pref:
            try:
                await _select_model_inline(call, ev, model_pref)
            except Exception as sel_err:
                _dbg("model select FAILED (keep current): %s" % str(sel_err)[:100])

        # 0.5) 快照:发送前的全部回复体,poll 只认不在快照里的新回复。
        # 首读可能撞上渲染器刚唤醒的空窗(evaluate 返回 None)→ 重试三次。
        # follow_up(v1.1.0):改用**页面尾部文本基线**——WB 对话 UI 会把旧消息
        # 虚拟化(markdown 容器只剩旧回复、新回复不在容器里,实测 fu4),
        # 容器查询不可靠;body.innerText 尾部增量实证可靠(诊断 trace)。
        if follow_up:
            snapshot = None
            for _ in range(4):
                # 聊天列域基线(与 _poll_tail_async 同域,body 基线会混入侧栏预览)
                snapshot = await ev(_CHAT_TAIL_JS)
                if snapshot:
                    break
                await asyncio.sleep(2)
            snapshot = str(snapshot or "")
        else:
            snapshot = None
            for _ in range(4):
                snapshot = await ev(_reply_query())
                if isinstance(snapshot, list) and snapshot:
                    break
                await asyncio.sleep(2)
            if not isinstance(snapshot, list):
                snapshot = []

        # 0.6) 防重复投递:重试路径里消息可能已发过(对话里已有同文本气泡),
        #      此时直接复用,不再输入/点击(否则 WB 会把同一任务执行两遍)。
        marker_json = json.dumps(text.strip()[:24])
        already = await ev("""
            (() => {
              const m = __SENT__;
              return [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
                .some(e => (e.innerText || '').includes(m)) ? 'yes' : 'no';
            })()
        """.replace("__SENT__", marker_json))
        if already == "yes":
            _dbg("dedup: 任务已在对话中,跳过投递")
            return snapshot

        # 1) 聚焦可见编辑器
        pick = await ev("""
            (() => {
              const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
                .filter(e => e.offsetParent !== null);
              eds.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
              window.__xzbTarget = eds[0] || null;
              if (window.__xzbTarget) window.__xzbTarget.focus();
              return window.__xzbTarget ? 'ok' : 'none';
            })()
        """)
        if pick != "ok":
            # 用户可能在逛 WB 的市场/设置等视图:自动点「新建任务」回聊天视图再找一次
            _dbg("editor not found, navigating back via 新建任务")
            nav = await ev("""
                (() => {
                  const hit = [...document.querySelectorAll('button, a, [role=button], [title], span')]
                    .filter(e => e.offsetParent !== null)
                    .find(e => {
                      const s = ((e.textContent || '') + ' ' + (e.title || '')).trim();
                      return s === '新建任务' || s === '新对话' || s === '新建对话';
                    });
                  if (!hit) return 'no-btn';
                  hit.click();
                  return 'clicked';
                })()
            """)
            await asyncio.sleep(1.5)
            if nav != "clicked":
                raise RuntimeError("未找到 WorkBuddy 输入框,且侧栏无「新建任务」入口")
            pick = await ev("""
                (() => {
                  const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
                    .filter(e => e.offsetParent !== null);
                  eds.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
                  window.__xzbTarget = eds[0] || null;
                  if (window.__xzbTarget) window.__xzbTarget.focus();
                  return window.__xzbTarget ? 'ok' : 'none';
                })()
            """)
            if pick != "ok":
                raise RuntimeError("回聊天视图后仍未找到输入框")

        # 2) 键盘管线:Ctrl+A 全选 → 输入覆盖(富文本框架安全路径)
        await call("Input.dispatchKeyEvent",
                   {"type": "keyDown", "modifiers": 2, "key": "a", "code": "KeyA",
                    "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65})
        await call("Input.dispatchKeyEvent",
                   {"type": "keyUp", "modifiers": 2, "key": "a", "code": "KeyA",
                    "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65})
        await call("Input.insertText", {"text": text})
        await asyncio.sleep(0.4)

        # 3) 点「发送」按钮
        pt = await ev("""
            (() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => (x.getAttribute('aria-label') === '发送'
                            || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                           && x.offsetParent !== null);
              if (!b) return null;
              const r = b.getBoundingClientRect();
              return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
            })()
        """)
        if not pt:
            raise RuntimeError("未找到发送按钮")
        p = json.loads(pt)
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})

        # 4) 发送生效自检:1.5 秒后页面上必须出现含任务文本的消息气泡。
        #    (受限账号/按钮禁用/焦点丢失/悬浮提示遮挡时点击无效果,早失败好过让用户干等超时)
        await asyncio.sleep(1.5)
        marker_json = json.dumps(text.strip()[:24])
        sent = await ev("""
            (() => {
              const m = __SENT__;
              const hit = [...document.querySelectorAll('div,span,p')]
                .some(d => d.children.length === 0
                       && d.textContent.includes(m)
                       && d.closest('[class*="message"], [class*="turn"]'));
              return hit ? 'ok' : 'none';
            })()
        """.replace("__SENT__", marker_json))
        if sent != "ok":
            _dbg("send check failed at stage-1, escalating")
            # 4.5) 三级递进重发(前一级自检失败才走下一级,不会重复发送):
            #   ① 回车键(编辑器已聚焦,WB 明示 Enter 发送 —— 人类主路径,无坐标依赖);
            #   ② 重新取按钮坐标再点(界面可能已布局完成,悬浮提示已消失);
            #   ③ 按钮 .click()(确定性最高,覆盖一切坐标被遮挡的场景)。
            #   编辑器文本全程保留,任何一级成功即出现气泡 → 自检过 → 停。
            await call("Input.dispatchKeyEvent",
                       {"type": "keyDown", "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
            await call("Input.dispatchKeyEvent",
                       {"type": "keyUp", "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
            await asyncio.sleep(1.5)
            sent = await ev("""
                (() => {
                  const m = __SENT__;
                  const hit = [...document.querySelectorAll('div,span,p')]
                    .some(d => d.children.length === 0
                           && d.textContent.includes(m)
                           && d.closest('[class*="message"], [class*="turn"]'));
                  return hit ? 'ok' : 'none';
                })()
            """.replace("__SENT__", marker_json))
        if sent != "ok":
            pt2 = await ev("""
                (() => {
                  const b = [...document.querySelectorAll('button')]
                    .find(x => (x.getAttribute('aria-label') === '发送'
                                || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                               && x.offsetParent !== null);
                  if (!b) return null;
                  const r = b.getBoundingClientRect();
                  return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
                })()
            """)
            if pt2:
                p2 = json.loads(pt2)
                await call("Input.dispatchMouseEvent",
                           {"type": "mousePressed", "x": p2["x"], "y": p2["y"],
                            "button": "left", "clickCount": 1})
                await call("Input.dispatchMouseEvent",
                           {"type": "mouseReleased", "x": p2["x"], "y": p2["y"],
                            "button": "left", "clickCount": 1})
            await asyncio.sleep(1.5)
            sent = await ev("""
                (() => {
                  const m = __SENT__;
                  const hit = [...document.querySelectorAll('div,span,p')]
                    .some(d => d.children.length === 0
                           && d.textContent.includes(m)
                           && d.closest('[class*="message"], [class*="turn"]'));
                  return hit ? 'ok' : 'none';
                })()
            """.replace("__SENT__", marker_json))
        if sent != "ok":
            js_click = await ev("""
                (() => {
                  const b = [...document.querySelectorAll('button')]
                    .find(x => (x.getAttribute('aria-label') === '发送'
                                || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                               && x.offsetParent !== null);
                  if (!b) return 'none';
                  b.click();
                  return 'ok';
                })()
            """)
            await asyncio.sleep(1.5)
            sent = await ev("""
                (() => {
                  const m = __SENT__;
                  const hit = [...document.querySelectorAll('div,span,p')]
                    .some(d => d.children.length === 0
                           && d.textContent.includes(m)
                           && d.closest('[class*="message"], [class*="turn"]'));
                  return hit ? 'ok' : 'none';
                })()
            """.replace("__SENT__", marker_json))
        if sent != "ok":
            raise RuntimeError("发送未生效(回车/坐标点击/按钮点击三级均无效,账号受限或界面拦截)")
        return snapshot


async def _poll_reply_async(sent_marker: str, timeout: float,
                            snapshot: list | None = None) -> str:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0
        deadline = time.time() + timeout
        marker_json = json.dumps(sent_marker)
        # 排除:任务原文行(用户气泡)+ 发送前快照内的旧回复
        expr = _reply_query(marker_json, json.dumps(snapshot or []))
        prev = ""   # 上一次候选(稳定性判定:连续两次一致才采纳)
        stable_since = 0.0  # 候选文本连续一致的起点
        wake = 0
        while time.time() < deadline:
            wake += 1
            if wake % 6 == 1:  # 约每 30 秒唤醒一次渲染进程(后台窗口会被冻结)
                try:
                    await _cdp_call(ws, eid, "Page.bringToFront")
                    eid += 1
                except Exception:
                    pass
            eid += 1
            r = await _cdp_call(ws, eid, "Runtime.evaluate", {
                "expression": expr, "returnByValue": True})
            val = (r.get("result") or {}).get("value") or ""

            # 工作中检测(v1.1.2):代理还在跑(停止按钮/加载指示在)时,
            # 即使文本两次一致也只是中途叙述停顿,不算结论 —— 继续等。
            working = False
            eid += 1
            r2 = await _cdp_call(ws, eid, "Runtime.evaluate", {
                "expression": _WORKING_JS, "returnByValue": True})
            try:
                wj = json.loads((r2.get("result") or {}).get("value") or "{}")
                working = bool(wj.get("stop") or wj.get("loading"))
            except Exception:
                working = False

            # 快照外的候选(即本任务新回复):文本需连续稳定(默认 2 次),
            # 且代理不在工作中,才采纳;否则继续等真结论。
            if (val and not any(m in val for m in TRANSIENT_MARKS)):
                if val == prev and not working:
                    return val
                if val == prev:
                    if not stable_since:
                        stable_since = time.time()
                    # 中途叙述已稳定 90s 且仍无结论 → 视为代理挂起,如实返回
                    if time.time() - stable_since > 90:
                        _dbg("poll: stable-but-working >90s, accept interim")
                        return val
                else:
                    stable_since = time.time()
                prev = val
            elif val:
                # 瞬态文案 → 重置候选
                prev = ""
                stable_since = 0.0
            # else: val 为空 = 后台标签被冻结/虚拟化,DOM 瞬时不可读(v1.1.0 实测:
            # 此前把空值当重置,稳定性永远清零,后台窗口的回复永远采不到)
            # → 保持 prev 与 stable计时,等下次唤醒(约 30s 一次 bringToFront)再读。
            await asyncio.sleep(5)
        # 超时兜底:回复区有新鲜内容(≠发送前基线,排除旧回复的陈旧内容)才返回。
        try:
            async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws2:
                r = await _cdp_call(ws2, 1, "Runtime.evaluate", {
                    "expression": expr, "returnByValue": True})
                val = (r.get("result") or {}).get("value") or ""
                if (val and not any(m in val for m in TRANSIENT_MARKS)):
                    return val
        except Exception:
            pass
    return ""



# ---------- v0.9.2:投递可靠性修复 ----------
# 窗口识别按类名枚举(标题 WorkBuddy/WorkBuddy AI 双版本兼容)·
# 挂起唤醒(Page.bringToFront)· 过渡文案过滤 · 基线排除旧回复 ·
# 发送生效自检 · 防重复投递

# ---------- v0.9.1:选择器(双语)与自检 ----------

# 关键控件的 aria-label 支持中英双语(WB 界面语言可切换)
SEL_SEND = '[aria-label="发送"], [aria-label="Send"]'
SEL_MODEL_PREFIX = 'Select model'
SEL_MODEL_PREFIX_ZH = '选择模型'

# 启动自检:五个关键操作点(缺哪个报哪个,不静默失败)
SELF_CHECK_POINTS = {
    "editor": 'div[contenteditable="true"]',
    "send_button": 'button[aria-label="发送"], button[aria-label="Send"]',
    "model_selector": '[aria-label^="Select model"], [aria-label^="选择模型"]',
    "reply_area": '[class*="markdown"], [class*="message"], [class*="turn"]',
    "permission": '[class*="permission"], [aria-label*="允许"]',
}

_CHECK_JS = """
    (() => {
      const out = {};
      for (const [k, sel] of Object.entries(__POINTS__)) {
        out[k] = [...document.querySelectorAll(sel)]
          .some(e => e.offsetParent !== null);
      }
      return out;
    })()
"""


async def _self_check_async(ws) -> dict:
    """五点自检:编辑器/发送/模型选择器/回复区/权限控件,逐点报告在位状态。"""
    eid = 0
    points_json = json.dumps(SELF_CHECK_POINTS)
    eid += 1
    r = await _cdp_call(ws, eid, "Runtime.evaluate", {
        "expression": _CHECK_JS.replace("__POINTS__", points_json),
        "returnByValue": True})
    return (r.get("result") or {}).get("value") or {}


def self_check() -> dict:
    """对外:返回 {"editor": bool, "send_button": bool, ...} 任一 False 即 UI 改版信号。"""
    ensure_wb()

    async def run():
        import websockets
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            return await _self_check_async(ws)
    return asyncio.run(run())


async def _select_model_async(name_prefix: str) -> str:
    """展开模型选择器,匹配免费/低价档选项并点击。返回所选模型名或抛错。

    选项文本随版本变化:旧版 'Hy4Free now0.00x',新版 'Hy4 限时免费 0.00x'。
    匹配顺序:① 全名前缀 → ② 含 0.00x(免费价标识,跨命名稳定) →
    ③ 去掉 Free 后缀的前缀(如 'Hy4')。"""
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True})
            if "exceptionDetails" in r:
                raise RuntimeError(r["exceptionDetails"]["exception"]
                                   .get("description", "")[:200])
            return r.get("result", {}).get("value")

        async def click_at(x, y):
            await call("Input.dispatchMouseEvent",
                       {"type": "mousePressed", "x": x, "y": y,
                        "button": "left", "clickCount": 1})
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseReleased", "x": x, "y": y,
                        "button": "left", "clickCount": 1})

        # 展开选择器
        rect = await ev("""
            (() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                         || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                         && x.offsetParent !== null);
              if (!b) return null;
              const r = b.getBoundingClientRect();
              return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2,
                                      cur: b.getAttribute('aria-label') });
            })()
        """)
        if not rect:
            raise RuntimeError("未找到模型选择器")
        p = json.loads(rect)
        current = p.get("cur", "")
        if name_prefix in current:
            _dbg("model already " + current)
            return "already:" + current
        await click_at(p["x"], p["y"])
        await asyncio.sleep(1.2)

        # 枚举选项:① 全名前缀 → ② 0.00x 免费价 → ③ 去 Free 后缀前缀
        target = await ev("""
            (() => {
              const items = [...document.querySelectorAll(
                '[role="option"], [role="menuitem"], [class*="dropdown"] li, [class*="popover"] li, li')]
                .filter(e => e.offsetParent !== null && (e.textContent || '').trim());
              const NAME = __NAME__;
              const base = NAME.replace(/free$/i, '');
              const txt = e => e.textContent.trim();
              const hit = items.find(e => txt(e).startsWith(NAME))
                      || items.find(e => /0\\.00x/.test(txt(e)))
                      || (base !== NAME ? items.find(e => txt(e).startsWith(base)) : null);
              if (!hit) return null;
              const r = hit.getBoundingClientRect();
              return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2,
                                      label: txt(hit).slice(0, 40) });
            })()
        """.replace("__NAME__", json.dumps(name_prefix)))
        if not target:
            raise RuntimeError(f"模型下拉里没有匹配 {name_prefix} 的选项")
        p2 = json.loads(target)
        await click_at(p2["x"], p2["y"])
        await asyncio.sleep(0.8)
        _dbg("model selected: " + p2["label"])
        return "selected:" + p2["label"]


def select_model(name_prefix: str) -> str:
    """对外:自动选择模型档(如 'Hy4Free'、'Deepseek')。同步入口。"""
    ensure_wb()
    return asyncio.run(_select_model_async(name_prefix))


# ---------- FR-C05 会话柄 + FR-C11 收集域修正 ----------
# 教训(T05 实测 2026-11-28): body.innerText 尾部包含**侧栏会话预览**,跟进轮询
# 收到的是别的会话的分叉文本(184 字符"test_spec.py 不符");且 WB 完成任务后常
# 自动回 HOME,跟进注入落进 HOME 编辑器=新开会话("追加 core-done…"独立会话)。
# 两修: ① 收集/基线/忙碌检查统一用**聊天列尾部**(编辑器+最后 markdown 的公共
# 祖先,天然剔除侧栏); ② follow_up 前按标题定向激活会话+内容验证,失败如实拒发。
_CHAT_TAIL_JS = """
    (() => {
      const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
        .filter(e => e.offsetParent !== null);
      const ed = eds.sort((a, b) =>
        b.getBoundingClientRect().top - a.getBoundingClientRect().top)[0];
      const mds = [...document.querySelectorAll('[class*="markdown"]')]
        .filter(e => e.offsetParent !== null);
      let col = null;
      if (ed && mds.length) {
        let a = ed, guard = 0;
        while (a && guard++ < 30) {
          if (a.contains(mds[mds.length - 1])) break;
          a = a.parentElement;
        }
        col = a || null;
      }
      if (!col) {
        // 分叉视图实测(T18 2026-11-28): WB 分叉卡片把输入编辑器整个换掉
        // (eds=0)——锚点改用聊天滚动容器(overflow auto/scroll 且有溢出)
        if (mds.length) {
          let a = mds[mds.length - 1], guard = 0;
          while (a && guard++ < 25) {
            const cs = getComputedStyle(a);
            if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll')
                && a.scrollHeight > a.clientHeight + 50) { col = a; break; }
            a = a.parentElement;
          }
          col = col || mds[mds.length - 1];
        }
      }
      return ((col && col.innerText) || '').slice(-1500);
    })()
"""

# 活动会话标题: 会话视图取侧栏高亮项;HOME 视图取最新项(列表新→旧)。
# WB 会自动改名会话("创建 core_test.txt 文件并输出内容"),标题只在交付时
# 立即捕获,跟随期用它定向。
_ACTIVE_TITLE_JS = """
    (() => {
      const it = [...document.querySelectorAll('.conversation-item')]
        .filter(e => e.offsetParent !== null);
      if (!it.length) return '';
      const act = it.find(e =>
        /active|selected/i.test((e.className || '').toString()));
      const pick = act || it[0];
      return ((pick.innerText || '').split('\\n')[0] || '').trim();
    })()
"""


# 最后一条(最靠近输入框的)消息的结尾文本——分叉强信号判定用。
# 真分叉: 卡片"等待你的回答/选项"在最后一条消息末尾;
# 任务运行中: 新内容流在后面,旧回合的"等你下一步指令"被顶出末尾。
_LAST_MSG_FORK_JS = """
    (() => {
      const msgs = [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
        .filter(e => e.offsetParent !== null)
        .filter(e => (e.getBoundingClientRect().width || 0) > 80);
      if (!msgs.length) return '';
      const last = msgs[msgs.length - 1];
      return ((last.innerText || '') || '').slice(-300);
    })()
"""

# WB 选择卡浮动层文本(T18 实测: 卡是 questionFloating 浮层,不在聊天
# 滚动容器里——聊天列尾部永远看不到卡,守望者必须单独采集)
_FLOATING_CARD_JS = """
    (() => {
      const c = [...document.querySelectorAll('[class*="questionFloating"]')]
        .filter(e => e.offsetParent !== null)[0];
      if (c) return (c.innerText || '').slice(-600);
      // 兜底: 通用浮层卡(其他执行器形态),含问号或编号选项才认
      const cands = [...document.querySelectorAll('[class*="float"], [class*="popover"], [class*="modal"]')]
        .filter(e => e.offsetParent !== null)
        .filter(e => /追问|选项|请回答|待回答/.test(e.innerText || ''));
      return cands.length ? (cands[0].innerText || '').slice(-600) : '';
    })()
"""


def _session_js_for(title_json: str) -> str:
    """按标题找侧栏会话项,返回其中心坐标(供 CDP 真鼠标点击——JS .click()
    实测无效,T05 定向探针 2026-11-28)。找不到返回 null。"""
    return """
    (() => {
      const T = %s;
      const it = [...document.querySelectorAll('.conversation-item')]
        .filter(e => e.offsetParent !== null)
        .find(e => ((e.innerText || '').split('\\n')[0] || '').trim() === T);
      if (!it) return null;
      const r = it.getBoundingClientRect();
      return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
    })()
    """ % title_json


def last_session_title() -> str:
    return _LAST_ACTIVE_TITLE


_LAST_ACTIVE_TITLE = ""

# v2.6 (2026-12-01): 新建会话能力 —— 任务隔离用。
# 事故防线(用户指正): 新任务/测试不得接在当前活动会话上(可能是用户
# 的会话); 有并行任务时先 new_chat() 开全新会话再投递。
_NEW_CHAT_JS = """
  (() => {
    const btns = [...document.querySelectorAll('button')]
      .filter(b => { const r = b.getBoundingClientRect();
                     return (b.innerText || '').trim().includes('新建任务')
                         && r.x < 400 && r.width > 5 && r.y < 200; })
      .sort((a, b) => a.getBoundingClientRect().width
                    - b.getBoundingClientRect().width);
    // 取最窄的(按钮本身, 非容器)
    const btn = btns[0];
    if (!btn) return JSON.stringify({found: false});
    const r = btn.getBoundingClientRect();
    return JSON.stringify({found: true,
                           x: r.x + r.width / 2, y: r.y + r.height / 2});
  })()
"""


def new_chat() -> bool:
    """点侧栏「新建任务」开全新会话, 并清空本会话柄(后续 capture 重建)。

    用于: ①新任务投递前隔离(不接在用户/其他任务的会话上);
         ②测试任务每条独立会话。返回是否成功点击。
    v2.7: 点击后**验证**活动会话标题确已清空(新会话无标题) —— 点击
    无效(遮挡/焦点丢失)时返回 False, 调用方必须拒投。"""

    async def _go():
        import websockets
        url = await _page()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            eid = 0

            async def call(method, params=None):
                nonlocal eid
                eid += 1
                return await _cdp_call(ws, eid, method, params)

            await call("Page.bringToFront")
            raw = await call("Runtime.evaluate",
                             {"expression": _NEW_CHAT_JS,
                              "returnByValue": True})
            # _cdp_call 返回 {"result": {"type","value"}}(CDP 响应内层)
            raw_v = (raw.get("result") or {}).get("value") \
                if isinstance(raw, dict) else raw
            pt = json.loads(raw_v or "{}")
            if not pt.get("found"):
                return False
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": pt["x"], "y": pt["y"],
                            "button": "left", "clickCount": 1})
            return True

    async def _active_title_now():
        try:
            return await _capture_title_async()
        except Exception:
            return None

    global _LAST_ACTIVE_TITLE
    try:
        ok = bool(asyncio.run(_go()))
        if not ok:
            return False
        time.sleep(1.5)
        # v2.7 验证: 新会话应无标题/标题为空; 仍带标题=切换未生效
        title = asyncio.run(_active_title_now())
        if title:
            # 重试一次
            ok2 = bool(asyncio.run(_go()))
            if not ok2:
                return False
            time.sleep(1.5)
            title2 = asyncio.run(_active_title_now())
            if title2:
                return False
        _LAST_ACTIVE_TITLE = ""   # 新会话无标题, 柄重建由 capture 完成
        return True
    except Exception:
        return False


def activity_state() -> dict:
    """读取 WB 当前活动状态(桥自动感知用户手动活动, v2.8)。

    数据源全部 UI 可读, 无需用户报告:
      - 活动会话标题(桥记录的柄 vs 未知 → 用户手动会话?)
      - 停止按钮是否可见(可见 = 有回合在跑 —— 不管是谁的)
    返回 {title, has_title, stop_visible, is_bridge_session}。
    """
    JS = """
      (() => {
        const stop = [...document.querySelectorAll('button')]
          .find(b => { const r = b.getBoundingClientRect();
                       if (r.width < 5) return false;
                       const a = (b.getAttribute('aria-label') || '');
                       const t = (b.innerText || '').trim();
                       return a === '\\u505c\\u6b62' || a === 'stop'
                           || t === '\\u505c\\u6b62'
                           || (/stop/i.test(a) && a.length < 12); });
        return JSON.stringify({stop_visible: !!stop});
      })()
    """

    async def _go():
        import websockets
        url = await _page()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": JS, "returnByValue": True})
            raw = (r.get("result") or {}).get("result", {}).get("value")
            return json.loads(raw or "{}")

    try:
        st = asyncio.run(_go()) or {}
        # 活动标题复用既有的侧栏活动会话读取(_ACTIVE_TITLE_JS)
        title = str(asyncio.run(_capture_title_async()) or "")
        bridge = bool(title) and title == _LAST_ACTIVE_TITLE
        return {"title": title, "has_title": bool(title),
                "stop_visible": bool(st.get("stop_visible")),
                "is_bridge_session": bridge}
    except Exception as e:
        return {"title": "", "has_title": False, "stop_visible": False,
                "is_bridge_session": False, "error": str(e)[:80]}


def capture_session_title() -> str:
    """读取当前活动会话标题(deliver 成功后由 deliver_and_collect 调用)。"""
    global _LAST_ACTIVE_TITLE
    try:
        t = asyncio.run(_capture_title_async())
        _LAST_ACTIVE_TITLE = t or ""
    except Exception:
        pass
    return _LAST_ACTIVE_TITLE


async def _capture_title_async() -> str:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _ACTIVE_TITLE_JS, "returnByValue": True})
        return str(r.get("result", {}).get("value") or "")


async def _chat_tail_async() -> str:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _CHAT_TAIL_JS, "returnByValue": True})
        return str(r.get("result", {}).get("value") or "")


async def _latest_session_title_async() -> str:
    """读侧栏最新会话卡片的标题(v2.8, 源码指导)。

    WB 投递后新建的任务会话是侧栏最新卡片; 投递可能发生在后台
    (auto-switch 未触发, 用户会话开着) —— 采集若读活动会话尾部,
    会采到用户会话上下文(v2 二次串扰实锤)。此函数给出新任务会话
    的标题, 供 open_session_by_title 定向切换。"""
    JS = """
      (() => {
        const card = document.querySelector('[class*="cb-agent-card"]');
        if (!card) return '';
        const lines = (card.innerText || '').split('\\n').map(s => s.trim())
          .filter(Boolean);
        return lines[0] || '';
      })()
    """
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": JS, "returnByValue": True})
        return str(r.get("result", {}).get("value") or "")


def open_session_by_title(title: str) -> bool:
    """定向激活指定标题的会话(CDP 真鼠标点击侧栏项)。"""
    try:
        return asyncio.run(_open_session_async(title))
    except Exception as e:
        _dbg("open_session_by_title error: %s" % str(e)[:120])
        return False


async def _open_session_async(title: str) -> bool:
    import websockets
    title_json = json.dumps(title)
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _session_js_for(title_json),
                             "returnByValue": True})
        pt = r.get("result", {}).get("value")
        if not pt:
            return False
        p = json.loads(pt)
        await _cdp_call(ws, 2, "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await _cdp_call(ws, 3, "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await asyncio.sleep(1.5)
        r2 = await _cdp_call(ws, 4, "Runtime.evaluate",
                             {"expression": _CHAT_TAIL_JS, "returnByValue": True})
        tail = str(r2.get("result", {}).get("value") or "")
        _dbg("open_session[%s] tail %d chars" % (title[:16], len(tail)))
        return bool(tail)


def _ensure_session(title: str, marker: str) -> None:
    """follow_up 前确保处于目标任务会话;失败抛错(绝不盲发)。

    验证以内容为准(会话列尾部含原任务标记);标题点击只是定向手段。
    """
    tail = asyncio.run(_chat_tail_async())
    if marker and marker in tail:
        _dbg("ensure_session: already in target session (content match)")
        return
    if not title:
        raise RuntimeError("跟进目标会话未记录(标题为空),拒绝盲发")
    if not open_session_by_title(title):
        raise RuntimeError("侧栏未找到会话「%s」,拒绝盲发" % title[:20])
    tail = asyncio.run(_chat_tail_async())
    if marker and marker not in tail:
        raise RuntimeError("会话「%s」已打开但不含原任务内容,拒绝盲发"
                           % title[:20])
    _dbg("ensure_session: switched to session「%s」" % title[:20])


async def _poll_tail_async(baseline: str, timeout: float) -> str:
    """follow_up 回复收集(v1.1.0):聊天列尾部文本增量,不依赖容器 class。

    依据(实测诊断):WB 对话 UI 会虚拟化旧消息——markdown 容器里只剩旧回复,
    新回复不在容器里;聊天列尾部永远包含最新回复(v1.1.4 起改聊天列域,
    剔除侧栏会话预览串扰——body 尾部曾混入别的会话的分叉文本,T05 教训)。
    判定:尾部文本 ≠ 基线 且 连续两轮一致(约 6s)且非瞬态文案 → 采纳。"""
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True})
            if "exceptionDetails" in r:
                raise RuntimeError(r["exceptionDetails"]["exception"]
                                   .get("description", "")[:200])
            return r.get("result", {}).get("value")

        deadline = time.time() + timeout
        prev = ""
        stable_since = 0.0
        wake = 0
        # 完成语义(v1.1.0 实测):WB 完成一回合必说「等你下一步指令」类收尾——
        # 比稳定判定更快更准的 done 信号
        done_marks = ("等你下一步指令", "等你指令", "等待你的下一步")
        while time.time() < deadline:
            wake += 1
            if wake % 6 == 1:  # 约 30s 唤醒一次渲染进程(后台窗口会被冻结)
                try:
                    await call("Page.bringToFront")
                    eid += 1
                except Exception:
                    pass
            await asyncio.sleep(5)
            tail = str(await ev(_CHAT_TAIL_JS) or "")
            if not tail or tail == baseline:
                prev = ""
                stable_since = 0.0
                continue
            if tail == prev:
                if not stable_since:
                    stable_since = time.time()
                if time.time() - stable_since >= 5:
                    return tail
            else:
                prev = tail
                stable_since = time.time()
            if any(m in tail for m in done_marks):
                return tail  # 完成语义命中,立即采纳
        return prev or ""


# ---------- FR-C11: Agent 分叉自动应答 ----------
# WB 执行中会停下来提问(选路径/要确认/要澄清),编排层自动应答,
# 不让任务卡死在等人工。设计文档: docs/FR-C11-AGENT-FORK-DESIGN.md
_MAX_FORK_ROUNDS = 3  # 单次投递内自动应答轮数上限(防循环)

# 完成语防护: 回复里带这些词说明任务已推进/已完成,"请确认"只是礼貌收尾,
# 不能当分叉去注入应答(误注入会打断已完成任务、污染会话)。
_DONE_HINTS = ("已完成", "已经完成", "已创建", "已修改", "已删除", "已写入",
               "已追加", "已保存", "任务完成", "已生成", "已提取", "已更新")


# 分叉 UI 的可点按钮词(确认类分叉)
_CONFIRM_BTN_WORDS = ("确认执行", "确认", "确定", "是", "继续", "同意", "执行",
                      "跳过")

# 分叉 UI 无编辑器时,答案靠点选项——文本改用 CDP 真鼠标点击
_FORK_OPTION_JS = """
    (() => {
      const T = __OPT__;
      const vis = e => e.offsetParent !== null;
      const norm = s => (s || '').replace(/^\\s*[\\d①②③④⑤⑥⑦⑧⑨⑩]+[.、)）)?？?]*\\s*/, '')
        .trim();
      const cands = [...document.querySelectorAll('button, div, span, li, a')]
        .filter(vis)
        .filter(e => e.children.length <= 2);
      // 精确匹配(去序号后全文相等),取最小元素防误中容器
      let best = null, bestLen = 1e9;
      for (const e of cands) {
        const t = norm(e.innerText);
        if (t && t === T && e.innerText.length < bestLen) {
          best = e; bestLen = e.innerText.length;
        }
      }
      if (!best) return null;
      const r = best.getBoundingClientRect();
      return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
    })()
"""


def _click_fork_option(option_text: str) -> bool:
    """在分叉 UI 上点击指定选项(CDP 真鼠标)。找不到返回 False。"""
    try:
        return _run_coro(_click_fork_option_async(option_text))
    except Exception as e:
        _dbg("click_fork_option error: %s" % str(e)[:120])
        return False


async def _click_fork_option_async(option_text: str) -> bool:
    import websockets
    expr = _FORK_OPTION_JS.replace("__OPT__", json.dumps(option_text))
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": expr, "returnByValue": True})
        pt = r.get("result", {}).get("value")
        if not pt:
            return False
        p = json.loads(pt)
        await _cdp_call(ws, 2, "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await _cdp_call(ws, 3, "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await asyncio.sleep(1.2)
        return True


def _pick_click_option(fork: dict, auto: str) -> str | None:
    """为点选分叉挑目标选项。

    优先级: ① auto 里含某选项核心词(策略 0 命中,如"就是 test_spec.py")
            ② auto 带路径 + 意图选项(提供/路径/指定)——点它再补发路径
            ③ auto 说新建 + 新建类选项
    """
    opts = fork.get("options") or []

    def core(o: str) -> str:
        return re.sub(r"^(就是|直接|改为?|用)\s*", "", o).strip()

    for o in opts:
        c = core(o)
        if c and c in (auto or ""):
            return o
    if re.search(r"[A-Za-z]:[\\/]", auto or ""):
        for o in opts:
            if any(k in o for k in ("提供", "路径", "指定")):
                return o
    if any(k in (auto or "") for k in ("新建", "当前工作区", "current")):
        for o in opts:
            if any(k in o for k in ("新建", "创建", "当前工作区", "current")):
                return o
    return None


async def _wb_busy_async() -> bool:
    """快速忙碌探测(供分叉轮发送前自检): stop/loading 可见且非分叉等待态。

    分叉等待态用强信号判定(最后一条消息结尾含等待词/尾部末 250 字),
    防止旧回合的"等你下一步指令"造成假豁免 → 注入停掉运行中的任务。
    """
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _WORKING_JS, "returnByValue": True})
        try:
            w = json.loads(r.get("result", {}).get("value") or "{}")
            busy = bool(w.get("stop") or w.get("loading"))
        except Exception:
            busy = False
        if not busy:
            return False
        r2 = await _cdp_call(ws, 2, "Runtime.evaluate",
                             {"expression": _FLOATING_CARD_JS,
                              "returnByValue": True})
        if str(r2.get("result", {}).get("value") or "").strip():
            return False  # 选择卡浮层存在 = 真分叉等待态,可安全作答
        r3 = await _cdp_call(ws, 3, "Runtime.evaluate",
                             {"expression": _LAST_MSG_FORK_JS,
                              "returnByValue": True})
        last_msg = str(r3.get("result", {}).get("value") or "")
        if last_msg and any(m in last_msg for m in _FORK_WAIT_MARKS):
            return False  # 真分叉等待态,可安全作答
        r4 = await _cdp_call(ws, 4, "Runtime.evaluate",
                             {"expression": _CHAT_TAIL_JS, "returnByValue": True})
        tail = str(r4.get("result", {}).get("value") or "")
        if tail and any(m in tail[-250:] for m in _FORK_WAIT_MARKS):
            return False
        return True


def _run_coro(coro_or_val):
    """自适应协程运行器: 传入协程→同步上下文用 asyncio.run,已在事件循环内
    (守望者协程调用链)丢独立线程跑;传入非协程(同步结果/测试替身)原样返回。"""
    if not asyncio.iscoroutine(coro_or_val):
        return coro_or_val
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_or_val)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, coro_or_val).result()


def _try_send_fork_answer(fork: dict, auto: str) -> bool:
    """把分叉答案送进 WB: 点选项优先(分叉 UI 实测无编辑器),编辑器路径兜底。

    强信号闸(2026-11-28 用户任务被停事故): 非真分叉等待态绝不点击/注入
    ——WB 收到新输入(含选项点击)就会停掉运行中的回合。探测失败也拒发。
    """
    try:
        if _run_coro(_wb_busy_async()):
            _dbg("fork answer blocked: WB turn running (not at a fork)")
            return False
    except Exception:
        _dbg("fork answer gate probe failed; abort to be safe")
        return False
    state = fork.get("state")
    try:
        # 守望者无任务上下文时对选择卡的默认作答: 点 WB 原生「跳过」
        # (WB 自己的"无偏好"控件,让 agent 按默认理解继续——最保守的解卡)
        if (auto or "").strip() == "跳过" and _run_coro(_click_fork_option("跳过")):
            _dbg("fork answered via native skip")
            return True
        if state == "asking_choice":
            opt = _pick_click_option(fork, auto)
            if not opt and fork.get("options"):
                # 策略默认=第一方案;点选路径与之一致(分叉视图无编辑器,
                # 文本式默认应答送不进去,必须落成点击)
                opt = fork["options"][0]
            if opt and _run_coro(_click_fork_option(opt)):
                _dbg("fork answer via option click: %s" % opt[:24])
                # "提供路径"类选项 → WB 接下来等路径文本,编辑器应已恢复
                if any(k in opt for k in ("提供", "路径", "指定")) \
                        and (auto or "").strip():
                    try:
                        with _cdp_lock:
                            ensure_wb()
                            _run_coro(_deliver_async(auto, follow_up=True))
                        _dbg("fork path follow-up text sent")
                    except Exception as e:
                        _dbg("fork path text send failed: %s" % str(e)[:100])
                return True
        if state == "asking_confirmation":
            for w in _CONFIRM_BTN_WORDS:
                if _run_coro(_click_fork_option(w)):
                    _dbg("fork answer via confirm click: %s" % w)
                    return True
        # 澄清类/点选失败 → 编辑器路径(分叉视图无编辑器时如实失败);
        # 忙碌已在顶部强信号闸拦截
        with _cdp_lock:
            ensure_wb()
            _run_coro(_deliver_async(auto, follow_up=True))
        return True
    except Exception as e:
        _dbg("fork answer send failed: %s" % str(e)[:130])
        return False


def _handle_forks(reply: str, task_text: str, timeout: float) -> str:
    """FR-C11: 检测 agent 分叉状态并自动应答,续收直到正常完成/等待指令。

    循环: detect → auto_respond → 点选项或编辑器续发 → 再收集;
    最多 _MAX_FORK_ROUNDS 轮。无法自动应答(操作不在白名单/无答案)
    时如实返回当前回复(任务转人工)。
    """
    for rnd in range(1, _MAX_FORK_ROUNDS + 1):
        fork = agent_fork.detect(reply)
        if fork["state"] in ("normal", "awaiting_input"):
            return reply
        # 完成语防护: 分叉词与完成语共存时以完成语优先(礼貌收尾≠提问)
        if any(h in reply for h in _DONE_HINTS):
            _dbg("fork-like wording but completion hints present, skip auto-respond")
            return reply
        auto = agent_fork.auto_respond(fork, task_text=task_text)
        if not auto:
            _dbg("fork[%s] detected but no auto-answer, needs human" % fork["state"])
            return reply
        _dbg("fork[%s] round %d (reply=%.60r) -> auto: %s"
             % (fork["state"], rnd, reply, auto[:50]))
        if not _try_send_fork_answer(fork, auto):
            agent_fork.record_case(reply, fork.get("state"), auto,
                                   "unhandled", source="dispatch")
            return reply
        try:
            baseline = asyncio.run(_chat_tail_async())
            reply2 = asyncio.run(_poll_tail_async(baseline, timeout))
        except Exception as e:
            _dbg("fork auto-respond poll failed: %s" % str(e)[:120])
            agent_fork.record_case(reply, fork.get("state"), auto,
                                   "answered", source="dispatch")
            return reply
        if not reply2:
            _dbg("fork auto-respond collected nothing new; keep previous reply")
            agent_fork.record_case(reply, fork.get("state"), auto,
                                   "answered", source="dispatch")
            return reply
        # 结果学习(FR-C11-L): 应答后任务推进=resolved;原样再问=re_asked
        outcome = "re_asked" if reply2 == reply else (
            "resolved" if agent_fork.detect(reply2)["state"]
            in ("normal", "awaiting_input") else "answered")
        agent_fork.record_case(reply, fork.get("state"), auto,
                               outcome, source="dispatch")
        # reply2 == reply(WB 原样再问)→ 视为未生效,重试到轮数上限
        reply = reply2
    _dbg("fork rounds exhausted (%d), return last reply" % _MAX_FORK_ROUNDS)
    return reply


# ---------- FR-C11-L 分叉守望者(常驻学习循环,宿主线程定时调用) ----------
# 缺口实证(T18 2026-11-28): 桥只在自家投递的收集瞬间处理分叉;WB 后来才弹
# 的选择卡没人看,任务卡死 1h10m。守望者每轮: 强信号确认分叉等待 → 检测
# (基础+学习模式) → 有任务上下文按策略应答,无上下文点原生「跳过」→ 结果
# 回写案例库;未识别文本落 unhandled 案例供蒸馏。
_watch_last = 0.0


async def _watch_once(task_text: str = "") -> dict:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True})
            return r.get("result", {}).get("value")

        wj = await ev(_WORKING_JS)
        try:
            w = json.loads(wj or "{}")
            stop_visible = bool(w.get("stop") or w.get("loading"))
        except Exception:
            stop_visible = False
        last = str(await ev(_LAST_MSG_FORK_JS) or "")
        tail = str(await ev(_CHAT_TAIL_JS) or "")
        card = str(await ev(_FLOATING_CARD_JS) or "")
        card_wait = (card.strip() != "") \
            or (last and any(m in last for m in _FORK_WAIT_MARKS)) \
            or (tail and any(m in tail[-250:] for m in _FORK_WAIT_MARKS))
        if not card_wait:
            return {"action": "none", "reason": "not_at_fork"}

        # detect 输入合并三源: 最后一条消息 + 聊天列尾 + 选择卡浮层
        # (卡是浮层,不在聊天容器里;卡文本才带"1/2"卡头与选项)
        fork_text = (last or "") + "\n" + (tail or "") + "\n" + (card or "")

        fork = agent_fork.detect(fork_text)
        if fork["state"] in ("normal", "awaiting_input"):
            return {"action": "none", "reason": "state=%s" % fork["state"]}

        # 应答策略: 有任务上下文走策略;无上下文 → 选择卡点原生「跳过」
        auto = agent_fork.auto_respond(fork, task_text=task_text)
        if not auto:
            if fork["state"] == "asking_choice":
                auto = "跳过"
            else:
                agent_fork.record_case(fork_text, fork["state"], None,
                                       "unhandled", source="watch")
                return {"action": "none", "reason": "no_auto_answer"}

        # 复用点选/编辑器发送(顶部强信号闸保证只在真分叉等待态动手)
        if not _try_send_fork_answer(fork, auto):
            agent_fork.record_case(fork_text, fork["state"], auto,
                                   "unhandled", source="watch")
            return {"action": "blocked", "state": fork["state"]}

        baseline = str(await ev(_CHAT_TAIL_JS) or "")
        reply2 = await _poll_tail_async(baseline, 90.0)
        outcome = "resolved" if (reply2 and agent_fork.detect(reply2)["state"]
                                 in ("normal", "awaiting_input")) else "answered"
        agent_fork.record_case(fork_text, fork.get("state"), auto,
                               outcome, source="watch")
        return {"action": "answered", "state": fork["state"], "answer": auto[:50],
                "outcome": outcome}


def fork_watch_cycle(task_text: str = "", min_interval: float = 45.0) -> dict:
    """守望一轮;宿主(relay/config 页)线程定时调用。连续调用有间隔保护。"""
    global _watch_last
    if time.time() - _watch_last < min_interval:
        return {"action": "skip", "reason": "interval"}
    _watch_last = time.time()
    try:
        out = asyncio.run(_watch_once(task_text))
        _dbg("fork_watch: %s" % json.dumps(out, ensure_ascii=False)[:160])
        return out
    except Exception as e:
        _dbg("fork_watch error: %s" % str(e)[:120])
        return {"action": "error", "reason": str(e)[:100]}


def deliver_and_collect(text: str, timeout: float = POLL_TIMEOUT,
                        model_pref: str | None = None,
                        follow_up: bool = False,
                        task_text: str = "",
                        resume_title: str = "",
                        resume_marker: str = "") -> str:
    """投递任务并等待 WB 完成,返回最后一条回复文本。

    同步入口(agent_router 调用);内部走 asyncio + websockets。
    带重试(最多 _MAX_RETRY 次):WB 窗口未就绪/按钮未响应时自动重拉。
    sent_marker 取任务文本前 24 字符,用于在回复区过滤掉用户消息本身。
    model_pref 非空时在同一新会话内切模型(在新建任务之后执行)。
    follow_up=True: Run-to-Done 跟进——不新建任务,在当前会话续发(v1.1.0)。
    task_text: 原始任务文本(FR-C11 分叉自动应答用它提取路径答案;空则用 text)。
    resume_title/resume_marker: FR-C05 会话柄——跟进前按标题定向激活会话,
      并验证聊天列含原任务内容;失败抛错拒绝盲发(实测:盲发会落进 HOME
      编辑器开新会话,或落进遗留分叉会话,T05 两次教训)。
    """
    marker = text.strip()[:24]
    last_err = None
    max_retry = 0 if follow_up else _MAX_RETRY  # follow_up 禁重试:重发会造成重复跟进
    for attempt in range(1 + max_retry):
        try:
            with _cdp_lock:
                ensure_wb()
                if follow_up:
                    _ensure_session(resume_title, resume_marker)
                snapshot = asyncio.run(_deliver_async(text, model_pref=model_pref,
                                                      follow_up=follow_up))
            _dbg("snapshot size=%d" % len(snapshot))
            if not follow_up:
                # v2.8 会话定向采集(源码指导, 2026-12-01 二次串扰修复):
                # WB 投递后在后台创建新任务会话(auto-switch 条件不满足时
                # 视图留在用户会话); 采集若读活动会话尾部, 会采到用户
                # 会话上下文(v2 实锤 3 轮)。投递后读侧栏最新卡片标题
                # (=新任务会话), open_session_by_title 定向切换, 与
                # 用户会话完全隔离。
                latest = asyncio.run(_latest_session_title_async())
                if latest:
                    _dbg("latest session card: %s" % latest[:24])
                    if open_session_by_title(latest):
                        _dbg("switched to task session for collection")
            if follow_up:
                # Run-to-Done(v1.1.0):聊天列文本增量收集(虚拟化免疫+侧栏隔离)
                reply = asyncio.run(_poll_tail_async(snapshot, timeout))
                if reply:
                    _dbg("reply(tail) (%d chars)" % len(reply))
                    return _handle_forks(reply, task_text or text, timeout)
                last_err = "WB 未在时限内返回结果(跟进)"
            else:
                reply = asyncio.run(_poll_reply_async(marker, timeout, snapshot))
                if reply:
                    _dbg("reply (%d chars)" % len(reply))
                    try:
                        capture_session_title()  # FR-C05: 记会话柄,供跟进定向
                    except Exception:
                        pass
                    return _handle_forks(reply, task_text or text, timeout)
                last_err = "WB 未在时限内返回结果"
        except Exception as e:
            last_err = str(e)
            _dbg("attempt %d error: %s" % (attempt + 1, last_err[:120]))
        if attempt < _MAX_RETRY:
            time.sleep(3)
    raise RuntimeError(f"CDP 投递失败(含重试): {last_err}")


# ---------- v1.1.3 VM å…¼å®¹å— ----------
# VM ç‰ˆ cdp_driver ç‹¬æœ‰ã€è€Œ VM çš„ codebuddy_driver/trae_driver/agent_router ä¼š
# import çš„ç¬¦å·;å®¿ä¸»ç‰ˆç¼ºå¤±ä¼šå¯¼è‡´æŽ¨é€åŽ VM ç«¯ ImportErrorã€‚è‡ªåŒ…å«å®žçŽ°å¦‚ä¸‹ã€‚

def _own_session_id() -> int:
    import ctypes
    sid = ctypes.c_ulong()
    try:
        ctypes.windll.kernel32.ProcessIdToSessionId(
            ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(sid))
        return int(sid.value)
    except Exception:
        return 0


def _enum_session_pids(image_names):
    """æžšä¸¾å±žäºŽæŒ‡å®šæ˜ åƒåçš„è¿›ç¨‹,è¿"å›ž [(pid, session_id)]ã€‚"""
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb)):
        return []
    out = []
    names = tuple(n.lower() for n in image_names)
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
                img = buf.value.rsplit(chr(92), 1)[-1].lower()
                if img in names:
                    s = ctypes.c_ulong()
                    k32.ProcessIdToSessionId(pid, ctypes.byref(s))
                    out.append((pid, int(s.value)))
        finally:
            k32.CloseHandle(h)
    return out


_WB_IMAGE_NAMES = ("workbuddy.exe", "workbuddy ai.exe")


def _wb_sessions() -> set:
    return {s for _, s in _enum_session_pids(_WB_IMAGE_NAMES)}


def _user_session_pid():
    """æ‰¾äº¤äº'ä¼šè¯(explorer.exe)çš„ pid;æ²¡æœ‰è¿"å›ž Noneã€‚"""
    for pid, s in _enum_session_pids(("explorer.exe",)):
        if s != 0:
            return pid
    return None


def _spawn_detached(argv: list) -> None:
    """åˆ†ç¦»å¯åŠ¨(å‚æ•°åˆ—è¡¨,ä¸ç» shell)ã€‚"""
    import subprocess
    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(argv, shell=False, creationflags=flags, close_fds=True)


def _launch_in_user_session(exe, args: list) -> bool:
    """session 0 å®ˆæŠ¤é‡ŒæŠŠ GUI åº"ç"¨å¯åŠ¨åˆ°ç"¨æˆ·äº¤äº'ä¼šè¯(schtasks XML /IT)ã€‚"""
    import subprocess
    import tempfile
    import uuid

    if _own_session_id() != 0:
        return False
    if not _user_session_pid():
        return False
    task = "XzbWbLaunch_" + uuid.uuid4().hex[:8]
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <Principals><Principal id="Author">'
        '<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>'
        '</Principal></Principals>\n'
        '  <Actions Context="Author"><Exec>'
        '<Command>' + str(exe) + '</Command>'
        '<Arguments>' + " ".join(args) + '</Arguments>'
        '</Exec></Actions>\n'
        '</Task>'
    )
    tmp = Path(tempfile.gettempdir()) / (task + ".xml")
    tmp.write_text(xml, encoding="utf-16")
    try:
        r = subprocess.run(["schtasks", "/Create", "/TN", task, "/XML", str(tmp), "/F"],
                           capture_output=True, text=True, timeout=30, shell=False)
        if r.returncode != 0:
            _dbg("schtasks create failed: " + (r.stderr or r.stdout or "")[:120])
            return False
        r2 = subprocess.run(["schtasks", "/Run", "/TN", task],
                            capture_output=True, text=True, timeout=30, shell=False)
        ok = r2.returncode == 0
        time.sleep(4)
        try:
            subprocess.run(["schtasks", "/Delete", "/TN", task, "/F"],
                           capture_output=True, text=True, timeout=20, shell=False)
        except Exception:
            pass
        return ok
    except Exception as e:
        _dbg("user-session launch exception: " + str(e)[:120])
        return False
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass


def wb_visibility() -> dict:
    """WB 可见性(运行中/在哪些会话)。visible=True 表示有窗口在交互会话。"""
    sess = _wb_sessions()
    return {
        "running": bool(sess),
        "sessions": sorted(sess),
        "visible": any(s != 0 for s in sess),
        "cdp": cdp_alive(timeout=0.8),
        "bridge_session": _own_session_id(),
    }


def stop_wb() -> bool:
    """点 WB 的「停止」按钮终止当前回合(控制面 stop 的驱动半边)。

    返回 True=找到了停止按钮并点击;False=当前没有运行中的回合。
    """
    STOP_JS = """
        (() => {
          const b = [...document.querySelectorAll('button')]
            .filter(e => e.offsetParent !== null)
            .find(x => {
              const a = (x.getAttribute('aria-label') || '').toLowerCase();
              const t = (x.innerText || '').trim();
              return a === '停止' || a === 'stop' || t === '停止'
                  || /stop/i.test(a) && a.length < 12;
            });
          if (!b) return null;
          const r = b.getBoundingClientRect();
          return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
        })()
    """

    async def _go():
        import websockets
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": STOP_JS, "returnByValue": True})
            pt = r.get("result", {}).get("value")
            if not pt:
                return False
            p = json.loads(pt)
            await _cdp_call(ws, 2, "Input.dispatchMouseEvent",
                            {"type": "mousePressed", "x": p["x"], "y": p["y"],
                             "button": "left", "clickCount": 1})
            await _cdp_call(ws, 3, "Input.dispatchMouseEvent",
                            {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                             "button": "left", "clickCount": 1})
            return True

    try:
        ensure_wb()
        return _run_coro(_go())
    except Exception as e:
        _dbg("stop_wb error: %s" % str(e)[:120])
        return False
