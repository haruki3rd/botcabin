# -*- coding: utf-8 -*-
"""BotCabin 主界面:本地 token 配置页(只监听 127.0.0.1)。

还原自原版方案的第⑥步「把 token 录入本机」:
  浏览器打开 127.0.0.1 本地页,粘贴小智 MCP 接入点整串(或纯 token),
  保存进 config.json 并立即做一次真实连接测试,token 不进聊天、不外传。

用法:
  python scripts/configure_token.py           # 默认 http://127.0.0.1:8877
  python scripts/configure_token.py --port 9000
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_queue  # noqa: E402

ROOT = task_queue.ROOT  # 与队列/配置同源:运行时归拢到固定安装目录
CONFIG_FILE = ROOT / "config.json"
STATUS_FILE = ROOT / "data" / "status.json"

# 控制台仪表盘(2026-11-30): 一页看全 onboard/健康/签到/用例/任务状态
DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<title>BotCabin · 运行状态</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,-apple-system,sans-serif;background:#0a0e17;color:#e2e8f0;padding:20px}
h1{font-size:1.4em;margin-bottom:16px;color:#38bdf8}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-bottom:24px}
.card{background:#141a2a;border:1px solid #1e293b;border-radius:12px;padding:16px}
.card h3{font-size:.9em;color:#94a3b8;margin-bottom:10px;text-transform:uppercase;letter-spacing:.05em}
.ok{color:#34d399}.fail{color:#f87171}.warn{color:#fbbf24}.dim{color:#64748b}
.badge{display:inline-block;padding:2px 8px;border-radius:4px;font-size:.8em;margin:2px}
.btn{display:inline-block;padding:6px 14px;border-radius:6px;border:none;cursor:pointer;font-size:.85em;margin:2px}
.btn-stop{background:#dc2626;color:#fff}.btn-pause{background:#d97706;color:#fff}
.btn-resume{background:#059669;color:#fff}.btn-onboard{background:#0ea5e9;color:#fff}
table{width:100%;border-collapse:collapse;margin-top:8px}
td,th{padding:6px 8px;border-bottom:1px solid #1e293b;font-size:.85em}
#log{font-family:monospace;font-size:.8em;white-space:pre-wrap;color:#94a3b8;margin-top:16px;max-height:200px;overflow-y:auto}
.refresh{color:#38bdf8;cursor:pointer}
</style></head><body>
<h1>🤖 BotCabin · 运行状态</h1>
<div id="content">加载中…</div>
<div id="log"></div>
<script>
const API = '';
async function refresh() {
  const c = document.getElementById('content');
  try {
    const [health, tasks, agents] = await Promise.all([
      fetch(API+'/api/agent_health').then(r=>r.json()),
      fetch(API+'/api/tasks/status', {method:'POST',headers:{'Content-Type':'application/json','X-Requested-With':'xiaozhi-local'},body:'{}'}).then(r=>r.json()),
      fetch(API+'/api/agents-overview').then(r=>r.json())
    ]);
    let html = '';
    // agents
    html += '<div class="card"><h3>执行体</h3><table>';
    for (const a of (agents.agents||[])) {
      html += '<tr><td>'+a.name+'</td><td>'+(a.enabled?'<span class="ok">✓</span>':'<span class="dim">停用</span>')+'</td></tr>';
    }
    html += '</table></div>';
    // tasks
    html += '<div class="card"><h3>最近任务</h3><table>';
    html += '<tr><th>ID</th><th>Agent</th><th>状态</th></tr>';
    const taskList = (tasks.tasks||[]).slice(-15).reverse();
    for (const t of taskList) {
      const cls = t.status==='done'?'ok':t.status==='failed'?'fail':'dim';
      html += '<tr><td>'+t.task_id+'</td><td>'+t.agent+'</td><td class="'+cls+'">'+t.status+'</td></tr>';
    }
    html += '</table></div>';
    // health
    html += '<div class="card"><h3>健康账本</h3>';
    for (const [name, h] of Object.entries(agents.health || {})) {
      const cls = h.ok ? 'ok' : 'fail';
      html += '<div><span class="'+cls+'">'+(h.ok?'✓':'✗')+'</span> '+name;
      if (h.error) html += ' — '+h.error.code;
      html += '</div>';
    }
    html += '</div>';
    c.innerHTML = html;
  } catch(e) { c.innerHTML = '加载失败: '+e; }
}
refresh(); setInterval(refresh, 30000);
</script></body></html>"""

ARCH_SVG = (ROOT / "assets" / "architecture.svg").read_text(encoding="utf-8") if (ROOT / "assets" / "architecture.svg").exists() else "<svg/>"

CALIB_STATE_FILE = ROOT / "data" / "calibration_state.json"


def _confirm_tasks() -> list:
    """待确认任务列表(confirm 状态;供配置页「任务确认」区渲染)。"""
    try:
        data = json.loads((task_queue.DATA_DIR / "inbox.json").read_text(encoding="utf-8"))
        return [{"id": t["id"], "text": (t.get("text") or "")[:120],
                 "source": t.get("source") or "", "ts": t.get("ts")}
                for t in (data.get("tasks") or []) if t.get("status") == "confirm"]
    except Exception:
        return []


