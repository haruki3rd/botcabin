# -*- coding: utf-8 -*-
"""model_catalog.py —— 五端模型能力目录(M-8, 2026-12-05)。

对齐 magpie 模型元数据 schema(逐字段对照其 CN_MODELS 定义):
  {id, display, context(上下文窗口), efforts(该模型支持的推理档),
   max_output, credits(计费倍率/免费), free(零成本档)}

数据来源(全部实测):
  doubao: 模型面板枚举(2026-12-05 截图: 豆包2.1 Lite 0.01x … GLM 5.3 Flash
          0.08x)+推理强度独立五档(低/中/高/极高/最高)
  workbuddy: registry 校准档+magpie CN_MODELS 对照(Hy4/Hy3/DS-V4.1-Flash
          1M ctx/GML-5.3 1M/DS-V4-Pro 1M high·xhigh/Kimi-K3.1-Pro…)
  qoder: 档位下拉实测(Auto 0.3x/极致 2.0x/快速 0.6x/经济 0.1x/Sonus
          8.0x/Cantus 4.0x/Qwen4-Max 0.4x)
  trae: Seed-Code(registry 单档; 无独立推理档位, efforts=[])
  codebuddy: Hy4Free(registry 单档; 无独立推理档位, efforts=[])

effort 语义(per-model): 请求的推理档必须 ∈ 该模型 efforts 才生效;
  否则取该模型 efforts 中最接近的一档(向下兜底)。
"""
from __future__ import annotations

# 推理档规范序(低→高, 用于"最接近档"兜底)
EFFORT_ORDER = ["none", "low", "medium", "high", "ultra", "max", "xhigh"]

# 豆包推理强度菜单(独立于模型, 五档对全部模型生效)
DOUBAO_EFFORTS = ["low", "medium", "high", "ultra", "max"]


def _m(mid: str, display: str, context: int, efforts=None,
       max_output: int | None = None, credits: str = "",
       free: bool = False, note: str = "") -> dict:
    return {"id": mid, "display": display, "context": context,
            "efforts": efforts or [], "max_output": max_output,
            "credits": credits, "free": free, "note": note}


# ---- 豆包(桌面版, 推理强度独立五档) ----
DOUBAO_MODELS = [
    _m("自动", "自动(小额免费)", 168000, DOUBAO_EFFORTS, credits="小额免费"),
    _m("豆包 2.1 Lite", "豆包 2.1 Lite", 256000, DOUBAO_EFFORTS,
       credits="限时优惠 0.01x", free=True),
    _m("豆包 2.1 Pro", "豆包 2.1 Pro", 256000, DOUBAO_EFFORTS, credits="0.65x"),
    _m("DeepSeek V4.1 Flash", "DeepSeek V4.1 Flash", 1000000, DOUBAO_EFFORTS,
       credits="限时优惠 0.01x", free=True),
    _m("GLM 5.4", "GLM 5.4", 1000000, DOUBAO_EFFORTS, credits="0.80x"),
    _m("Qwen 4 Max", "Qwen 4 Max", 1000000, DOUBAO_EFFORTS, credits="0.47x"),
    _m("Kimi K3.1 Pro", "Kimi K3.1 Pro", 1000000, DOUBAO_EFFORTS,
       credits="0.95x"),
    _m("Kimi K3.1 Pro 高速", "Kimi K3.1 Pro 高速", 1000000, DOUBAO_EFFORTS,
       credits="1.44x"),
    _m("Kimi K3", "Kimi K3", 256000, DOUBAO_EFFORTS, credits="1.45x"),
    _m("GLM 5.3", "GLM 5.3", 1000000, DOUBAO_EFFORTS, credits="0.90x"),
    _m("GLM 5.3 Flash", "GLM 5.3 Flash", 1000000, DOUBAO_EFFORTS,
       credits="0.08x"),
]

