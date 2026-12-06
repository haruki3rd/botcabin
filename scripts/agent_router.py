# -*- coding: utf-8 -*-
"""agent_router.py —— 任务路由器(v0.9)。

职责:把过闸(gate_task)后的任务按 agent_registry.json 分发给对应执行体,
并回收结果。当前注册:workbuddy(CDP 驱动);CLI 执行体(opencode 等)v1.0 接入。

设计原则(multi-agent-lean-architecture.md):
  - 差异=数据:新执行体只需在 registry 加一个条目;
  - 桥=投递+回传:不做任务拆分/编排;
  - 单并发:每个执行体同一时刻一条任务(WB 单会话限制)。
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_FILE = Path(__file__).resolve().parent / "agent_registry.json"
try:
    from cdp_driver import _dbg  # 调试日志:追加 data/bridge.log
except Exception:
    def _dbg(msg):
        pass
try:
    import task_state  # 任务状态机(权威状态源,v1.1.0)
except Exception:
    task_state = None

_lock = threading.Lock()
_busy: dict[str, bool] = {}
_TASK_META: dict[str, dict] = {}  # task_id -> {agent, complexity, model}(观测记录用)
_fu_worker = None  # FollowUpWorker 单例(FR-C03)

# 执行体状态探测会逐个连本机 CDP 端口；应用未开时每次 connect 可能要等满
# 超时。串行探测 6~8 个执行体会把「执行体」页拖到 10s+。
# 这里并行探测 + 10s 缓存：首次最慢约等于单个 driver 的超时，之后秒开。
_OVERVIEW_TTL = 10.0
_overview_cache: dict = {"ts": 0.0, "payload": None}
_overview_lock = threading.Lock()
_DRIVER_MODS = {"cdp": "cdp_driver", "cb": "codebuddy_driver",
                "trae": "trae_driver", "qoder": "qoder_driver",
                "doubao": "doubao_driver",
                "cli": "cli_driver", "cli_doubao": "cli_driver",
                "douyin_cli": "douyin_cli",
                "openai_compat": "openai_compat_driver",
                "opencode": "opencode_driver"}


def invalidate_overview_cache() -> None:
    with _overview_lock:
        _overview_cache["ts"] = 0.0
        _overview_cache["payload"] = None


def _registry() -> dict:
    """内置 agent_registry.json + plugins/*.plugin.json 合并(内置同名优先)。

    插排机制(v2,2026-11-26):新执行体丢一个 manifest 进 plugins/ 即注册,
    带缓存自动重载,免重启守护。
    """
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        builtin = data if isinstance(data, dict) else {}
    except Exception:
        builtin = {}
    try:
        import agent_plugin
        return agent_plugin.merged_registry(builtin)
    except Exception:
        return builtin


def registered_agents() -> list[str]:
    return [k for k, v in _registry().items() if v.get("enabled")]


def default_agent() -> str:
    reg = _registry()
    for k, v in reg.items():
        if v.get("enabled") and v.get("default"):
            return k
    enabled = registered_agents()
    return enabled[0] if enabled else "workbuddy"


def set_enabled(agent: str, enabled: bool) -> dict:
    """启用/禁用执行体的路由开关(写 registry;不做进程启停管理)。

    保护:不允许禁用最后一个启用的执行体(否则语音任务无去处)。
    修正(2026-12-05): 此前把**合并后的全量 registry**(含插件追加项)整体
    回写进内置文件 —— 插件条目被固化进内置表并反过来遮蔽插件 manifest,
    导致插件中心的开关成了假开关(doubaox 实锤)。现改为:
      插件执行体 → 写 manifest 开关(agent_plugin.set_plugin_enabled);
      内置执行体 → 只写内置条目(剔除 plugin 标记项), 不再污染。
    """
    reg = _registry()
    if agent not in reg:
        return {"ok": False, "message": f"执行体 {agent} 未注册"}
    if not enabled:
        others = [k for k, v in reg.items() if k != agent and v.get("enabled")]
        if not others:
            return {"ok": False, "message": "至少保留一个启用的执行体"}
    try:
        import agent_plugin as _ap
        if agent in _ap.load_plugins():
            res = _ap.set_plugin_enabled(agent, enabled)
            if res.get("ok"):
                invalidate_overview_cache()
            return res
    except Exception:
        pass
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    builtin = {k: v for k, v in data.items()
               if not (isinstance(v, dict) and v.get("plugin"))}
    if agent not in builtin:
        return {"ok": False, "message": f"执行体 {agent} 不在内置注册表"}
    builtin[agent]["enabled"] = bool(enabled)
    try:
        REGISTRY_FILE.write_text(json.dumps(builtin, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        invalidate_overview_cache()
        return {"ok": True, "agent": agent, "enabled": bool(enabled)}
    except Exception as e:
        return {"ok": False, "message": f"写入失败:{e}"}


def _probe_entry(entry: dict, r: dict) -> dict:
    """探测单个执行体的运行状态；失败时保留 entry 并标记未探测。"""
    if not entry["enabled"]:
        return entry
    drv = entry["driver"]
    try:
        if drv == "cdp":
            from cdp_driver import wb_visibility
            entry["status"] = wb_visibility()
            entry["probed"] = True
        elif drv == "cb":
            from codebuddy_driver import cb_running, cdp_alive
            entry["status"] = {
                "running": cb_running(),
                "cdp": cdp_alive(timeout=0.8),
                "visible": cb_running(),  # CB 常驻可见窗口
            }
            entry["probed"] = True
        elif r.get("plugin"):
            # 插件执行体:generic_cdp 直接探运行状态;自定义驱动不探测
            try:
                import agent_plugin
                if not agent_plugin.driver_module_name(r):
                    from cdp_generic_driver import get_driver
                    entry["status"] = get_driver(r).visibility()
                    entry["probed"] = True
            except Exception:
                pass
        else:
            mod_name = _DRIVER_MODS.get(drv)
            if mod_name:
                import importlib
                mod = importlib.import_module(mod_name)
                if hasattr(mod, "visibility"):
                    entry["status"] = mod.visibility()
                    entry["probed"] = True
    except Exception:
        pass
    return entry


def agents_overview() -> dict:
    """全部执行体的注册信息 + 运行状态(配置页「执行体」卡数据源)。

    状态探测只做本机只读 visibility；多个执行体并行探测，并缓存 5 秒，
    避免逐个等待未启动应用的 CDP connect 超时。
    """
    with _overview_lock:
        cached = _overview_cache.get("payload")
        if cached and (time.monotonic() - _overview_cache.get("ts", 0.0)) < _OVERVIEW_TTL:
            payload = copy.deepcopy(cached)
            for a in payload.get("agents", []):
                a["busy"] = bool(_busy.get(a.get("name")))
            return payload

    reg = _registry()
    default = default_agent()
    agents = []
    probes = []
    for name, r in reg.items():
        entry = {
            "name": name,
            "driver": r.get("driver", ""),
            "enabled": bool(r.get("enabled")),
            "default": bool(r.get("default")),
            "model_prefix": r.get("model_prefix", ""),
            "description": r.get("description", ""),
            "busy": bool(_busy.get(name)),
            "probed": False,
        }
        agents.append(entry)
        if entry["enabled"]:
            probes.append((entry, r))

    if probes:
        # 线程数封顶 8，避免插件很多时开过多 socket。
        with ThreadPoolExecutor(max_workers=min(8, len(probes)),
                                 thread_name_prefix="agent-probe") as pool:
            list(pool.map(lambda pair: _probe_entry(pair[0], pair[1]), probes))

    payload = {"agents": agents, "default": default}
    with _overview_lock:
        _overview_cache["ts"] = time.monotonic()
        _overview_cache["payload"] = copy.deepcopy(payload)
    return payload


def _infer_agent(text: str) -> str:
    """任务文本点名执行体时路由给点名者(v1.0.2):「让 CodeBuddy …」由 CB 本体
    执行,不再由默认执行体代劳;未点名走默认。点名者未启用时回退默认,不拒单。
    ASR 变体(v1.0.3):cobody/code boddy/扣德巴迪 等听写走样照样命中。
    v1.0.4:Trae 点名(ASR 常把 Trae 听成「车/踹/tar」等)。
    v1.1.1:Qoder 点名(「扣德/寇德」两字单独出现判 Qoder;三字「扣德巴迪」
    判 CodeBuddy —— 检查顺序:先 CB 长词,再 Qoder 短词,长词优先防误吞)。
    v1.1.2 词边界(v1.1.2 实测事故:「打开 .../trae_check.ps1」这类**文件名**
    曾被当成点名 Trae,把委托任务路由给了 Trae):英文名前后必须是边界,
    路径/文件名形态(trae_driver.py、trae-check.ps1、qoder_driver)不触发。
    """
    t = (text or "").lower()
    reg = _registry()
    # 插件执行体点名(v2 插排机制):manifest.match 规则(en 词边界/zh/asr 子串)
    try:
        import agent_plugin
        for pname, m in agent_plugin.load_plugins().items():
            pr = reg.get(pname) or {}
            if pr.get("enabled") and agent_plugin.match_agent(m, text):
                return pname
    except Exception:
        pass
    boundary = r"(?<![a-z0-9])(%s)(?![a-z0-9_\-])"
    if (re.search(boundary % r"codebuddy|code buddy|cobody|code boddy", t)
            or "\u6263\u5fb7\u5df4\u8fea" in t or "\u5bc7\u5fb7\u5df4\u8fea" in t) \
            and (reg.get("codebuddy") or {}).get("enabled"):
        return "codebuddy"
    if (re.search(boundary % r"qoder", t)
            or "\u5bc7\u5fb7" in t or "\u6263\u5fb7" in t) \
            and (reg.get("qoder") or {}).get("enabled"):
        return "qoder"
    if (re.search(boundary % r"trae", t)
            or "\u7fe0\u6ce2" in t or "\u8e29\u96f7" in t) \
            and (reg.get("trae") or {}).get("enabled"):
        return "trae"
    # 抖音点名(2026-12-05):「抖音」「douyin」「热搜」→ douyin 执行体
    # (dy CLI;热榜免登录, 发布/互动需 dy init 扫码)
    if (re.search(boundary % r"douyin|tiktok", t)
            or "\u6296\u97f3" in t or "\u70ed\u641c" in t) \
            and (reg.get("douyin") or {}).get("enabled"):
        return "douyin"
    # 豆包点名(v1.1.4):「豆包」「doubao」;ASR 变体「豆宝/都包」
    if (re.search(boundary % r"doubao", t)
            or "\u8c46\u5305" in t or "\u8c46\u5b9d" in t or "\u90fd\u5305" in t) \
            and (reg.get("doubao") or {}).get("enabled"):
        return "doubao"
    return default_agent()


# ---------------- 任务复杂度 → 模型选型(v1.1.1) ----------------
#
# 实测 WB 模型清单(2026-11-24 CDP 枚举,含价格倍率):
#   免费/极低档: Hy4 flash 0.00x(限时免费) / GLM-5.3-Flash 0.08x / Space-Bunny 0.08x
#               / MiniMax-M3.1-Flash 0.08x / Xiaomi MiMo-V2.6-Pro 0.13x
#   中档:       DeepSeek-V4.1-Flash 0.11x / Step-5-Preview 0.33x / Hy4 0.29x / GLM-5.3 0.69x
#   高档:       Kimi-K3.1-Pro 0.97x / Kimi-K2.8-Preview 0.77x / DeepSeek-V4-Pro 0.51x
#               / GLM-5.2 0.79x / Kimi-K3 1.62x
# 选型原则: 简单任务零消耗(免费档);复杂任务按能力挑中高档,价格可接受即选;
#           点名模型(「用 Kimi 做…」)直接尊重用户指定。

# 简单任务特征: 单一动作/单文件/无依赖链
_SIMPLE_MARKERS = ("打开", "几点", "新建文件夹", "新建一个文件夹", "截图", "打开文件",
                   "念一下", "搜索", "查一下", "翻译", "朗读", "音量", "关机前确认", "时间")
# 复杂任务特征: 多步/多文件/工程性/设计性/长链路
# v1.1.3 扩充(实测漏判:「做一个单文件网页」被判 medium): 交付物类词 + 约束动词计数。
_COMPLEX_MARKERS = ("实现", "重构", "设计", "分析", "完整", "全部", "所有", "部署", "上线",
                    "主页", "网站", "页面", "网页", "项目", "工程", "测试用例", "矩阵", "规划",
                    "调研", "报告", "总结成文", "批量", "遍历", "调试", "修复并", "更新",
                    "改造", "生成", "编写", "开发", "工具", "组件", "表单", "图表",
                    "可视化", "接口", "api", "爬取", "解析", "统计", "上传", "下载")
# 约束动词: 一句话里对交付物提出多项要求(要求/需要/支持/处理/确保/包含)时,
# 即使没有复杂词也按 complex 处理 —— "做一个X,要求A、B、C" 是典型工程任务。
_CONSTRAINT_MARKERS = ("要求", "需要", "支持", "处理", "确保", "包含")
# 中间档特征: 单文件多步,或涉及代码
_MEDIUM_MARKERS = ("脚本", "代码", "函数", "修复", "改一下", "调整", "优化", "写一个")


def _estimate_complexity(text: str) -> str:
    """粗估任务复杂度: simple / medium / complex。

    规则简明可解释(不做 LLM 打分,避免额外消耗):
    - 命中复杂词 ≥2 个,或文本长 >120 字,或含步骤序号 → complex
    - 命中简单词且无复杂词 → simple
    - 其余 → medium
    """
    t = text or ""
    tl = t.lower()
    n_complex = sum(1 for w in _COMPLEX_MARKERS if w in tl)
    n_medium = sum(1 for w in _MEDIUM_MARKERS if w in tl)
    n_simple = sum(1 for w in _SIMPLE_MARKERS if w in tl)
    n_constraint = sum(1 for w in _CONSTRAINT_MARKERS if w in t)
    has_steps = ("1." in t or "①" in t or "第一步" in t)
    if n_complex >= 2 or len(t) > 120 or has_steps:
        return "complex"
    if n_complex >= 1 and (n_medium or len(t) > 60):
        return "complex"
    # v1.1.3: 交付物类任务 + 多项约束 → complex(实测漏判修复)
    if n_complex >= 1 and n_constraint >= 2:
        return "complex"
    if n_constraint >= 3:
        return "complex"
    # 口算/常识快问快答(v1.1.5 实测修复:「豆包 7+8=几」零标记词会落 medium,
    # 导致豆包链错过 Lite 免费档):纯算式或「=几」且无任何复杂/中等词 → simple
    import re as _re
    if n_complex == 0 and n_medium == 0 and (
            _re.search(r"\d+\s*[+\-*/×÷]\s*\d+", t) or "=几" in t or "等于几" in t):
        return "simple"
    if n_simple >= 1 and n_complex == 0 and n_medium == 0:
        return "simple"
    if n_medium >= 1 or n_complex == 1:
        return "medium"
    return "medium"