def _calib_state() -> dict:
    """校准状态(从未校准={};done/skipped 由前端提交后写)。"""
    if CALIB_STATE_FILE.exists():
        try:
            return json.loads(CALIB_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _resolve_store_checked() -> str | None:
    """商店地址(必须 https 且非内网/环回,防 SSRF);不合规返回 None。"""
    store = _resolve_store()
    if not store:
        return None
    u = urlparse(store)
    if u.scheme != "https" or not u.hostname:
        return None
    if u.hostname in ("localhost", "127.0.0.1", "0.0.0.0") or u.hostname.startswith("192.168.") \
            or u.hostname.startswith("10.") or u.hostname.startswith("172."):
        return None
    return store


def _calib_opener():
    """不走系统代理(宿主代理设置残留会导致商店请求全挂),直连。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _calib_proxy_get(path_qs: str):
    """转发 GET 到商店校准接口(仅 https 公网域名,防 SSRF);失败返回 None(前端静默降级)。"""
    store = _resolve_store_checked()
    if not store:
        return None
    try:
        from netutil import USER_AGENT
        req = urllib.request.Request(f"{store}{path_qs}", headers={"User-Agent": USER_AGENT})
        with _calib_opener().open(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def _calib_proxy_post(path_qs: str, payload: dict):
    store = _resolve_store_checked()
    if not store:
        return None
    try:
        from netutil import USER_AGENT
        req = urllib.request.Request(f"{store}{path_qs}",
                                     data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                                     method="POST")
        with _calib_opener().open(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def normalize_endpoint(raw: str) -> tuple[str | None, str]:
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw:
        return None, "内容为空"
    low = raw.lower()
    if low.startswith(("wss://", "ws://")):
        u = urlparse(raw)
        if not u.netloc:
            return None, "地址不完整"
        return raw, "ok"
    # 2026-12-05: 显式拒绝非 ws/wss 协议 —— 此前 "http://x" 会被当成纯 token
    # 拼成官方接入点, 用户以为填了自定义接入点, 实际连了别处。
    if "://" in raw:
        return None, "只支持 ws:// 或 wss:// 接入点"
    # 纯 token:拼官方接入点
    if " " in raw or len(raw) < 8:
        return None, "token 看起来不对:应为 ws(s):// 开头的整串,或纯 token 字符"
    if any(c in raw for c in "/:#?&"):
        return None, "token 含非法字符;如果是接入点请以 wss:// 或 ws:// 开头"
    return f"wss://api.xiaozhi.me/mcp/?token={raw}", "ok-token"


async def probe(endpoint: str, timeout: float = 12.0) -> tuple[bool, str]:
    """真实握手测试:能连上并完成 initialize 即认为接入点有效。"""
    import websockets

    async def _run() -> tuple[bool, str]:
        async with websockets.connect(endpoint, open_timeout=8, ping_interval=None) as ws:
            await ws.send(json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "botcabin-config", "version": "0.3.0"}},
            }))
            deadline = time.time() + 8
            while time.time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.5, deadline - time.time()))
                except asyncio.TimeoutError:
                    break
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if msg.get("id") == 1:
                    if "error" in msg:
                        return False, f"接入点拒绝了握手:{msg['error'].get('message', msg['error'])}"
                    return True, "握手成功,接入点有效(token 正确)"
            return False, "连上了但云端没有应答 initialize(可能地址不对)"

    try:
        return await asyncio.wait_for(_run(), timeout=timeout)
    except asyncio.TimeoutError:
        return False, "连接超时,请检查网络或地址"
    except Exception as e:
        return False, f"连接失败:{e}"


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BotCabin · 接入点配置</title>
<style>
  :root { --blue:#3370ff; --ink:#1f2329; --sub:#646a73; --bg:#f5f7fa; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { font-family:"Microsoft YaHei","PingFang SC",sans-serif; background:var(--bg); color:var(--ink); }
  .wrap { max-width:980px; margin:0 auto; padding:28px 20px 60px; }
  h1 { font-size:22px; margin-bottom:4px; }
  .desc { color:var(--sub); font-size:13px; margin-bottom:18px; }
  .card { background:#fff; border-radius:12px; padding:22px; box-shadow:0 1px 4px rgba(31,35,41,.08); margin-bottom:18px; }
  .card h2 { font-size:16px; margin-bottom:12px; }
  .arch { width:100%; height:auto; display:block; }
  label { display:block; font-size:13px; color:var(--sub); margin:10px 0 6px; }
  input[type=text] { width:100%; padding:11px 12px; border:1px solid #d0d3d9; border-radius:8px; font-size:14px; }
  input[type=text]:focus { outline:2px solid var(--blue); border-color:transparent; }
  .row { display:flex; gap:10px; align-items:center; margin-top:14px; }
  button { background:var(--blue); color:#fff; border:0; border-radius:8px; padding:11px 26px; font-size:14px; cursor:pointer; }
  button:disabled { opacity:.55; cursor:default; }
  button.ghost { background:#fff; color:var(--blue); border:1px solid var(--blue); }
  #msg { font-size:13px; }
  .ok { color:#0f8a3d; } .bad { color:#d83931; } .wait { color:#b26b00; }
  .steps { font-size:13px; color:var(--sub); line-height:2; }
  .steps b { color:var(--ink); }
  code { background:#f2f3f5; padding:2px 6px; border-radius:4px; font-size:12px; }
  .status-line { font-size:13px; margin-top:8px; color:var(--sub); }
  .dot { display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:6px; }
  .dot.on { background:#0f8a3d; } .dot.off { background:#bbB; }
</style>
</head>
<body>
<div class="wrap">
  <h1>BotCabin · 小智语音接入点配置</h1>
  <div class="desc">token 等同账号钥匙,只保存在本机 config.json,不进任何聊天窗口。</div>

  <div class="card">
    <h2>这套桥是怎么跑的</h2>
    <div class="arch">__ARCH__</div>
  </div>

  <div class="card">
    <h2>⭐ 配对码快速通道(推荐:装完后只填这个)</h2>
    <div class="steps">
      对小智设备说「<b>配对</b>」→ 设备会念一个 6 位配对码(5 分钟内有效)。
      把 6 位数字填到下面点「配对」,系统自动向商店核销并连上你的小智——
      <b>不需要粘贴任何 token</b>。
    </div>
    <label for="pc">6 位配对码</label>
    <input type="text" id="pc" placeholder="如 843210" maxlength="6" inputmode="numeric" autocomplete="off">
    <div class="row">
      <button id="pair">配对并连接</button>
      <span id="pmsg"></span>
    </div>
  </div>

  <div class="card">
    <h2>① 粘贴 MCP 接入点</h2>
    <div class="steps">
      你的小智后台(自建或官方均可)→ 智能体/设备配置 → <b>MCP 接入点</b> → 复制以 <code>wss://</code> 开头的整串粘到下面。<br>
      手头只有纯 token 也可以直接粘,程序会自动拼成官方接入点地址。
    </div>
    <label for="ep">接入点地址(wss://… 或纯 token)</label>
    <input type="text" id="ep" placeholder="wss://api.xiaozhi.me/mcp/?token=…" autocomplete="off">
    <div class="row">
      <button id="save">保存并连接测试</button>
      <button class="ghost" id="refresh">刷新桥接状态</button>
      <span id="msg"></span>
    </div>
    <div class="status-line" id="relay">桥接状态:未加载</div>
  </div>

  <div class="card">
    <h2>② 让 WorkBuddy 干活</h2>
    <div class="steps">
      1. 保持本窗口旁的 <b>relay 常驻守护</b> 在运行(保存成功后它会自动连上小智)。<br>
      2. 语音下达任务:白名单任务当轮执行回话;复杂任务会出现在上方「任务确认」区,
         点「确认执行」后 WorkBuddy 开始处理。<br>
      3. 回到设备旁问:<b>「结果出来了吗」</b>,小智会把 WorkBuddy 的结论朗读出来。
    </div>
  </div>

  <div class="card">
    <h2>③ 商店上报(可选,方案三)</h2>
    <div class="steps">
      填了商店地址和令牌,relay 会每 5 分钟上报一次<b>在线状态与任务计数</b>(不含任何任务文本),
      商店后台就能看到设备在线、成功率,并下发开关;留空则纯本地运行,不上报任何数据。
    </div>
    <label for="ss">商店服务器地址</label>
    <input type="text" id="ss" placeholder="https://商店域名(或 http://127.0.0.1:8899)" autocomplete="off">
    <label for="st">商店令牌</label>
    <input type="text" id="st" placeholder="" autocomplete="off">
  </div>
</div>

<script>
const $ = s => document.querySelector(s);
function postJSON(url, body){
  return fetch(url, { method:'POST', headers:{'Content-Type':'application/json',
                                              'X-Requested-With':'xiaozhi-local'},
                      body: JSON.stringify(body || {}) }).then(r => r.json());
}
function setMsg(t, cls) { const m = $('#msg'); m.textContent = t; m.className = cls || ''; }
async function loadStatus() {
  try {
    const r = await fetch('/api/status'); const j = await r.json();
    if (j.has_config) $('#ep').value = j.endpoint || '';
    if (j.store_server) $('#ss').value = j.store_server;
    if (j.has_store_token) $('#st').placeholder = '已保存(留空保持不变)';
    const d = $('#relay');
    if (j.relay_connected) d.innerHTML = '<span class="dot on"></span>桥接已连接小智云端';
    else if (j.has_config) d.innerHTML = '<span class="dot off"></span>桥接未连接(relay 是否在运行?)';
    else d.innerHTML = '<span class="dot off"></span>尚未保存接入点';
  } catch (e) { $('#relay').textContent = '桥接状态:读取失败'; }
}
$('#save').onclick = async () => {
  const body = { endpoint: $('#ep').value.trim(), store_server: $('#ss').value.trim() };
  const st = $('#st').value.trim();
  if (st) body.store_token = st;   // 留空 = 保持旧令牌
  if (!body.endpoint && !body.store_server && !st) return setMsg('没有要保存的内容', 'bad');
  $('#save').disabled = true; setMsg('正在保存并测试连接…', 'wait');
  try {
    const j = await postJSON('/api/save', body);
    if (j.ok) setMsg('✅ ' + j.message + (j.relay_hint ? ' | ' + j.relay_hint : ''), 'ok');
    else setMsg('❌ ' + j.message, 'bad');
  } catch (e) { setMsg('请求失败:' + e, 'bad'); }
  $('#save').disabled = false;
  loadStatus();
};
$('#refresh').onclick = loadStatus;
$('#pair').onclick = async () => {
  const code = $('#pc').value.trim();
  if (!/^\\d{6}$/.test(code)) return setPmsg('请填 6 位数字配对码(对小智说「配对」可获得)', 'bad');
  $('#pair').disabled = true; setPmsg('正在向商店核销…', 'wait');
  try {
    const j = await postJSON('/api/pair', { code });
    if (j.ok) {
      setPmsg('✅ 配对成功!守护已按隧道模式连接小智,回到设备说话试试。', 'ok');
      loadStatus();
    } else setPmsg('❌ ' + (j.message || '核销失败'), 'bad');
  } catch (e) { setPmsg('请求失败:' + e, 'bad'); }
  $('#pair').disabled = false;
};
function setPmsg(t, cls) { const m = $('#pmsg'); m.textContent = t; m.className = cls || ''; }
loadStatus();
setInterval(loadStatus, 5000);
</script>
</body>
</html>"""


def _resolve_store() -> str:
    """商店地址:config.json 里的 store_server 优先,其次包内 store.url。"""
    if CONFIG_FILE.exists():
        try:
            s = (json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("store_server") or "").strip()
            if s:
                return s.rstrip("/")
        except Exception:
            pass
    f = ROOT / "store.url"
    if f.exists():
        s = f.read_text(encoding="utf-8").strip()
        if s:
            return s.rstrip("/")
    return ""


def _autostart_state() -> dict:
    """当前开机自启状态(HKCU Run 新版两键;旧版键视为已迁移残留)。"""
    out = {"relay": False, "console": False}
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Run")
        with k:
            for name, key in (("botcabin", "relay"),
                              ("botcabin-console", "console"),
                              ("xiaozhi-bridge", "relay"),
                              ("xiaozhi-bridge-console", "console")):
                try:
                    winreg.QueryValueEx(k, name)
                    out[key] = True
                except FileNotFoundError:
                    pass
    except OSError:
        pass
    return out


def _calib_token_safe() -> str:
    """校准鉴权令牌(方案 A):store_token = 配对时按设备签发,天然按设备隔离。
    管理令牌(--admin-token)是运营者密钥,不下发用户配置页。"""
    tok = ""
    if CONFIG_FILE.exists():
        try:
            tok = (json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("store_token") or "").strip()
        except Exception:
            pass
    return tok


def _calib_agent_id() -> str:
    """配对时登记的 agent_id(校准 submit 需要按设备归属)。"""
    aid = ""
    if CONFIG_FILE.exists():
        try:
            aid = (json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("agent_id") or "").strip()
        except Exception:
            pass
    if not aid and CALIB_STATE_FILE.exists():
        try:
            aid = str(_calib_state().get("agent_id") or "").strip()
        except Exception:
            pass
    return aid


def _stop_running_relay() -> int:
    """按命令行特征结束在跑的本桥 relay(设置页改配置后的重启必须先杀旧进程:
    单实例保护会让新实例直接退出,否则旧进程继续跑旧配置)。"""
    killed = 0
    try:
        out_txt = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
             "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*relay.py*' } | "
             "ForEach-Object { \"$($_.ProcessId)\" }"],
            capture_output=True, text=True, timeout=30).stdout or ""
        for line in out_txt.splitlines():
            pid = line.strip()
            if not pid.isdigit():
                continue
            k = subprocess.run(["taskkill", "/F", "/PID", pid],
                               capture_output=True, text=True, timeout=15)
            if k.returncode == 0:
                killed += 1
    except Exception:
        pass
    return killed