# ---- WorkBuddy(2026-12-05 实测完整清单: 下拉前三项=原生推理档位) ----
# 实测: 档位可切换(select_model('极致')→selected:极致1.00x ✓)
WORKBUDDY_TIERS = [
    _m("快速", "快速(自动选档)", 200000, ["low"], credits="0.15x"),
    _m("均衡", "均衡(自动选档)", 200000, ["medium"], credits="0.50x"),
    _m("极致", "极致(自动选档)", 200000, ["high", "ultra", "max"],
       credits="1.00x"),
]
WORKBUDDY_MODELS = [
    # —— 原生推理档位(模型下拉前三项, 实测可切换)——
    _m("快速", "快速档位", 200000, ["low"], credits="0.15x"),
    _m("均衡", "均衡档位", 200000, ["medium"], credits="0.50x"),
    _m("极致", "极致档位", 200000, ["high", "ultra", "max"], credits="1.00x"),
    # —— 具体模型(实测下拉 2026-12-05; efforts 为 magpie CN_MODELS 对照,
    #    GUI 驱动仅能按模型选, 无法传 per-model effort 参数) ——
    _m("Hy4", "Hy4", 192000, ["low", "high"], credits="0.29x"),
    _m("Hy4 flash", "Hy4 flash", 1000000, credits="限时免费 0.00x", free=True),
    _m("MiniMax-M4", "MiniMax-M4", 512000, credits="0.35x"),
    _m("DeepSeek-V4.1-Flash", "DeepSeek V4.1 Flash", 1000000,
       ["none", "low", "high", "max"], 128000, credits="0.11x(夜间折扣)"),
    _m("GLM-5.4", "GLM 5.4", 1000000, credits="0.69x(订阅优先)"),
    _m("GLM-5.3", "GLM 5.3", 1000000, ["low", "high", "max"],
       credits="0.69x(订阅优先)"),
    _m("GLM-5.3-Flash", "GLM 5.3 Flash", 1000000, ["low", "high", "max"],
       131072, credits="0.08x(订阅优先)"),
    _m("GLM-5.2", "GLM 5.2", 1000000, ["high", "xhigh"],
       credits="0.79x(夜间折扣)"),
    _m("Space-Bunny", "Space-Bunny", 200000, credits="0.08x"),
    _m("MiniMax-M3.1-Flash", "MiniMax M3.1 Flash", 512000, credits="0.08x"),
    _m("Kimi-K3.1-Pro", "Kimi K3.1 Pro", 1000000, ["low", "high", "xhigh"],
       credits="0.97x(订阅优先)"),
    _m("Kimi-K3", "Kimi K3", 256000, credits="1.62x"),
    _m("Kimi-K2.8-Preview", "Kimi K2.8 Preview", 256000,
       credits="0.77x(订阅优先)"),
    _m("DeepSeek-V4-Pro", "DeepSeek V4 Pro", 1000000,
       ["none", "high", "xhigh"], 128000, credits="0.51x(夜间折扣)"),
    _m("Step-5", "Step-5", 200000, credits="0.33x"),
    _m("Xiaomi-MiMo-V2.6-Pro", "Xiaomi MiMo V2.6 Pro", 200000,
       credits="0.13x"),
]

# ---- Qoder(2026-12-05 实测枚举: 模型选择器 10 项; 账号当前模型失效) ----
# 档位即强度: 选哪个模型=用哪档倍率。Auto 为默认路由档。
QODER_MODELS = [
    _m("Auto", "Auto", 200000, ["low", "medium", "high"], credits="0.3x"),
    _m("极致", "极致", 200000, ["high", "ultra"], credits="2.0x"),
    _m("快速", "快速", 200000, ["medium"], credits="0.6x"),
    _m("经济", "经济", 200000, ["low"], credits="0.1x"),
    _m("Sonus", "Sonus", 200000, ["high"], credits="8.0x"),
    _m("Cantus", "Cantus", 200000, ["medium", "high"], credits="4.0x"),
    _m("Qwen4-Max", "Qwen 4 Max", 200000, ["medium", "high"], credits="0.4x"),
    _m("Qwen3.8-Max", "Qwen 3.8 Max", 200000, ["medium", "high"],
       credits="0.2x"),
    _m("Qwen3.8-Flash", "Qwen 3.8 Flash", 200000, ["low", "medium"],
       credits="0.04x"),
    _m("DeepSeek-V4-Pro", "DeepSeek V4 Pro", 200000, ["medium", "high"],
       credits="0.5x"),
]