# 每档的候选模型(按性价比排序: 能力达标的前提下选便宜的)
# 能力依据(公开基准的大盘认知,非精确评测):
#   - DeepSeek-V4-Pro: 代码/综合强,0.51x 性价比高 → complex 首选
#   - Kimi-K3.1-Pro: 长上下文/写作强,0.97x → complex 备选(长文档任务)
#   - GLM-5.2: 均衡,0.79x → complex 兜底
#   - DeepSeek-V4.1-Flash: 代码小任务快且便宜,0.11x → medium 首选
# 价格倍率(2026-11-24 已从模型下拉 UI 枚举核验): 见 wb_tasks/model_calib/ 报告。
# 校准修正(2026-11-24,价格驱动;质量实测因模型切换失效待人工补跑):
#   - medium 第 2/3 位对调: Step-5-Preview(0.33x) 提到 GLM-5.3(0.69x) 之前,消除价格倒挂
#   - complex 第 3/4 位对调: Kimi-K2.8-Preview(0.77x) 提到 GLM-5.2(0.79x) 之前(影响微小)
_MODEL_TIERS = {
    "simple": ["Hy4 flash", "GLM-5.3-Flash", "Space-Bunny", "MiniMax-M3.1-Flash"],
    "medium": ["DeepSeek-V4.1-Flash", "Step-5-Preview", "GLM-5.3"],
    "complex": ["DeepSeek-V4-Pro", "Kimi-K3.1-Pro", "Kimi-K2.8-Preview", "GLM-5.2"],
}


