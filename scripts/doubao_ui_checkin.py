# -*- coding: utf-8 -*-
"""doubao_ui_checkin.py —— 豆包 UI 点击签到兜底通道(2026-12-03 实证)。

头像(124,843 视口) → 菜单「立即签到」→ 点击 → 验证按钮消失/已签到。
点击用 win32 真鼠标(豆包 React 认 isTrusted); 坐标经 phys 换算。
入口: run(chat_url_fn) —— chat_url_fn 由调用方注入(doubao_driver._chat_url)。
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import time
from ctypes import wintypes


def _find_hwnd():
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    u.SetProcessDPIAware()
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    best = [None, 0]

    def cb(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return True
            if "doubao" not in buf.value.lower():
                return True
        finally:
            k.CloseHandle(h)
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best[1]:
            best[0], best[1] = hwnd, area
        return True

    u.EnumWindows(enumproc(cb), 0)
    return best[0]


def _phys(m, vx, vy):
    border = (m["ow"] - m["iw"]) / 2.0
    return (int((m["sx"] + border + vx) * m["dpr"]),
            int((m["sy"] + (m["oh"] - m["ih"] - border) + vy) * m["dpr"]))


def _win_click(px, py):
    u = ctypes.windll.user32
    u.SetCursorPos(int(px), int(py))
    time.sleep(0.35)
    u.mouse_event(2, 0, 0, 0, 0)
    time.sleep(0.1)
    u.mouse_event(4, 0, 0, 0, 0)
    time.sleep(0.3)


_JS_PROFILE = ("JSON.stringify((() => {"
               "const vis = e => {const r = e.getBoundingClientRect();"
               " return r.width > 5 && r.height > 5 && r.y >= 0"
               " && r.y < innerHeight;};"
               "const cands = [...document.querySelectorAll('img')]"
               ".filter(vis).map(img => ({img, r: img.getBoundingClientRect()}))"
               ".filter(o => /rounded-full/.test(String(o.img.className))"
               " && o.r.x < 320 && o.r.y > innerHeight - 240"
               " && o.r.width >= 24)"
               ".sort((a, b) => b.r.y - a.r.y);"
               "if (!cands.length) return {found: false};"
               "const img = cands[0].img;"
               "const btn = img.closest('button') || img;"
               "const r = btn.getBoundingClientRect();"
               "return {found: true, x: r.x + r.width / 2,"
               " y: r.y + r.height / 2};})())")

_JS_BTN = ("JSON.stringify((() => {"
           "const vis = e => {const r = e.getBoundingClientRect();"
           " return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0;};"
           "const area = e => {const r = e.getBoundingClientRect();"
           " return r.width * r.height;};"
           "const b = [...document.querySelectorAll("
           "'button,[role=button],a,div')]"
           ".filter(e => vis(e) && (e.innerText || '').trim() ==="
           "'\\u7acb\\u5373\\u7b7e\\u5230' && area(e) > 20"
           " && area(e) < 60000)"
           ".sort((a, b) => area(a) - area(b))[0];"
           "if (!b) return {found:false};"
           "const r = b.getBoundingClientRect();"
           "return {found:true, x: r.x + r.width/2,"
           "y: r.y + r.height/2};})())")

_JS_STATE = ("JSON.stringify((() => {"
             "const t = document.body.innerText || '';"
             "const vis = e => {const r = e.getBoundingClientRect();"
             " return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0;};"
             "const area = e => {const r = e.getBoundingClientRect();"
             " return r.width * r.height;};"
             "const left = [...document.querySelectorAll("
             "'button,[role=button],a,div')]"
             ".filter(e => vis(e) && (e.innerText || '').trim() ==="
             "'\\u7acb\\u5373\\u7b7e\\u5230' && area(e) > 20"
             " && area(e) < 60000).length;"
             "return {btn_gone: left === 0,"
             "has_already: t.includes('\\u5df2\\u7b7e\\u5230')};})())")


_JS_REACT_CLICK = (
    "(() => {"
    "const vis = e => {const r = e.getBoundingClientRect();"
    " return r.width > 5 && r.height > 5 && r.x >= 0 && r.y >= 0;};"
    "const area = e => {const r = e.getBoundingClientRect();"
    " return r.width * r.height;};"
    "const b = [...document.querySelectorAll('button,[role=button],a,div')]"
    ".filter(e => vis(e) && (e.innerText || '').trim() === '\\u7acb\\u5373\\u7b7e\\u5230'"
    " && area(e) > 20 && area(e) < 60000)"
    ".sort((a, b) => area(a) - area(b))[0];"
    "if (!b) return JSON.stringify({clicked: false, err: 'not_found'});"
    "let node = b;"
    "for (let i = 0; i < 5 && node; i++, node = node.parentElement) {"
    "  const k = Object.keys(node).find(k => k.startsWith('__reactProps'));"
    "  if (k && node[k] && typeof node[k].onClick === 'function') {"
    "    node[k].onClick({preventDefault(){}, stopPropagation(){},"
    "      target: node, currentTarget: node, nativeEvent: new MouseEvent('click')});"
    "    return JSON.stringify({clicked: true, via: 'react-onclick'});"
    "  }"
    "}"
    "return JSON.stringify({clicked: false, err: 'no_react_onclick'});"
    "})()"
)


async def run_async(chat_url: str) -> dict:
    import websockets
    hwnd = _find_hwnd()
    if not hwnd:
        return {"ok": False, "err": "no_window"}
    u = ctypes.windll.user32
    u.SetProcessDPIAware()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)
        time.sleep(1)
    u.SetForegroundWindow(hwnd)
    time.sleep(1.2)

    async with websockets.connect(chat_url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]
        checkin_reqs = []

        async def call_raw(method, params=None):
            eid[0] += 1
            cid = eid[0]
            await ws.send(json.dumps({"id": cid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=45))
                if m.get("method") == "Network.responseReceived":
                    resp = m["params"]["response"]
                    if "landing/checkin" in resp.get("url", ""):
                        checkin_reqs.append((m["params"]["requestId"],
                                             resp.get("status")))
                if m.get("id") == cid:
                    return m.get("result") or {}

        async def call(method, params=None):
            return (await call_raw(method, params)).get("result", {})

        async def ev(js):
            r = await call("Runtime.evaluate",
                           {"expression": js, "returnByValue": True})
            return json.loads(r.get("value") or "{}")

        async def metrics():
            r = await call("Runtime.evaluate",
                           {"expression":
                            "JSON.stringify({sx: window.screenX,"
                            " sy: window.screenY,"
                            " ow: window.outerWidth, oh: window.outerHeight,"
                            " iw: window.innerWidth, ih: window.innerHeight,"
                            " dpr: window.devicePixelRatio})",
                            "returnByValue": True})
            v = r.get("value") if isinstance(r, dict) else r
            return json.loads(v or "{}")

        async def esc_close():
            """菜单卡住时按 Esc 收起, 避免影响后续任务输入。"""
            for typ in ("keyDown", "keyUp"):
                try:
                    await call("Input.dispatchKeyEvent", {
                        "type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27,
                        "nativeVirtualKeyCode": 27})
                except Exception:
                    pass

        await call("Network.enable")

        # 1) 先查页面是否已有「立即签到」按钮; 没有再点头像展开菜单
        btn = await ev(_JS_BTN)
        if not btn.get("found"):
            m = await metrics()
            prof = await ev(_JS_PROFILE)
            if prof.get("found"):
                _win_click(*_phys(m, prof["x"], prof["y"]))
            else:
                _win_click(*_phys(m, 124, 843))
            await asyncio.sleep(2)
            btn = await ev(_JS_BTN)
        if not btn.get("found"):
            chk0 = await ev(_JS_STATE)
            if chk0.get("has_already"):
                await esc_close()
                return {"ok": True, "already": True, "via": "ui_already"}
            await esc_close()
            return {"ok": False, "err": "btn_absent(可能已签)"}

        # 2) 直接调用按钮 React __reactProps.onClick (触发真实 /landing/checkin + 新鲜 a_bogus)
        clk = await ev(_JS_REACT_CLICK)
        if not clk.get("clicked"):
            await esc_close()
            return {"ok": False, "err": clk.get("err", "react_click_failed")}

        await asyncio.sleep(3.5)
        # 收集网络响应
        try:
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.3))
                if m.get("method") == "Network.responseReceived":
                    resp = m["params"]["response"]
                    if "landing/checkin" in resp.get("url", ""):
                        checkin_reqs.append((m["params"]["requestId"],
                                             resp.get("status")))
        except asyncio.TimeoutError:
            pass

        chk = await ev(_JS_STATE)
        # 解析服务端真实响应体, 绝不把 code!=0 (如 710010702 系统错误) 当成成功
        server_code = None
        server_msg = ""
        server_checked = False
        if checkin_reqs:
            rid, _st = checkin_reqs[-1]
            try:
                body_res = await call_raw("Network.getResponseBody", {"requestId": rid})
                raw_body = body_res.get("body") or ""
                j = json.loads(raw_body) if raw_body else {}
                server_code = j.get("code")
                server_msg = str(j.get("msg") or j.get("message") or "")
                server_checked = (server_code == 0)
            except Exception:
                pass

        if server_code is not None and server_code != 0:
            await esc_close()
            return {"ok": False,
                    "err": f"server_code_{server_code}:{server_msg}",
                    "code": server_code,
                    "via": "ui_react_onclick"}
        if server_checked or chk.get("has_already"):
            await esc_close()
            return {"ok": True,
                    "already": bool(chk.get("has_already")),
                    "via": "ui_react_onclick",
                    "code": server_code}
        await esc_close()
        return {"ok": False, "err": "ui_click_no_effect",
                "btn_gone": bool(chk.get("btn_gone")),
                "server_code": server_code}


def run(chat_url: str) -> dict:
    import asyncio
    return asyncio.run(run_async(chat_url))