# ---- Trae / CodeBuddy(单档如实) ----
# 2026-12-05 复核: 两端均无独立推理档位控件(由模型自带思考), efforts 置空
# ——此前误标 low/medium/high 会让 UI 出假档位芯片、台账记"已应用"。
TRAE_MODELS = [
    _m("Seed-Code", "Seed-Code", 128000, [],
       note="单档如实: 无独立推理档位(模型自带思考)"),
]
CODEBUDDY_MODELS = [
    _m("Hy4Free", "Hy4 Free", 128000, [], free=True,
       note="单档如实: 无独立推理档位(模型自带思考)"),
]

CATALOGS = {
    "doubao": DOUBAO_MODELS,
    "workbuddy": WORKBUDDY_MODELS,
    "qoder": QODER_MODELS,
    "trae": TRAE_MODELS,
    "codebuddy": CODEBUDDY_MODELS,
    "doubaox": DOUBAO_MODELS,   # 同豆包桌面
}


def catalog_for(agent: str) -> list[dict]:
    """某执行体的模型目录(含元数据)。未知执行体返回空。"""
    return [dict(m) for m in CATALOGS.get((agent or "").lower(), [])]


def efforts_for(agent: str, model_id: str | None) -> list[str]:
    """某模型支持的推理档;豆包/WB 有独立档位机制时按实测返回。"""
    a = (agent or "").lower()
    if a == "doubao":
        return list(DOUBAO_EFFORTS)
    if a == "workbuddy":
        # WB 原生三档(实测可切换): 快速/均衡/极致 对应 low/medium/high+
        return ["low", "medium", "high"]
    if a == "qoder":
        return ["low", "medium", "high"]
    for m in CATALOGS.get(a, []):
        if m["id"] == (model_id or "") and m["efforts"]:
            return m["efforts"]
    return []


def resolve_effort(agent: str, model_id: str | None,
                   effort: str | None) -> str | None:
    """把请求的 effort 收敛为该模型支持的最近档(向下兜底)。
    豆包独立五档恒支持; 其他端 per-model efforts 过滤。
    返回 None = auto/不干预。"""
    if not effort:
        return None
    allowed = efforts_for(agent, model_id)
    if not allowed or effort in allowed:
        return effort
    e = effort.lower()
    order = [x for x in EFFORT_ORDER if x in allowed]
    if not order:
        return effort  # 目录未标 efforts 的执行体, 原样透传
    # 向下兜底: 取 ≤ 请求档的最强档
    below = [x for x in order if EFFORT_ORDER.index(x) <= EFFORT_ORDER.index(e)]
    return below[-1] if below else order[0]


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for agent in ("doubao", "workbuddy", "qoder", "trae", "codebuddy"):
        ms = catalog_for(agent)
        print(f"== {agent} ({len(ms)} 模型)")
        for m in ms[:4]:
            print(f"   {m['id']:<24} ctx={m['context']:<8} "
                  f"efforts={m['efforts'] or '—'} {m['credits']}")
    # effort 收敛示例
    print("\nresolve: qoder/经济档 模型 请求 high →",
          resolve_effort("qoder", "经济", "high"))
    print("resolve: doubao/Kimi K3 请求 high →",
          resolve_effort("doubao", "Kimi K3", "high"))