def pick_model(text: str, agent: str = "workbuddy",
               complexity: str | None = None) -> str | None:
    """按任务复杂度选模型(v2.3 全执行体)。

    优先级:注册表 models 配置(点名别名→复杂度档)→ WB 内置校准档 → None。
    CB/Trae/Qoder 档位只用实测验证过的模型(单档如实标注,不编造多档);
    豆包走自己的档位链(select_model_chain),不经此处。
    complexity(M-7 2026-12-05): effort 显式覆盖 —— low→simple/medium→medium/
    high·ultra·max→complex; 缺省=按文本自动估复杂度。
    """
    reg = _registry().get(agent) or {}
    mm = reg.get("models") or {}
    if mm:
        t = (text or "").lower()
        named = mm.get("named") or {}
        # 精确别名优先(长的在前,防「seed-code」被「seed」截胡)
        for alias in sorted(named, key=len, reverse=True):
            if alias and alias in t:
                return named[alias]
        tiers = mm.get("tiers") or {}
        level = complexity or _estimate_complexity(text)
        chain = tiers.get(level) or tiers.get("simple") or []
        return chain[0] if chain else None
    if agent != "workbuddy":
        return None
    return _pick_wb_model(text, complexity)


def _pick_wb_model(text: str, complexity: str | None = None) -> str | None:
    t = (text or "").lower()
    # 用户点名模型优先(部分常用别名)。
    # 判序:先精确别名(deepseek flash / glm pro / 免费 / hy4),再宽松别名(kimi /
    # deepseek / glm / miniMax),避免「deepseek flash」被宽松的「deepseek」抢走。
    named = (
        # 精确别名 → 具体档位(校准/精细点名用)
        (any(v in t for v in ("deepseek flash", "ds flash", "v4.1")) and "DeepSeek-V4.1-Flash") or
        (any(v in t for v in ("glm pro", "glm5.3")) and "GLM-5.3") or
        (any(v in t for v in ("glm flash", "glm5.3 flash")) and "GLM-5.3-Flash") or
        (any(v in t for v in ("step-5", "step5")) and "Step-5-Preview") or
        (any(v in t for v in ("k2.8", "kimi preview")) and "Kimi-K2.8-Preview") or
        (("mimo" in t) and "MiniMax-M3.1-Flash") or
        (("免费" in text or "hy4" in t) and "Hy4 flash") or
        # 宽松别名 → 各系默认档
        ("kimi" in t and "Kimi-K3.1-Pro") or
        ("deepseek" in t and "DeepSeek-V4-Pro") or
        ("glm" in t and "GLM-5.3") or
        ("miniMax" in t.lower() and "MiniMax-M3.1-Flash")
    )
    if named:
        return named
    level = complexity or _estimate_complexity(text)
    return (_MODEL_TIERS.get(level) or [None])[0]


# effort(M-7) → 复杂度档覆盖: low 用轻模型省钱快速, high+ 用强模型
# (全 agent 通用 —— registry tiers / WB 内置档 / doubao 链都按此三档组织)
_EFFORT_TO_COMPLEXITY = {"low": "simple", "medium": "medium",
                         "high": "complex", "ultra": "complex",
                         "max": "complex"}


def _effort_complexity(effort: str | None) -> str | None:
    return _EFFORT_TO_COMPLEXITY.get((effort or "").lower()) or None


def _set_task_model(task_id: str, model: str | None) -> None:
    """选档结果写回任务记录(任务卡"模型"列数据源, M-7)。"""
    if model and task_state is not None:
        try:
            task_state.set_meta(task_id, "model", str(model))
        except Exception:
            pass