def _start_relay() -> None:
    """拉起守护:先结束在跑的旧 relay(其持有单实例锁,不杀则新实例被顶掉、
    继续跑旧配置——设置页"改了没生效"的根因),再起新实例加载最新配置。"""
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else Path(sys.executable)
    relay_py = ROOT / "scripts" / "relay.py"
    if not relay_py.exists():
        return
    killed = _stop_running_relay()
    if killed:
        time.sleep(1.5)  # 等锁释放与隧道断开
    try:
        subprocess.Popen(
            [str(exe), str(relay_py)],
            cwd=str(ROOT),
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
    except Exception:
        pass


# v0.8 仪表盘版页面(体检/待办/图文教程/一键修复);加载失败回退旧页面
try:
    from settings_page import HTML as _DASHBOARD
    PAGE = _DASHBOARD
except Exception:
    pass


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        # 2026-12-05 产品收口: 根路径/旧仪表盘统一跳转到 Vue 控制台,
        # 旧 HTML 页保留在 /legacy 供排障(其 API 仍可用)。
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "/console/#/home")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/dashboard":
            self.send_response(302)
            self.send_header("Location", "/console/#/diag")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/legacy":
            page = PAGE.replace("__ARCH__", ARCH_SVG)
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path == "/legacy/dashboard":
            self._send(200, DASHBOARD_HTML.encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        # ---- M2 控制台 API 补齐(gap audit 2026-12-03) ----
        _m2p = urlparse(self.path).path
        if _m2p in ("/api/sessions", "/api/onboard/report",
                    "/api/plugins", "/api/agent_health", "/api/brand",
                    "/api/install_verify"):
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api as _m2
                if _m2p == "/api/sessions":
                    q = parse_qs(urlparse(self.path).query)
                    lim = int((q.get("limit") or ["50"])[0])
                    self._send(200, _m2.sessions_list(lim).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _m2p == "/api/onboard/report":
                    self._send(200, _m2.onboard_report().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _m2p == "/api/agent_health":
                    # 2026-12-05 补: api.js/旧仪表盘早有调用, 服务端一直无路由
                    self._send(200, _m2.agent_health().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _m2p == "/api/brand":
                    # 品牌单一来源(scripts/brand.py): 控制台标题/侧栏/版本
                    import brand as _brand
                    self._send(200, json.dumps(
                        {"ok": True, **_brand.as_dict()},
                        ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")
                elif _m2p == "/api/install_verify":
                    # 安装自检(设置页按钮): 文件/依赖/自启/服务/扫描/快捷方式
                    self._send(200, _m2.install_verify().encode("utf-8"),
                               "application/json; charset=utf-8")
                else:
                    self._send(200, _m2.plugins_list().encode("utf-8"),
                               "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        # ---- M2 管理台静态托管(console/dist, hash 路由) ----
        if self.path == "/console" or self.path.startswith("/console/"):
            _rel = self.path[len("/console"):].lstrip("/")
            if not _rel:
                _rel = "index.html"
            _base = (Path(__file__).resolve().parent.parent
                     / "console" / "dist").resolve()
            _f = (_base / _rel).resolve()
            if not str(_f).startswith(str(_base)):
                self._send(403, b"forbidden", "text/plain")
                return
            if _f.is_file():
                ct = {"html": "text/html; charset=utf-8",
                      "js": "application/javascript",
                      "css": "text/css",
                      "png": "image/png", "svg": "image/svg+xml",
                      "ico": "image/x-icon", "json": "application/json"}.get(
                    _f.suffix.lstrip("."), "application/octet-stream")
                self._send(200, _f.read_bytes(), ct)
            else:
                # hash 路由: 未知路径回 index.html; 构建产物缺失时给人话
                # 而非抛异常(安装布局曾缺 console/dist → 控制台断链)
                idx = _base / "index.html"
                if idx.is_file():
                    self._send(200, idx.read_bytes(),
                               "text/html; charset=utf-8")
                else:
                    self._send(503, (
                        "控制台构建产物缺失(console/dist): 请重新运行安装, "
                        "或在 console/ 目录执行 npm run build").encode("utf-8"),
                        "text/plain; charset=utf-8")
            return
        # ---- M2 控制台 API(2026-12-01, 实现集中 m2_api.py) ----
        _p = urlparse(self.path).path
        if _p == "/api/usage":
            try:
                # parse_qs 已在模块级导入(第26行); 此处的局部 import 会把
                # parse_qs 变成本函数局部名, 导致同函数内更早的引用炸
                # UnboundLocalError(2026-12-04 agents-scan 实测), 故删。
                q = parse_qs(urlparse(self.path).query)
                days = int((q.get("days") or ["7"])[0])
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.usage_overview(days).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        _p = urlparse(self.path).path
        if _p == "/api/agents-scan":
            # 本机会话扫描(2026-12-04, 机制移植 magpie agent-office):
            # WB/CB/Qoder 本地 jsonl 会话 + Trae/豆包进程状态
            try:
                q = parse_qs(urlparse(self.path).query)
                n = int((q.get("n") or ["12"])[0])
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import agent_sessions
                self._send(200, json.dumps(
                    agent_sessions.scan(per_agent=n),
                    ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/quota-windows":
            # 统一额度窗口(2026-12-04): 直接消费本机 magpie 标准化数据
            # (quotas/credits-daily/plugin-checkin), 字段对齐 magpie schema
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import quota_windows
                q = parse_qs(urlparse(self.path).query)
                if (q.get("usage") or [""])[0] == "1":
                    days = int((q.get("days") or ["7"])[0])
                    body = quota_windows.usage_by_agent(days)
                else:
                    body = quota_windows.quota_windows()
                self._send(200, json.dumps(body, ensure_ascii=False)
                           .encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/agents-overview":
            # C4 操作员视图(2026-12-02): 运行状态+最近任务+健康+签到+模型
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.agent_ops_overview().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p == "/api/tasks":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.tasks_view().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if _p in ("/api/models", "/api/netdiag", "/api/logs/tail",
                  "/api/sessions/export", "/api/sessions"):
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if _p == "/api/models":
                    self._send(200, m2_api.models_overview().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/netdiag":
                    self._send(200, m2_api.netdiag().encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/logs/tail":
                    q = urlparse(self.path).query
                    n = 100
                    for kv in q.split("&"):
                        if kv.startswith("n="):
                            n = int(kv[2:] or 100)
                    self._send(200, m2_api.logs_tail(n).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif _p == "/api/sessions":
                    self._send(200, m2_api.sessions_list(50).encode("utf-8"),
                               "application/json; charset=utf-8")
                else:  # /api/sessions/export
                    csv_text = m2_api.sessions_export()
                    self._send(200, csv_text.encode("utf-8-sig"),
                               "text/csv; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/selfcheck":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import selfcheck
                items = selfcheck.run_checks()
                self._send(200, json.dumps({"items": items,
                                            "summary": selfcheck.summary(items)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        elif self.path in ("/", "/index.html"):
            # 已在上方 302 到 /console; 此分支保留为兜底(不可达)
            self.send_response(302)
            self.send_header("Location", "/console/#/home")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/api/status":
            cfg = {}
            if CONFIG_FILE.exists():
                try:
                    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                except Exception:
                    cfg = {}
            ep = (cfg.get("mcp_endpoint") or "").strip()
            tn = (cfg.get("tunnel_url") or "").strip()
            has_cfg = bool(ep or tn)
            relay = {}
            if STATUS_FILE.exists():
                try:
                    relay = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
                except Exception:
                    relay = {}
            fresh = time.time() - relay.get("updated_ts", 0) < 120
            body = json.dumps({
                "has_config": has_cfg,
                "endpoint": ep or tn,
                "relay_connected": bool(relay.get("connected")) and fresh,
                "store_server": (cfg.get("store_server") or "").strip(),
                "has_store_token": bool((cfg.get("store_token") or "").strip()),
                "device_caps": cfg.get("device_caps") or {},
                "confirm_tasks": _confirm_tasks(),
                # 无设备入口(2026-12-05): 控制台可把 MCP 客户端接入命令直接给用户,
                # 路径由服务端提供(安装目录随机器不同, 不能写死在前端)
                "install_dir": str(Path(__file__).resolve().parent.parent),
                "mcp_server": str(Path(__file__).resolve().parent / "mcp_server.py"),
                # 开机自启真实状态(2026-12-05): 安装器默认已写, 设置页如实显示
                "autostart": _autostart_state(),
            }, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        elif self.path in ("/api/agents", "/api/agents-overview"):
            # 执行体总览:注册信息 + 运行状态(配置页「执行体」卡数据源;
            # /api/agents-overview 为 console 命名别名, 2026-12-02 补——
            # 此前 console/dashboard 调 overview 一直 404)
            try:
                import agent_router
                body = json.dumps(agent_router.agents_overview(),
                                  ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)[:120]},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        elif self.path == "/api/calib/state":
            # 校准状态 + 是否有商店令牌(布尔,不回传令牌原文)
            st = _calib_state()
            st["has_admin_token"] = bool(_calib_token_safe())
            self._send(200, json.dumps(st, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif self.path.startswith("/api/calib/last"):
            qs = parse_qs(urlparse(self.path).query)
            since = (qs.get("since") or ["0"])[0]
            r = _calib_proxy_get(f"/api/calibration/last?token={_calib_token_safe()}&since={since}")
            if r is None:
                self._send(502, json.dumps({"ok": False, "text": ""}).encode("utf-8"),
                           "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def _local_guard_ok(self) -> bool:
        """本机来源守卫:所有写操作(POST)只接受本页自身发出的请求。
        校验两点:Origin 缺失或以 http://127.0.0.1:<port>/http://localhost:<port> 开头;
        自定义头 X-Requested-With = xiaozhi-local(浏览器跨站表单/JS 无法伪造该头)。
        外部网页对本端口的 POST 因此被拒(CSRF 防护);GET 只读端点不受影响。"""
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            ok_origin = origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:")
            if not ok_origin:
                return False
        return (self.headers.get("X-Requested-With") or "") == "xiaozhi-local"

    def do_POST(self) -> None:
        if not self._local_guard_ok():
            self._send(403, json.dumps({"ok": False,
                                        "message": "仅允许本机配置页发起的写操作"}).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        # ---- M2 控制台 API(2026-12-01, 实现集中 m2_api.py) ----
        if self.path == "/api/tasks/status":
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.tasks_status().encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path.startswith("/api/checkin/"):
            # 手动签到入口(magpie 模式: 用户可点, 2026-12-03)
            try:
                name = self.path.rstrip("/").rsplit("/", 1)[-1]
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.checkin_run(name).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/onboard/run":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import onboard
                # v2.11: onboard 只有 run(), 此前调 run_checks() → 必 500
                r = onboard.run(bool(payload.get("full")), verbose=False)
                self._send(200, json.dumps(
                    {"ok": True, "report": r}, ensure_ascii=False).encode("utf-8"),
                    "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/tasks/dispatch":
            # console「新建任务」投递入口(m2_api.dispatch, 走统一闸门)
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.dispatch(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/tasks/control":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                self._send(200, m2_api.tasks_control(payload).encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/follow_up", "/api/tasks/redeliver") \
                or self.path.startswith("/api/agents/") \
                and self.path.rsplit("/", 1)[-1] in ("start", "stop"):
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path == "/api/follow_up":
                    body = m2_api.follow_up(payload)
                elif self.path == "/api/tasks/redeliver":
                    body = m2_api.redeliver(payload)
                else:
                    name = self.path.rstrip("/").rsplit("/", 1)[0] \
                        .rsplit("/", 1)[-1]
                    act = self.path.rsplit("/", 1)[-1]
                    body = (m2_api.agent_start(name) if act == "start"
                            else m2_api.agent_stop(name))
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path in ("/api/plugins/toggle", "/api/plugins/scan",
                         "/api/plugins/import", "/api/plugins/import_batch"):
            # 插件写操作(2026-12-04 补: api.js 早有调用, 服务端漏实现)
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8")) \
                    if length else {}
            except Exception:
                payload = {}
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import m2_api
                if self.path == "/api/plugins/toggle":
                    body = m2_api.plugins_toggle(payload)
                elif self.path == "/api/plugins/scan":
                    body = m2_api.plugins_scan(payload)
                elif self.path == "/api/plugins/import_batch":
                    body = m2_api.plugins_import_batch(payload)
                else:
                    body = m2_api.plugins_import(payload)
                self._send(200, body.encode("utf-8"),
                           "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"ok": False, "message": str(e)},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/tasks/confirm":
            # 任务确认区:用户对「confirm」状态任务做裁决。
            # 确认 → 转 pending 并立即经 agent_router 投递执行(后台线程,不阻塞本响应);
            # 拒绝 → 直接关闭留档。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            tid = str(payload.get("id") or "").strip()
            ok = bool(payload.get("ok"))
            if not tid:
                self._send(400, json.dumps({"ok": False, "message": "缺少任务 id"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import task_queue
            r = task_queue.confirm_task(tid, ok)
            if r.get("ok") and ok:
                task = task_queue.get_task(tid)
                if task and task.get("text"):
                    import threading

                    def _run_task(text=task["text"]):
                        try:
                            import agent_router
                            result = agent_router.deliver(tid, text,
                                                          source="xiaozhi")
                            task_queue.complete_task(tid, result.get("speak", ""))
                        except Exception as e:
                            task_queue.fail_task(tid, f"执行失败:{e}")

                    threading.Thread(target=_run_task, daemon=True).start()
                    r["message"] = "已确认,执行体开始处理,结果请对小智说「结果出来了吗」"
            self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/agents/enabled":
            # 执行体路由开关:enabled=false 时语音复杂任务不再路由给该执行体。
            # 只改路由注册,不管理执行体应用进程的启停。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            name = str(payload.get("name") or payload.get("agent") or "").strip()
            enabled = bool(payload.get("enabled"))
            try:
                import agent_router
                r = agent_router.set_enabled(name, enabled)
            except Exception as e:
                r = {"ok": False, "message": str(e)[:120]}
            self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/repair":
            # 体检分项修复:只做本地文件/配置类;平台项(信任)返回指引
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            item = str(payload.get("item") or "").strip()
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            try:
                import selfcheck
                r = selfcheck.repair(item)
            except Exception as e:
                r = {"ok": False, "detail": f"修复异常:{e}"}
            self._send(200, json.dumps({"ok": bool(r.get("ok")), "detail": r.get("detail", "")},
                                       ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/pair":
            # 配对码快速通道:向商店核销 → 写入隧道配置 → 拉起守护(隧道模式)
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            code = str(payload.get("code") or "").strip()
            if not code.isdigit() or len(code) != 6:
                self._send(200, json.dumps({"ok": False, "message": "配对码应为 6 位数字"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            store = _resolve_store()
            if not store:
                self._send(200, json.dumps(
                    {"ok": False, "message": "找不到商店地址(包内 store.url 缺失)"}).encode("utf-8"),
                    "application/json; charset=utf-8")
                return
            try:
                import netaddr
                from netutil import USER_AGENT
                # 公网双地址回退:主(store.url)3 秒不通/5 秒无响应即切备(<backup-store-host>)
                # 备用核销成功同样有效(同 token/同配对码),流程继续
                _, r = netaddr.post_json_failover(
                    store, "/api/pair/redeem", {"code": code}, user_agent=USER_AGENT)
            except Exception as e:
                self._send(200, json.dumps({"ok": False, "message": f"商店联系不上:{e}"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            if not r.get("ok"):
                msg = r.get("message", "核销被拒")
                if "过期" in msg or "不存在" in msg:
                    msg += " —— 对小智重新说「配对」可获取新码"
                elif "已被使用" in msg:
                    msg += " —— 此码已被占用;若非你本人操作,请检查设备并重新配对"
                self._send(200, json.dumps({"ok": False, "message": msg}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            cfg = {}
            if CONFIG_FILE.exists():
                try:
                    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                except Exception:
                    cfg = {}
            cfg.update({"mode": "tunnel",
                        "tunnel_url": r["bridge_url"],
                        "store_server": store,
                        "store_token": r["token"],
                        "agent_id": r.get("agent_id", ""),
                        "paired_ts": time.time(),
                        "saved_ts": time.time()})
            CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            _start_relay()
            self._send(200, json.dumps({"ok": True, "agent_id": cfg.get("agent_id", ""),
                                        "tunnel": cfg["tunnel_url"]}).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/start":
            # 启动守护:配置页大按钮(用户显式动作)。已配对才有意义;未配对先配对。
            has_cfg = False
            if CONFIG_FILE.exists():
                try:
                    has_cfg = bool((json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                                    .get("tunnel_url") or "").strip())
                except Exception:
                    has_cfg = False
            if not has_cfg:
                self._send(200, json.dumps({"ok": False,
                                            "message": "还没有完成配对:先在上方填配对码,或对设备说「配对」拿码"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            _start_relay()
            time.sleep(3.0)
            self._send(200, json.dumps({"ok": True, "message": "守护已启动,正在连接小智…"}).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path == "/api/autostart":
            # 开机自启开关:用户显式动作。写 HKCU Run 键;关闭则移除。
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                payload = {}
            want = bool(payload.get("enabled"))
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import winreg
            run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
            run_name = "botcabin"
            try:
                if want:
                    # v3(2026-12-05): 控制台/签到必自启; relay 仅当已配对或
                    # 已配接入点才注册 —— 没有语音入口时它无事可做。
                    relay_py = ROOT / "scripts" / "relay.py"
                    console_py = ROOT / "scripts" / "configure_token.py"
                    pyw = Path(sys.executable).with_name("pythonw.exe")
                    exe = pyw if pyw.exists() else Path(sys.executable)
                    has_ep = False
                    try:
                        _cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                        has_ep = bool((_cfg.get("tunnel_url") or "").strip()
                                      or (_cfg.get("mcp_endpoint") or "").strip())
                    except Exception:
                        has_ep = False
                    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run_key,
                                             0, winreg.KEY_SET_VALUE)
                    with key:
                        winreg.SetValueEx(
                            key, "botcabin-console", 0, winreg.REG_SZ,
                            f'"{exe}" "{console_py}" --no-browser --port 8877')
                        if has_ep:
                            winreg.SetValueEx(
                                key, "botcabin", 0, winreg.REG_SZ,
                                f'"{exe}" "{relay_py}"')
                        else:
                            try:
                                winreg.DeleteValue(key, "botcabin")
                            except FileNotFoundError:
                                pass
                        # 旧品牌键清理
                        for legacy in ("xiaozhi-bridge", "xiaozhi-bridge-console"):
                            try:
                                winreg.DeleteValue(key, legacy)
                            except FileNotFoundError:
                                pass
                    msg = ("已设为开机自启(控制台/签到调度"
                           + (" + relay 语音守护" if has_ep else "")
                           + ", 重启后自动运行)")
                else:
                    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0,
                                         winreg.KEY_SET_VALUE)
                    with key:
                        for rn in ("botcabin", "botcabin-console",
                                   "xiaozhi-bridge", "xiaozhi-bridge-console"):
                            try:
                                winreg.DeleteValue(key, rn)
                            except FileNotFoundError:
                                pass
                    msg = "已关闭开机自启(重启后需手动启动守护)"
                self._send(200, json.dumps({"ok": True, "enabled": want, "message": msg},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except FileNotFoundError:
                self._send(200, json.dumps({"ok": True, "enabled": False, "message": "本来就没有自启项"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            except OSError as e:
                self._send(200, json.dumps({"ok": False, "message": f"操作失败:{e}"},
                                           ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/calib/state":
            # 校准状态 + 是否有商店令牌(有=真实链路,无=前端演示模式)
            st = _calib_state()
            st["has_admin_token"] = bool(_calib_token_safe())
            self._send(200, json.dumps(st, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
            return
        if self.path.startswith("/api/calib/last"):
            qs = parse_qs(urlparse(self.path).query)
            since = (qs.get("since") or ["0"])[0]
            tok = _calib_token_safe()
            aid = _calib_agent_id()
            if not tok or not aid:
                self._send(200, json.dumps({"ok": False, "text": "",
                                            "message": "未配对:请先完成设备配对再校准"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            r = _calib_proxy_get(f"/api/calibration/last?token={tok}&agent_id={aid}&since={since}")
            if r is None:
                self._send(502, json.dumps({"ok": False, "text": ""}).encode("utf-8"),
                           "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/calib/submit":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            payload["token"] = _calib_token_safe()
            aid = _calib_agent_id()
            if aid:
                payload["agent_id"] = aid
            r = _calib_proxy_post("/api/calibration/submit", payload)
            if r is None:
                self._send(502, json.dumps({"ok": False, "message": "商店联系不上"}).encode("utf-8"),
                           "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")
            return
        if self.path == "/api/calib/token":
            try:
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            tok = str(payload.get("token") or "").strip()
            if not tok:
                self._send(200, json.dumps({"ok": False, "message": "令牌为空"}).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            cfg = {}
            if CONFIG_FILE.exists():
                try:
                    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                except Exception:
                    cfg = {}
            cfg["store_token"] = tok
            cfg["saved_ts"] = time.time()
            CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            self._send(200, json.dumps({"ok": True}).encode("utf-8"), "application/json; charset=utf-8")
            return
        if self.path != "/api/save":
            self._send(404, b"not found", "text/plain")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send(400, json.dumps({"ok": False, "message": "请求格式错误"}).encode("utf-8"), "application/json; charset=utf-8")
            return
        # 合并式保存:接入点已存过时允许只更新商店字段,反之亦然
        cfg = {}
        if CONFIG_FILE.exists():
            try:
                cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        ep_raw = (payload.get("endpoint") or "").strip()
        if ep_raw:
            ep, why = normalize_endpoint(ep_raw)
            if not ep:
                self._send(200, json.dumps({"ok": False, "message": why}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            cfg["mcp_endpoint"] = ep
        if not (cfg.get("mcp_endpoint") or "").strip():
            self._send(200, json.dumps({"ok": False, "message": "接入点为空:请先粘贴 MCP 接入点(wss://… / ws://IP:端口 / 纯 token)"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            return
        if "store_server" in payload:
            cfg["store_server"] = (payload.get("store_server") or "").strip()
        if "store_token" in payload:
            cfg["store_token"] = (payload.get("store_token") or "").strip()
        cfg["saved_ts"] = time.time()
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        ok, message = asyncio.run(probe(cfg["mcp_endpoint"]))
        if (cfg.get("store_server") or "").strip() and (cfg.get("store_token") or "").strip():
            message += ";商店上报已配置(relay 每 5 分钟心跳一次)"
        elif (cfg.get("store_server") or "").strip():
            message += ";商店令牌为空,暂不上报"
        relay_hint = "" if ok else "接入点已保存;连接测试未通过也会按此地址重试,请确认 relay 在运行。"
        self._send(200, json.dumps({"ok": ok, "message": message, "relay_hint": relay_hint, "endpoint": cfg["mcp_endpoint"]}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def log_message(self, fmt, *args) -> None:  # 静默访问日志
        pass


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8877)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    url = f"http://127.0.0.1:{args.port}"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        # v0.9.27(2026-12-05): 端口被占此前无 try —— pythonw 静默死亡,
        # 小白只看到"无法访问此网站"。不做任何探测请求(避免对动态地址发包),
        # 直接换备用端口启动并如实告知两种可能:
        #   ① 已有本桥实例在跑 → 直接打开原地址即可(不是故障);
        #   ② 被别的程序占用 → 本次已用备用端口。
        alt = args.port + 1
        print(f"[config] 端口 {args.port} 被占用({e}); "
              f"若控制台已在运行请直接打开 {url}/console/ ; "
              f"否则本次改用备用端口 http://127.0.0.1:{alt}/console/")
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", alt), Handler)
            url = f"http://127.0.0.1:{alt}"
        except OSError as e2:
            print(f"[config] 备用端口也不可用: {e2}; "
                  f"请关闭占用 {args.port} 的程序后重试")
            raise SystemExit(2)
    # 控制台自己派发的任务也走跟进队列 —— 此前只有守护(relay)启动
    # FollowUpWorker; 守护没跑时, 控制台下发的 awaiting 任务无人续发。
    # 这里启动(幂等单例), 控制台独立可用(2026-12-04 真实任务验证发现)。
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import agent_router as _ar
        _ar.start_follow_up_worker()
    except Exception as _e:
        print(f"[config] 跟进 worker 启动失败(不影响页面): {_e}")
    # 首次运行发现(2026-12-05): 无缓存/缓存超过 7 天 → 后台扫描本机已安装
    # 的 AI 应用(结果落 data/agent_scan_cache.json, 插件中心/设置页读取)。
    # 目的: 用户第一次打开就知道"这台机器上有哪些 AI 可以接入"。
    try:
        import json as _json
        import threading as _th
        _cache = ROOT / "data" / "agent_scan_cache.json"
        _stale = True
        if _cache.exists():
            try:
                _c = _json.loads(_cache.read_text(encoding="utf-8"))
                _stale = (time.time() - float(_c.get("ts") or 0)) > 7 * 86400
            except Exception:
                _stale = True
        if _stale:
            def _first_scan():
                try:
                    import m2_api as _m2s
                    r = _m2s.discovery_scan(save=True)
                    print("[config] 首次运行扫描: 发现 %s 个可接入应用"
                          % r.get("found", 0), flush=True)
                except Exception:
                    pass
            _th.Thread(target=_first_scan, daemon=True,
                       name="first-run-discovery").start()
    except Exception:
        pass
    # 僵尸任务清理(2026-12-04): 服务重启后执行线程已死, running/dispatching
    # 永远停在那(会话卡"⏱51h26m"即此积压) → 启动时一次清扫 + awaiting 24h 过期
    try:
        import task_state as _ts
        _n1 = _ts.expire_stale_active(hours=12)
        _n2 = _ts.expire_stale_awaiting(hours=24)
        if _n1 or _n2:
            print(f"[config] 过期治理: 僵尸活跃 {_n1} + 超时等待 {_n2} 已关闭")
    except Exception as _e:
        print(f"[config] 过期治理失败(不影响页面): {_e}")
    # 签到自动化(2026-12-05 用户实测发现: 此前只在 relay 里跑, 重启后 relay
    # 没开机自启 → 签到永不执行)。控制台服务同样拉起:
    #   recurring worker(每 30s 检查到期签到预设) + 开机补签首扫(延迟 90s)
    try:
        import recurring as _rc
        _rc.start_worker(interval=30.0)
        print("[config] 签到调度 worker 已启动(每 30s 检查到期预设)")

        def _boot_checkin_catchup():
            import time as _bt
            _bt.sleep(90)
            try:
                sent = _rc.dispatch_due()
                ck = [s for s in sent if "checkin" in s]
                print(f"[config] 开机补签首扫: {len(sent)} 项派发"
                      f"(checkin {len(ck)})")
            except Exception as _be:
                print(f"[config] 开机补签首扫失败(忽略): {_be}")

        threading.Thread(target=_boot_checkin_catchup, daemon=True,
                         name="boot-checkin-catchup").start()
    except Exception as _e:
        print(f"[config] 签到调度启动失败(不影响页面): {_e}")
    print(f"[config] 配置页已就绪:{url}(仅监听本机,Ctrl+C 退出)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[config] 已退出")


if __name__ == "__main__":
    main()