def _record_telemetry(task_id: str, agent: str, complexity: str,
                      model: str | None, ok: bool, seconds: float) -> None:
    """遥测埋点:每单成功/失败各追加一行到 data/model_telemetry.jsonl。

    只做追加,不做任何路由/选型决策;写失败不影响主流程(静默吞掉)。
    """
    try:
        tel_path = Path(__file__).resolve().parent.parent / "data" / "model_telemetry.jsonl"
        line = {
            "ts": time.time(),
            "task_id": task_id,
            "agent": agent,
            "complexity": complexity,
            "model": model,
            "ok": ok,
            "seconds": round(seconds, 3),
        }
        with open(tel_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception:
        pass


# 瞬态错误标记(v2.3 统一重试):界面未就绪/发送竞态/面板抖动是间歇性的;
# 额度/订阅类是永久错误,重试无意义,不重试。
_TRANSIENT = ("发送未生效", "请先打开", "首次启动", "聊天面板", "输入框未就绪",
              "面板未能打开", "CDP 投递失败", "发送按钮", "调试口未能启动",
              "无可驱动页面")
_PERMANENT = ("额度", "订阅", "out of credits", "credits")


def deliver(task_id: str, text: str, agent: str | None = None,
            model_override: str | None = None,
            effort: str | None = None,
            source: str | None = None) -> dict:
    """投递入口(v2.5): 系统性意图判定 → 状态机流转 → 瞬态重试 → 会话/用量记录。

    ① 意图判定(task_state.classify):延续请求自动路由到同会话续发;
      WB 忙碌中 → 跟进排队不打断;
    ② 全新任务 → 新任务隔离投递(状态机 queued→dispatching→…);
    ③ 完成后落状态(done/failed)+会话存档。
    effort(M-7 2026-12-05): 推理强度 low/medium/high/ultra/max;
      尽力而为语义 —— 执行体不支持时静默跳过, 不阻断投递。
    source(2026-12-05): 来源入口(xiaozhi/console/mcp/recurring…, 见
      scripts/entry_registry.json)。所有投递路径在此必经入口级安全闸,
      策略按入口分级; 来源写入任务元数据。缺省按 console。"""
    from cdp_driver import _dbg
    t0 = time.monotonic()
    agent_resolved = agent or _infer_agent(text)

    # ⓪ 入口级安全闸(2026-12-05, 所有投递路径必经): 语音/控制台/MCP/定时
    #    同一套裁决(此前控制台与 MCP 绕过安全闸, 同一句话语音被拒而它们直执行)。
    src = (source or "").strip() or "console"
    try:
        import task_executor as _te
        verdict, gate_note = _te.entry_gate(text, src)
    except Exception:
        verdict, gate_note = "pass", "gate_unavailable"
    if verdict == "deny":
        msg = "任务被安全闸拒绝:" + gate_note
        _dbg("entry gate DENY [%s] %s" % (src, gate_note))
        if task_state is not None:
            try:
                if not task_state.get_task(task_id):
                    task_state.create_task(task_id, agent_resolved, text,
                                           model_override)
                task_state.set_meta(task_id, "source", src)
                task_state.set_status(task_id, "failed", msg)
                task_state.set_meta(task_id, "error",
                                    {"code": "SAFETY_GATE", "category": "bridge",
                                     "label": "安全闸拒绝", "hint": gate_note,
                                     "rule": "entry_gate"})
            except Exception:
                pass
        return {"ok": False, "speak": msg}

    # ① 系统性意图判定:延续 or 全新
    if task_state is not None:
        cls = task_state.classify_request(text, agent_resolved)
        if cls["intent"] == "follow_up":
            target = cls["target_task_id"]
            tst = task_state.get_task(target) or {}
            if tst.get("status") == task_state.RUNNING:
                # WB 正在执行该任务 → 排队不打断(实测教训:插队=弄停)
                n = task_state.queue_follow_up(target, text)
                _dbg("follow_up queued for %s (n=%d)" % (target, n))
                return {"ok": False,
                        "speak": f"任务 {target} 还在执行中,本次跟进已排队"
                                 f"(第 {n} 条),该单完成后自动续发"}
            if tst.get("status") == task_state.AWAITING_INPUT:
                _dbg("intent=follow_up -> %s (awaiting input)" % target)
                result = follow_up(target, text, agent=agent_resolved)
                meta = _TASK_META.pop(task_id, {}) or {}
                try:
                    import agent_observability as obs
                    obs.record_session(task_id, target, text, result,
                                       time.monotonic() - t0,
                                       complexity=cls.get("open_task_status") or "",
                                       model=meta.get("model"))
                except Exception:
                    pass
                return result
            # 目标任务已完结 → 当全新任务走下面的流程

    # ② 全新任务(含项目记忆注入 FR-C08 + 建链 FR-C06)
    if task_state is not None:
        task_state.create_task(task_id, agent_resolved, text, model_override)
        # effort(M-7): create_task 会覆盖 dispatch 受理时的登记, 补写
        if effort:
            try:
                task_state.set_meta(task_id, "effort", effort)
            except Exception:
                pass
        # 来源入口入档(2026-12-05): 任务可追溯"从哪个入口来"
        try:
            task_state.set_meta(task_id, "source", src)
        except Exception:
            pass

    # ②·pre 执行前置判定(必经闸门, 2026-12-01 用户定则成文):
    #   先判执行体当前状态与任务归属, 再决定 继续接上/新会话/排队。
    pf = preflight(agent_resolved, task_id)
    _dbg("preflight %s[%s]: %s (%s)"
         % (task_id, agent_resolved, pf["action"], pf.get("reason", "")))
    try:
        if task_state is not None:
            task_state.set_meta(task_id, "preflight",
                                {"action": pf["action"],
                                 "reason": pf.get("reason", "")})
    except Exception:
        pass
    if pf["action"] == "reject":
        return {"ok": False,
                "speak": pf.get("reason") or "前置判定拒绝投递"}

    try:
        import agent_memory
        text = agent_memory.inject_memory(text)  # 项目 memory.md 自动携带
    except Exception:
        pass
    # new_session 决策 → WB 先开全新会话(不接在当前活动会话上)
    if pf["action"] == "deliver_new_session" and agent_resolved == "workbuddy":
        try:
            from cdp_driver import new_chat
            new_chat()
        except Exception:
            pass
    result = _deliver_impl(task_id, text, agent_resolved, model_override,
                           effort=effort)
    if not result.get("ok"):
        err = result.get("speak") or ""
        if any(m in err for m in _TRANSIENT) and \
                not any(p in err.lower() for p in _PERMANENT):
            _dbg("transient retry: %s" % err[:90])
            time.sleep(8)
            result = _deliver_impl(task_id, text, agent_resolved,
                                   model_override, effort=effort)
    meta = _TASK_META.pop(task_id, {}) or {}
    final_status = "done" if result.get("ok") else "failed"
    # 控制面·状态反馈(2026-11-29): 任务以"agent 等用户选择"收尾时,状态
    # 标 awaiting_input(不是 done),speak 加前缀——用户在控制台一眼看到
    # "需你选择",后续用 follow_up 把选择发回同一会话即可继续。
    if final_status == "done":
        try:
            import agent_fork as _af
            f = _af.detect(result.get("speak") or "")
            if f.get("state") in ("asking_choice", "asking_confirmation",
                                  "asking_clarification"):
                final_status = task_state.AWAITING_INPUT
                result["speak"] = ("[需你选择·%s] %s"
                                   % (f.get("state"), result.get("speak") or ""))
                task_state.set_meta(task_id, "fork_pending",
                                    {"state": f.get("state"),
                                     "question": f.get("question", "")[:120]})
                _dbg("task %s fork pending -> awaiting_input" % task_id)
        except Exception:
            pass
    if task_state is not None:
        # 用户控制态不被覆盖(2026-11-29 stop 竞态教训: 后台投递线程收尾
        # 会把 stop_task 刚写的 cancelled/paused 冲掉)
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if cur in ("cancelled", "paused"):
                _dbg("task %s keep user-state %s (skip %s)"
                     % (task_id, cur, final_status))
                return result
        except Exception:
            pass
        task_state.set_status(task_id, final_status, result.get("speak") or "")
        # 错误归位(2026-11-29 用户定则): 失败必须分类落账——任务挂 error 字段,
        # 执行体挂健康账本;控制台/SDK/onboard 从这两处读,不再有散落的报错文本
        if final_status == "failed":
            try:
                import agent_errors
                err = agent_errors.classify(result.get("speak") or "")
                task_state.set_meta(task_id, "error", err)
                agent_errors.record_health(agent_resolved, False,
                                           result.get("speak") or "",
                                           source="deliver")
            except Exception:
                pass
        # FR-C06: 新任务自动建链(链头=本任务)
        try:
            if not task_state.chain_of_task(task_id):
                task_state.create_chain(task_id,
                                        (text or "")[:60],
                                        task_id, agent_resolved)
        except Exception:
            pass
        # FR-C09: 注意力事件(done/failed/stalled 三类在此; needs_confirm 在确认闸)
        try:
            import agent_events
            if not agent_events._consumers:
                agent_events.register_defaults()
            agent_events.emit("task." + ("done" if result.get("ok") else "failed"),
                              task_id=task_id, agent=agent_resolved,
                              summary=(result.get("speak") or "")[:120])
        except Exception:
            pass
    try:
        import agent_observability as obs
        # v2.8 会话柄入档(修复 follow_up 断链): title 供跟进定向。
        # FR-C05 补全: 此前 capture 只更新内存变量, 从未落到 task_state
        # (session_title 字段设计了但无人写入 → follow_up 永远"标题为空")。
        _sess_title = ""
        try:
            from cdp_driver import last_session_title as _lst
            _sess_title = _lst() or ""
        except Exception:
            pass
        if not _sess_title:
            # 兜底: 活动标题读空(切换时滞) → 读侧栏最新卡片标题
            # (投递新建的任务会话, v2.8)
            try:
                import asyncio as _aio
                from cdp_driver import _latest_session_title_async as _lst2
                _sess_title = _aio.run(_lst2()) or ""
            except Exception:
                pass
        if _sess_title and task_state is not None:
            try:
                task_state.set_meta(task_id, "session_title", _sess_title)
            except Exception:
                pass
        obs.record_session(task_id, meta.get("agent") or agent_resolved, text,
                           result, time.monotonic() - t0,
                           complexity=meta.get("complexity") or "",
                           model=meta.get("model"), title=_sess_title)
    except Exception:
        pass
    return result


# 并行执行体(每任务独立会话, 可并行多任务): 2026-12-01 实验 A/B/C 实证
_PARALLEL_AGENTS = ("workbuddy", "doubao", "doubaox")


def preflight(agent: str, task_id: str) -> dict:
    """执行前置判定(必经闸门, 2026-12-01 用户定则成文)。

    Agent 做任务前必须先判当前任务状态:
      ① 有没有别的任务在跑?  ② 是不是我要做的那个任务?
      ③ 用户手动活动(UI 信号自动感知, 不需要用户报告)
    判完才决定: 继续接上 / 新会话投递 / 排队 / 拒绝。

    返回 {action, reason, checks}:
      deliver            — 直接投递(执行体空闲)
      deliver_new_session— 开新会话投递(并行执行体忙于别的任务/用户活动)
      reject             — 拒投(非并行执行体忙于别人的任务)
    判定过程写入 checks(可审计)。
    """
    checks = []

    # ⓪ 用户手动活动感知(v2.8, 仅 WB —— UI 信号自动判, 不问用户):
    #   停止按钮可见 = 有回合在跑(用户手动任务!); 活动会话非桥柄 =
    #   用户手动会话。WB 支持并行 → 开新会话投递, 绝不打断用户回合。
    if agent == "workbuddy":
        try:
            import cdp_driver
            act = cdp_driver.activity_state()
            checks.append({"check": "user_activity", **{
                k: act.get(k) for k in
                ("stop_visible", "has_title", "is_bridge_session")}})
            if act.get("stop_visible"):
                checks.append({"check": "user_turn_running",
                               "decision": "new_session_no_interrupt"})
                return {"action": "deliver_new_session",
                        "reason": "检测到用户回合正在执行(停止按钮可见),"
                                  " 本任务开新会话并行投递, 不打断",
                        "checks": checks}
        except Exception:
            checks.append({"check": "user_activity", "error": "unavailable"})

    # ① 桥内状态: 该执行体是否在跑任务? 在跑谁?
    busy_task = _busy.get(agent)
    busy_status = None
    if busy_task and task_state is not None:
        busy_status = (task_state.get_task(busy_task) or {}).get("status")
    checks.append({"check": "bridge_busy", "task": busy_task,
                   "status": busy_status})

    if busy_task and busy_task != task_id \
            and busy_status in ("running", "dispatching", None):
        if agent in _PARALLEL_AGENTS:
            return {"action": "deliver_new_session",
                    "reason": "执行体正在跑 %s, 本任务开新会话并行投递"
                              % busy_task,
                    "checks": checks}
        return {"action": "reject",
                "reason": "执行器 %s 正在处理 %s, 本任务需排队稍后再试"
                          % (agent, busy_task),
                "checks": checks}

    # ② 会话归属(WB): 新任务默认新会话隔离 —— 不接在当前活动会话上
    # (用户可能正在会话里干活; new_chat 由调用方执行)。
    if agent == "workbuddy":
        checks.append({"check": "session_isolation",
                       "action": "new_chat_before_deliver"})

    return {"action": "deliver", "reason": "执行体空闲", "checks": checks}


def follow_up(task_id: str, text: str, agent: str | None = None) -> dict:
    """Run-to-Done 跟进(v1.1.0):向既有任务会话续发,不新建会话。

    text 建议"继续完成剩余部分/加上 XX",前序产出仍在新执行器上下文里。
    返回 {ok, speak, turns};会话柄与回合数记录在该任务 sessions 记录上。"""
    from cdp_driver import _dbg
    sess = None
    try:
        import agent_observability as obs
        sess = obs.session_detail(task_id)
    except Exception:
        pass
    if not sess:
        return {"ok": False, "speak": "找不到任务 %s 的会话记录" % task_id}
    # 入口级安全闸(2026-12-05): 跟进文本沿用原任务的入口策略
    # (语音任务的跟进仍按语音策略; 无人值守入口不能借 follow_up 绕闸)
    try:
        import task_executor as _te
        _src = (((task_state.get_task(task_id) or {}).get("source")
                 if task_state is not None else "") or "console")
        _v, _n = _te.entry_gate(text, _src)
    except Exception:
        _v, _n = "pass", ""
    if _v == "deny":
        return {"ok": False, "speak": "任务被安全闸拒绝:" + _n}
    tgt = agent or sess.get("agent")
    reg = _registry().get(tgt) or {}
    if not reg.get("enabled"):
        return {"ok": False, "speak": f"执行器 {tgt} 未启用,无法跟进"}
    if _busy.get(tgt):
        return {"ok": False, "speak": f"执行器 {tgt} 正在处理上一条任务,请稍后再试"}
    # 守卫(v1.1.0 实测教训):只允许跟进该执行体**最新一单**——
    # WB 是连续会话,跟进文本会进它当前聊天;若它在做别的任务,
    # 指令就会插错会话(2026-11-27 误发"改三行"进 UI 任务会话的教训)。
    latest = None
    try:
        import agent_observability as obs_l
        for r in obs_l._read_all():
            if r.get("agent") == tgt:
                if not latest or r.get("ts", 0) >= latest.get("ts", 0):
                    latest = r
    except Exception:
        pass
    if latest and latest.get("task_id") != task_id:
        cur = latest.get("task_id")
        # v2.6 任务隔离(2026-12-01, 用户定则): 目标不符时**判会话归属**——
        # 最新任务已完结 → 本跟进自动降级为新任务(开新会话投递, 不死掉);
        # 最新任务在跑 → 不打断, 提示排队(原语义)。
        cur_status = None
        try:
            import task_state as _ts
            cur_status = (_ts.get_task(cur) or {}).get("status")
        except Exception:
            pass
        if cur_status in ("done", "failed", "cancelled"):
            _dbg("follow_up %s -> target %s finished(%s), "
                 "downgrade to new session task" % (task_id, cur, cur_status))
            r = deliver("fu-%s-%s" % (task_id[:18],
                                      time.strftime("%m%d-%H%M%S")),
                        text, agent=tgt)
            r["speak"] = ("原任务 %s 已完结(%s), 本跟进已转新任务执行。 "
                          % (cur, cur_status)) + (r.get("speak") or "")
            return r
        return {"ok": False,
                "speak": f"执行器 {tgt} 正在执行 {cur}(非 {task_id}),"
                         f"本跟进已拒发以防插错会话; 请等 {cur} 完成后再试,"
                         f"或直接跟进 {cur}"}

    fu_text = "继续之前的任务:%s" % text if "继续" not in (text or "")[:6] else text
    # FR-C07 context_pack(FR-C08 L1 回合记忆的注入形态):
    #   跨执行器接力(agent 显式且≠原执行器)→ full 全量摘要注入
    #   同执行器续发 → 不注入(GUI 会话自带上下文)
    orig_agent = (sess.get("agent") or "")
    if agent and agent != orig_agent:
        try:
            import context_pack
            pack = context_pack.build(tgt, strategy="full")
            fu_text = context_pack.inject(pack, fu_text)
            _dbg("context_pack injected (%d chars) for relay %s→%s"
                 % (len(pack), orig_agent, tgt))
        except Exception as e:
            _dbg("context_pack skipped: %s" % str(e)[:90])
    # Run-to-Done(v1.1.0):WB 完成多步开发要 5-20 分钟,跟进轮询窗口给足
    fu_timeout = max(900.0, float(reg.get("timeout", 180)))
    # FR-C11: 原始任务文本传给驱动层——分叉自动应答(路径澄清)从中取答案
    orig_text = ""
    try:
        import task_state
        orig_text = (task_state.get_task(task_id) or {}).get("text", "")
    except Exception:
        pass
    # 路径显式化(2026-11-28 实测): 跟进用相对引用("core_test.txt")时 WB 会
    # 犹豫反问"建议换会话"而不执行。原任务里有绝对路径而跟进没提 → 自动附上。
    try:
        import re as _re
        if orig_text and not _re.search(r"[A-Za-z]:[\\/]", text or ""):
            paths = _re.findall(r"[A-Za-z]:[\\/][^\s,，;；\"']{4,}", orig_text)
            if paths:
                fu_text += "\n涉及路径:%s" % " ".join(dict.fromkeys(paths))
                _dbg("follow_up paths appended (%d)" % len(paths))
    except Exception:
        pass
    # FR-C05 会话柄: 跟进前按标题定向激活原会话+内容验证(实测盲发会
    # 落进 HOME 编辑器新开会话/落进遗留分叉会话,T05 两次教训)
    resume_title = ""
    try:
        resume_title = (task_state.get_task(task_id) or {}).get(
            "session_title", "") if orig_text else ""
    except Exception:
        pass
    # v2.8 断链补全: task_state 无柄时读 sessions 记录的 title
    # (record_session 已入档会话标题)
    if not resume_title:
        try:
            resume_title = (sess or {}).get("title", "")
        except Exception:
            resume_title = ""
    t0 = time.monotonic()
    _busy[tgt] = True
    try:
        if reg.get("driver") == "cdp":
            from cdp_driver import deliver_and_collect
            reply = deliver_and_collect(fu_text,
                                        timeout=fu_timeout,
                                        follow_up=True,
                                        task_text=orig_text,
                                        resume_title=resume_title,
                                        resume_marker=(orig_text or "")[:16])
        elif reg.get("plugin"):
            import agent_plugin
            mod = agent_plugin.driver_module_name(reg)
            if mod:
                import importlib
                drv = importlib.import_module(mod)
            else:
                from cdp_generic_driver import get_driver
                drv = get_driver(reg)
            if hasattr(drv, "send_and_collect_follow_up"):
                reply = drv.send_and_collect_follow_up(
                    fu_text, timeout=float(reg.get("timeout", 180)))
            else:
                reply = drv.send_and_collect(fu_text,
                                             timeout=float(reg.get("timeout", 180)))
        else:
            mod_name = {"trae": "trae_driver", "qoder": "qoder_driver",
                        "doubao": "doubao_driver"}.get(reg.get("driver"))
            if not mod_name:
                return {"ok": False, "speak": f"执行器 {tgt} 暂不支持跟进"}
            import importlib as _il
            mod = _il.import_module(mod_name)
            if hasattr(mod, "send_and_collect_follow_up"):
                reply = mod.send_and_collect_follow_up(
                    fu_text, timeout=float(reg.get("timeout", 180)))
            else:  # 这些执行体天然同会话,直接续发
                reply = mod.send_and_collect(fu_text,
                                             timeout=float(reg.get("timeout", 180)))
        _dbg("follow_up %s -> ok (%d chars)" % (task_id, len(reply or "")))
        try:
            import agent_observability as obs
            obs.append_turn(task_id, fu_text, reply,
                            time.monotonic() - t0)
        except Exception:
            pass
        return {"ok": True, "speak": reply}
    except Exception as e:
        return {"ok": False, "speak": f"跟进失败:{e}"}
    finally:
        _busy[tgt] = False


class FollowUpWorker(threading.Thread):
    """FR-C03 队列续发 worker(v1.1.0,SRS DETAIL-A 规格)。

    30s 周期扫描 awaiting_input 且有排队跟进的任务,自动同会话续发。
    在 relay 守护进程内启动(daemon 线程);失败分流:
      瞬态 → 回队首(内存计数≤3, 超限标 failed+通知)
      执行体忙 → 保持队列下轮再试
      永久(额度/订阅) → 清队列 + failed + 通知
    完成/失败均走 FEEDBACK(F02 toast;F01 TTS v1.3)。"""

    def __init__(self, interval: float = 30.0):
        super().__init__(daemon=True, name="follow-up-worker")
        self.interval = interval
        self._stop = threading.Event()
        self._retries: dict[str, int] = {}  # task_id → 连续瞬态失败次数

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        # 首轮先等一个 interval(2026-11-29 竞态教训: 立即执行的 cycle 会在
        # 调用方 pause_task 落盘前抢跑,把刚入队的跟进按失败清掉)
        while not self._stop.is_set():
            if self._stop.wait(self.interval):
                break
            try:
                self._cycle()
            except Exception as e:
                _dbg("follow-up worker cycle error: %s" % str(e)[:120])

    def _cycle(self) -> None:
        if task_state is None:
            return
        for t in task_state.tasks_with_pending_follow_ups():
            tid = t.get("task_id")
            agent = t.get("agent")
            if not tid or not agent or _busy.get(agent):
                continue
            # 暂停态(控制面 pause_task): 冻结续发,直到 resume_task
            if t.get("status") == "paused":
                continue
            # 守卫一致:只续发执行体最新一单(非最新=插错会话风险)
            latest = task_state.latest_task_for_agent(agent)
            if not latest or latest.get("task_id") != tid:
                continue
            self._continue_one(tid, agent)

    def _continue_one(self, task_id: str, agent: str) -> None:
        from cdp_driver import _dbg
        text = task_state.pop_follow_up(task_id)
        if not text:
            return
        t0 = time.monotonic()
        result = follow_up(task_id, text, agent=agent)
        if result.get("ok"):
            self._retries.pop(task_id, None)
            _dbg("worker: follow-up delivered for %s" % task_id)
            try:
                import telemetry
                telemetry.notify("BotCabin · 跟进完成",
                                 (result.get("speak") or "")[:80])
            except Exception:
                pass
            return

        speak = result.get("speak") or ""
        if "正在处理上一条任务" in speak or "正在处理" in speak:
            task_state.requeue_front(task_id, text)  # 忙,保持队首下轮再试
            _dbg("worker: %s busy, requeued" % agent)
            return
        if any(m in speak for m in _TRANSIENT) and \
                not any(p in speak.lower() for p in _PERMANENT):
            n = self._retries.get(task_id, 0) + 1
            self._retries[task_id] = n
            if n <= 3:
                task_state.requeue_front(task_id, text)
                _dbg("worker: transient, requeued (%d/3)" % n)
                return
            speak = f"跟进连续失败 {n} 次:{speak}"
        # 永久失败/重试超限:清队列 + 标 failed + 通知
        # 用户控制态不被覆盖(stop/pause 刚写的 cancelled/paused 优先)
        try:
            cur = (task_state.get_task(task_id) or {}).get("status")
            if cur in ("cancelled", "paused"):
                _dbg("worker: %s user-state %s, skip fail-mark" % (task_id, cur))
                return
        except Exception:
            pass
        task_state.set_status(task_id, task_state.FAILED, speak)
        task_state.pop_follow_up(task_id) if task_state.has_queued_follow_up(task_id) else None
        while task_state.has_queued_follow_up(task_id):
            task_state.pop_follow_up(task_id)
        self._retries.pop(task_id, None)
        _dbg("worker: follow-up FAILED for %s: %s" % (task_id, speak[:90]))
        try:
            import telemetry
            telemetry.notify("BotCabin · 跟进失败", speak[:80])
        except Exception:
            pass


def start_follow_up_worker(interval: float = 30.0) -> FollowUpWorker:
    """启动队列续发 worker(relay 守护进程调用;幂等)。"""
    global _fu_worker
    if _fu_worker and _fu_worker.is_alive():
        return _fu_worker
    _fu_worker = FollowUpWorker(interval)
    _fu_worker.start()
    _dbg("follow-up worker started (interval=%ss)" % interval)
    return _fu_worker


# ---------- 控制面(2026-11-29): stop / pause / resume ----------
# 用户验收点: 对执行体的控制=发任务/停/暂停/继续/自动应答/状态反馈 全部可用。

def pause_task(task_id: str) -> dict:
    """暂停: 状态置 paused,FollowUpWorker 跳过,队列里的跟进不再自动续发。"""
    t = task_state.set_status(task_id, "paused")
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    _dbg("task %s paused" % task_id)
    return {"ok": True, "speak": "任务 %s 已暂停(跟进队列冻结)" % task_id}


def resume_task(task_id: str) -> dict:
    """继续: paused → awaiting_input,队列跟进恢复自动续发。"""
    t = task_state.get_task(task_id)
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    if t.get("status") != "paused":
        return {"ok": False, "speak": "任务 %s 不在暂停态(%s)"
                                        % (task_id, t.get("status"))}
    task_state.set_status(task_id, task_state.AWAITING_INPUT)
    _dbg("task %s resumed" % task_id)
    return {"ok": True, "speak": "任务 %s 已继续" % task_id}


def stop_task(task_id: str) -> dict:
    """停止: 点执行体 UI 的「停止」按钮终止当前回合,任务置 cancelled。

    WB 多任务并行模型下这只停"当前活动回合"——若执行体同时跑多个任务,
    以执行体当前会话为准(如实反馈,不假装精确)。
    """
    t = task_state.get_task(task_id)
    if not t:
        return {"ok": False, "speak": "找不到任务 %s" % task_id}
    agent = t.get("agent") or "workbuddy"
    reg = _registry().get(agent) or {}
    clicked = False
    try:
        if agent == "workbuddy" or reg.get("driver") == "cdp":
            from cdp_driver import stop_wb
            clicked = bool(stop_wb())
        elif reg.get("driver") in ("trae", "qoder", "doubao", "cb"):
            import importlib
            mod = {"trae": "trae_driver", "qoder": "qoder_driver",
                   "doubao": "doubao_driver",
                   "cb": "codebuddy_driver"}[reg["driver"]]
            drv = importlib.import_module(mod)
            if hasattr(drv, "stop"):
                clicked = bool(drv.stop())
    except Exception as e:
        _dbg("stop_task driver error: %s" % str(e)[:120])
    task_state.set_status(task_id, "cancelled",
                          "用户执行了停止(执行体按钮%s)"
                          % ("已点击" if clicked else "未找到,仅标记取消"))
    _dbg("task %s stopped (driver stop=%s)" % (task_id, clicked))
    return {"ok": True,
            "speak": "任务 %s 已停止(%s)" % (task_id,
                                            "已点执行体停止按钮" if clicked
                                            else "执行体无运行回合,仅标记取消")}


_FORK_ROUNDS = 3  # 单次投递内分叉自动应答轮数上限(与 WB 版一致)
_DONE_HINTS_FORK = ("已完成", "已经完成", "已创建", "已修改", "已删除", "已写入",
                    "已追加", "已保存", "任务完成", "已生成", "已提取", "已更新")


def _fork_loop_generic(send_fn, reply: str, task_text: str, timeout: float,
                       label: str = "") -> str:
    """FR-C11 通用分叉桥(router 层,所有执行器共用)。

    send_fn(text, timeout) 是执行器的原路续发入口(同会话语义)。
    循环: detect → auto_respond → 续发 → 再收集;≤ _FORK_ROUNDS 轮。
    完成语防护(礼貌收尾≠提问)/无答案转人工,与 WB 版 _handle_forks 同语义;
    结果回写案例库(FR-C11-L 学习闭环)。
    """
    import agent_fork as _af
    for rnd in range(1, _FORK_ROUNDS + 1):
        fork = _af.detect(reply)
        if fork["state"] in ("normal", "awaiting_input"):
            return reply
        if any(h in reply for h in _DONE_HINTS_FORK):
            return reply
        auto = _af.auto_respond(fork, task_text=task_text)
        if not auto:
            _dbg("fork[%s] detected but no auto-answer, needs human"
                 % fork["state"])
            return reply
        _dbg("fork[%s] round %d -> auto-respond: %s"
             % (fork["state"], rnd, auto[:60]))
        try:
            reply2 = send_fn(auto, timeout=min(timeout, 180.0))
        except Exception as e:
            _dbg("fork auto-respond send failed: %s" % str(e)[:120])
            _af.record_case(reply, fork.get("state"), auto, "unhandled",
                            source=label or "router")
            return reply
        if not reply2:
            _af.record_case(reply, fork.get("state"), auto, "answered",
                            source=label or "router")
            return reply
        outcome = "re_asked" if reply2 == reply else (
            "resolved" if _af.detect(reply2)["state"]
            in ("normal", "awaiting_input") else "answered")
        _af.record_case(reply, fork.get("state"), auto, outcome,
                        source=label or "router")
        reply = reply2
    return reply


def doubao_plan(prompt: str, timeout: float = 120) -> str:
    """LLM 规划器(2026-12-05, 供 douyin_cli 的复杂意图翻译用)。

    用户指出的架构缺口: dy CLI 是确定性工具无模型, 复杂意图需要 agent 规划。
    这里用豆包(GUI)做一次性命令规划 —— 轻模型(Lite 免费档)、低推理,
    只输出命令 JSON。失败返回空串(调用方回退规则层)。
    """
    try:
        from doubao_driver import send_and_collect, select_model
        try:
            select_model("豆包 2.1 Lite")
        except Exception:
            pass  # 保持当前档也能规划
        return send_and_collect(prompt, timeout=timeout) or ""
    except Exception as e:
        _dbg("doubao_plan failed: %s" % str(e)[:100])
        return ""


def _deliver_impl(task_id: str, text: str, agent: str | None = None,
                  model_override: str | None = None,
                  effort: str | None = None) -> dict:
    """把任务投递给指定(或点名)执行体,阻塞至完成,返回 {"speak": 结论}。

    线程模型:每个执行体单并发(锁保证);由调用方(relay 的任务线程)决定
    在自己线程里同步等待,不阻塞隧道主循环。
    effort(M-7): 推理强度,尽力而为 —— 豆包真档位切换,Qoder 映射档位,
    其他执行体静默跳过。
    """
    t_start = time.monotonic()
    _tel_agent = None
    _tel_complexity = _estimate_complexity(text)
    _tel_model = None
    _tel_ok = False
    agent = (agent or "").strip() or _infer_agent(text)
    _tel_agent = agent
    # effort(M-7) → 复杂度覆盖: low/simple·medium/high+/complex,
    # 全 agent 通用(registry tiers / WB 内置档 / doubao 链都按此三档组织)
    eff_complex = _effort_complexity(effort)
    reg = _registry().get(agent)
    if not reg or not reg.get("enabled"):
        _record_telemetry(task_id, agent, _tel_complexity, _tel_model, False,
                          time.monotonic() - t_start)
        return {"ok": False, "speak": f"执行器 {agent} 未注册或未启用"}
    # M-10 复核(2026-12-05): effort 仅对明确支持的执行体生效(WB 三档/
    # Qoder 档位/豆包五档)。默认如实记"未应用", 各分支真正切换成功才改写
    # 为 True —— 不让台账出现"要求了高档位就已应用"的假象。
    if effort:
        try:
            task_state.set_meta(task_id, "effort_applied", False)
        except Exception:
            pass

    with _lock:
        if _busy.get(agent):
            # v2.6 并行解锁(A11+preflight): 并行执行体(WB/doubao)每任务
            # 独立会话可并行 —— preflight 已判会话归属, 此处不拒绝;
            # 串行执行体保持单并发拒绝。
            if agent not in _PARALLEL_AGENTS:
                _record_telemetry(task_id, agent, _tel_complexity, _tel_model,
                                  False, time.monotonic() - t_start)
                return {"ok": False,
                        "speak": f"执行器 {agent} 正在处理上一条任务,请稍后再试"}
        _busy[agent] = agent if agent in _PARALLEL_AGENTS else True
    try:
        if reg.get("driver") == "cdp":
            from cdp_driver import deliver_and_collect
            # 瞬态重试(v1.0.3):界面未就绪/发送竞态是间歇性的,等 10 秒重试一次;
            # 实测同一任务第二轮即成。非瞬态错误(未找到 exe 等)直接如实返回。
            transient = ("发送未生效", "请先打开", "首次启动", "聊天面板")
            last_err = ""
            for attempt in range(1, 3):
                try:
                    # 消耗策略(v2.4): model_override(协助开发钉档)优先,
                    # 否则按任务复杂度自动选档,模型切换在新会话内、输入前执行。
                    # M-7: effort 显式覆盖复杂度(low→轻档/high+→强档)。
                    # M-10(2026-12-05 实测): WB 模型下拉前三项是**原生推理档位**
                    # 快速0.15x/均衡0.50x/极致1.00x —— effort 直接映射档位;
                    # 指定了具体模型(model_override)则模型优先(档位与模型互斥)。
                    if model_override:
                        model_pref = model_override
                    elif effort and agent == "workbuddy":
                        _WB_EFFORT = {"low": "快速", "medium": "均衡",
                                      "high": "极致", "ultra": "极致",
                                      "max": "极致"}
                        model_pref = _WB_EFFORT.get(effort)
                        if model_pref:
                            task_state.set_meta(task_id, "effort_applied", True)
                        if not model_pref:
                            model_pref = pick_model(text, agent,
                                                    complexity=eff_complex)
                    else:
                        model_pref = pick_model(text, agent,
                                                complexity=eff_complex)
                    _tel_model = model_pref
                    _set_task_model(task_id, model_pref)
                    reply = deliver_and_collect(
                        text, timeout=float(reg.get("timeout", 180)),
                        model_pref=model_pref)
                    _tel_ok = True
                    # FR-C05 会话柄: 记下刚工作的会话标题,跟进期定向用
                    try:
                        import task_state as _ts
                        from cdp_driver import last_session_title
                        if last_session_title():
                            _ts.set_meta(task_id, "session_title",
                                         last_session_title())
                    except Exception:
                        pass
                    return {"ok": True, "speak": reply}
                except Exception as e:
                    last_err = str(e)
                    if attempt < 2 and any(m in last_err for m in transient):
                        time.sleep(10)
                        continue
                    return {"ok": False, "speak": f"执行失败:{last_err}"}
            return {"ok": False, "speak": f"执行失败:{last_err}"}
        if reg.get("driver") == "trae":
            # Trae 本体驱动(v1.1):CDP 9225,聊天主文档直接驱动
            from trae_driver import send_and_collect, select_model, current_model
            try:
                model_pref = model_override or pick_model(
                    text, agent, complexity=eff_complex)
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                if model_pref:
                    try:
                        select_model(model_pref)
                    except Exception as e:
                        # M-10 复核(2026-12-05): 切换失败不能再让台账停留在
                        # "意图模型" —— 回读芯片, 如实记录实际生效档。
                        _dbg("trae model keep-current: %s" % str(e)[:90])
                        try:
                            actual = current_model()
                        except Exception:
                            actual = ""
                        _tel_model = actual or "keep-current"
                        _set_task_model(task_id, _tel_model)
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "douyin_cli":
            # 抖音 CLI(2026-12-05): 命令式工具 —— 桥做"自然语言→dy 子命令"
            # 翻译(热点/搜索/数据/下载/发布), JSON 结果转人读结论
            import douyin_cli
            try:
                reply = douyin_cli.dispatch_text(
                    text, timeout=float(reg.get("timeout", 120)))
                _tel_ok = True
                _tel_model = "dy"
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"抖音操作失败:{e}"}
        if reg.get("driver") == "cli":
            import cli_driver
            try:
                reply = cli_driver.send_and_collect(
                    text, timeout=float(reg.get("timeout", 300)),
                    effort=effort, model=model_override)
                _tel_ok = True
                _tel_model = model_override or ("auto(effort=%s)" % effort
                                                if effort else "auto")
                _set_task_model(task_id, _tel_model)
                reply = _fork_loop_generic(
                    lambda t, to: cli_driver.send_and_collect(
                        t, timeout=to, effort=effort, model=model_override),
                    reply, text, float(reg.get("timeout", 300)), label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "qoder":
            # Qoder 本体驱动(v1.1.1):CDP 9226,订阅 Credits 内无按次计费;
            # 工作区由 Qoder 自管(落 Documents\Qoder\<日期>\<hash>),适合描述性任务
            # M-7: 档位即强度(经济/快速/极致)——effort 直接映射档位名
            from qoder_driver import send_and_collect, select_model
            try:
                _QODER_EFFORT = {"low": "经济", "medium": "快速", "high": "极致"}
                if model_override:
                    model_pref = model_override
                elif effort and effort in _QODER_EFFORT:
                    model_pref = _QODER_EFFORT[effort]
                    task_state.set_meta(task_id, "effort_applied", True)
                else:
                    model_pref = pick_model(text, agent,
                                            complexity=eff_complex)
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                if model_pref:
                    try:
                        select_model(model_pref)
                    except Exception as e:
                        _dbg("qoder model keep-current: %s" % str(e)[:90])
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "doubao":
            # 豆包桌面版驱动(v1.2,2026-11-25):CDP 9227 + 真鼠标模型切换
            # (React 校验 isTrusted,合成事件无效;档位链 simple=Lite 免费,
            #  medium=DS Flash 0.01x,complex=Qwen 4 Max→Kimi→DS Flash 兜底;
            #  需订阅的档位自动落到链内下一个可用档)
            # M-7(2026-12-05): effort 真档位 —— 面板「推理强度」二级菜单
            # 低/中/高/极高/最高;失败不阻断投递(尽力而为)。
            from doubao_driver import (select_model_chain, select_model,
                                       send_and_collect, select_effort)
            try:
                if model_override:
                    select_model(model_override)
                    _tel_model = model_override
                    _set_task_model(task_id, model_override)
                else:
                    # M-7: effort 覆盖复杂度 → 档位链(low→Lite 链, high→强模型链)
                    _tel_model = select_model_chain(
                        text, eff_complex or _tel_complexity)
                    _set_task_model(task_id, _tel_model)
                if effort:
                    try:
                        r_eff = select_effort(effort)
                        _dbg("doubao effort -> %s (%s)" % (effort, r_eff))
                        task_state.set_meta(task_id, "effort_applied", True)
                    except Exception as e:
                        _dbg("doubao effort skip %s: %s" % (effort, str(e)[:80]))
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") == "cb":
            from codebuddy_driver import send_and_collect, select_model
            try:
                model_pref = model_override or pick_model(
                    text, agent, complexity=eff_complex) \
                    or reg.get("model_prefix") or "Hy4Free"
                _tel_model = model_pref
                _set_task_model(task_id, model_pref)
                try:
                    select_model(model_pref)
                except Exception as e:
                    _dbg("cb model keep-current: %s" % str(e)[:90])
                reply = send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(send_and_collect, reply, text,
                                           float(reg.get("timeout", 180)),
                                           label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("driver") in ("openai_compat", "opencode"):
            # 标准模块驱动(2026-12-05 补线): openai_compat_driver /
            # opencode_driver 早已存在但路由没有分支 —— 启用后会落到
            # "CLI 驱动尚未接入"的兜底。契约与插件驱动一致
            # (visibility/ensure/send_and_collect), 实验性, 默认关闭。
            import importlib
            try:
                drv = importlib.import_module(
                    {"openai_compat": "openai_compat_driver",
                     "opencode": "opencode_driver"}[reg["driver"]])
                _tel_model = model_override or "auto"
                _set_task_model(task_id, _tel_model)
                reply = drv.send_and_collect(
                    text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(
                    lambda t, to: drv.send_and_collect(t, timeout=to),
                    reply, text, float(reg.get("timeout", 180)), label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        if reg.get("plugin"):
            # 插件执行体(v2 插排机制,2026-11-26):manifest 驱动,零核心代码接入。
            # driver=generic_cdp → 通用 CDP 驱动(manifest 填选择器/端口/真鼠标开关);
            # driver=module:x    → 自定义驱动模块(契约: ensure/send_and_collect/
            #                      select_model/visibility)。
            # 选档链来自 manifest.models(点名别名优先→复杂度档),切换失败自动落
            # 链内下一个;无 models 配置则保持当前档不切。
            import importlib
            try:
                import agent_plugin
                mod = agent_plugin.driver_module_name(reg)
                if mod:
                    drv = importlib.import_module(mod)
                else:
                    from cdp_generic_driver import get_driver
                    drv = get_driver(reg)
                chain = agent_plugin.model_chain(reg, text, _tel_complexity) \
                    if hasattr(drv, "select_model") else []
                # 注意: 此处绝不写函数内 `from cdp_driver import _dbg`——
                # 那会把 _dbg 变成整个 _deliver_impl 的局部变量,导致前面
                # 各分支 select_model 失败兜底调 _dbg 时 UnboundLocalError
                # (2026-11-29 AST 扫描定位,trae/qoder/cb 真错误全被它遮住)。
                for m in chain:
                    try:
                        drv.select_model(m)
                        _tel_model = m
                        _dbg("plugin %s model -> %s" % (agent, m))
                        break
                    except Exception as e:
                        _dbg("plugin %s model skip %s: %s" % (agent, m, str(e)[:90]))
                reply = drv.send_and_collect(text, timeout=float(reg.get("timeout", 180)))
                _tel_ok = True
                reply = _fork_loop_generic(
                    lambda t, to: drv.send_and_collect(t, timeout=to),
                    reply, text, float(reg.get("timeout", 180)), label=agent)
                return {"ok": True, "speak": reply}
            except Exception as e:
                return {"ok": False, "speak": f"执行失败:{e}"}
        # 未识别驱动(占位): 如实报出驱动类型, 便于接入新执行体时定位
        return {"ok": False,
                "speak": f"执行器 {agent} 的驱动 {reg.get('driver')} 尚未接入"}
    finally:
        _busy[agent] = False
        _TASK_META[task_id] = {"agent": _tel_agent or agent,
                               "complexity": _tel_complexity,
                               "model": _tel_model}
        _record_telemetry(task_id, _tel_agent or agent, _tel_complexity,
                          _tel_model, _tel_ok, time.monotonic() - t_start)
