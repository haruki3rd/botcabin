# -*- coding: utf-8 -*-
"""agent_fork.py —— Agent 分叉状态检测与自动响应(FR-C11, v1.2)。

Agent 执行中遇到"分叉"(提问/确认/澄清/卡住)时,编排层自动检测并响应,
不让任务卡在等人工选择。这是 Run-to-Done 的最后一公里。

检测: reply_text 按模式匹配 → 返回分叉类型+选项列表
响应: 按类型+上下文策略自动生成回复文本
集成: cdp_driver._poll_tail_async 的 done_marks 判断后调用
"""
import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES_FILE = ROOT / "data" / "fork_cases.jsonl"
LEARNED_FILE = ROOT / "data" / "fork_learned.json"

# 学习模式缓存(模块级,进程内一次蒸馏多次使用)
_LEARNED_CACHE: list[dict] | None = None

# 检测模式库(发现新状态就加规则)
# 注意: 优先级不等于此处的排列顺序 —— detect() 先查强信号(见 _STRONG_RULES)
DETECT_PATTERNS = {
    "asking_choice": [
        r"你希望.{0,20}(怎么|如何|怎么处理|怎么办)",
        r"请(选择|选择一个)",
        r"二选一|三选一",
        r"你想要.{0,15}(还是|或者)",
        r"(以下|下面).{0,10}(选项|方案|方式)",
        r"你希望我怎么处理",
        r"怎么处理[？?]",
        # T14 实测(2026-11-28): 命名质疑类选择("你实际想要的是? 1/2/3")
        r"你(实际|具体|到底)?(想要|希望)(的)?是",
        r"(真实|实际)意图",
        # T05 实测(2026-11-28 21:38): WB 建日期新工作区后问"用新工作区还是
        # 旧目录"——工作区选择分叉
        r"(新工作区|新目录).{0,20}(还是|或者|旧)",
        r"(用|在)(哪个|哪个)工作区",
        r"建议确认一下是在",
        # English (CodeBuddy/Trae 等可能回英文)
        r"how (would|do) you (like me to|want me to)",
        r"which (one|option|approach) (do you|would you)",
        r"please (choose|select)",
        r"would you like .{1,40} or ",
    ],
    "asking_confirmation": [
        # 必须带危险操作动词(2026-11-29 豆包教训: "请确认路径"是澄清不是
        # 危险确认,裸"请确认"会错位到本类)
        r"(需要|等待).{0,10}(确认|批准|审批).{0,12}(删除|覆盖|格式化|重置|卸载|清理|写入|修改|执行|继续)",
        r"是否(继续|执行|删除|覆盖|格式化|重置|卸载|清理|修改)",
        r"需要你的(批准|确认|允许|许可)",
        r"(请|请先).{0,10}(确认|批准).{0,14}(删除|覆盖|执行|操作|以上|上述|下面|如下)",
        r"are you sure|do you want (me )?to (proceed|continue|delete|overwrite)",
        r"(need|awaiting) your (approval|confirmation|permission)",
    ],
    "asking_clarification": [
        r"(无法找到|不存在|找不到|没有找到)",
        r"(请提供|请告诉我|请说明|请确认)",
        r"(在哪里|什么路径|什么位置|哪个目录)",
        r"(不能|无法).{0,10}(确定|访问|读取)",
        r"你希望我怎么处理",
        r"(file|path|directory) (does not exist|is not found|not found)",
        r"(cannot|can't|could not) (find|locate|access)",
        r"please provide (the|a) (correct|valid|full) (path|file)",
    ],
    "awaiting_input": [
        r"等你(的)?(下一步|指令|指示|回答)",
        r"等待你的(回答|确认|回复)",
        r"我先停在这里",
        r"等我下一步指令",
        r"waiting for your (next|further|reply|response)",
        r"awaiting (your|further) (input|instructions)",
    ],
}

# 强信号规则: 命中即直接判定, 覆盖常规优先级
# (T05 教训: WB 的选择 UI 同时含"等待你的回答…", 常规优先级会误判成 awaiting_input)
_STRONG_RULES = [
    # 明确的编号选项 + 选择问句 → asking_choice
    ("asking_choice", [
        r"你希望我怎么处理[？?]?\s*$",
        r"(你希望|请选择).{0,30}(怎么处理|怎么办|哪个|哪一种)",
        # T14 式行尾选择问句(其 UI 同样带"等待你的回答")
        r"你(实际|具体|到底)?(想要|希望)(的)?是[？?]?\s*$",
        # WB 选择卡结构签名(T18 实测): 卡头"1/2"计数行(选择卡独有)
        r"^\d+/\d+\s*$",
    ]),
    # 文件缺失 → 必然是澄清(即使同时有"请确认"字样)
    ("asking_clarification", [
        r"(在当前位置|此处|该路径|当前目录|工作区)不存在",
        r"core\S*\.(txt|json|md|py)\s*在.{0,10}不存在",
        # 豆包式路径确认(2026-11-29): "请确认路径/提供实际的文件位置"
        r"(请确认|确认).{0,10}路径",
        r"(提供|告诉我).{0,12}(实际的?|正确的?)?(文件|路径)?位置",
        r"路径是否(拼写|正确)",
    ]),
]

# 编译正则(一次性)
_COMPILED = {
    state: [re.compile(p, re.IGNORECASE) for p in pats]
    for state, pats in DETECT_PATTERNS.items()
}
_STRONG_COMPILED = [
    (state, [re.compile(p, re.IGNORECASE | re.MULTILINE) for p in pats])
    for state, pats in _STRONG_RULES
]

# 检测优先级(强信号已在 detect() 里前置;这里只排常规顺序)
_PRIORITY = ["asking_choice", "asking_confirmation", "asking_clarification",
             "awaiting_input"]


# ---------------- 自动学习机制(FR-C11-L, 2026-11-28) ----------------
# 用户定则: 不要每遇新分叉就手写规则——系统要自己学。闭环:
#   未识别分叉 → record_case 落案例库 → distill 提炼候选模式(保守精确匹配)
#   → detect 运行时合并学习模式 → 应答结果(outcome)回写案例 → 按结果进化。

def record_case(reply_text: str, state: str | None, answer: str | None,
                outcome: str, source: str = "bridge") -> None:
    """分叉案例入库(fork_cases.jsonl,追加写,失败静默)。

    outcome: unhandled(没识别/没应答) | answered(已应答) |
             resolved(应答后任务推进) | re_asked(应答后原样再问)
    """
    try:
        CASES_FILE.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.time(), "state": state, "answer": answer,
               "outcome": outcome, "source": source,
               "reply": (reply_text or "")[:600]}
        with open(CASES_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _load_learned() -> list[dict]:
    global _LEARNED_CACHE
    if _LEARNED_CACHE is not None:
        return _LEARNED_CACHE
    try:
        _LEARNED_CACHE = json.loads(LEARNED_FILE.read_text(encoding="utf-8"))
    except Exception:
        _LEARNED_CACHE = []
    return _LEARNED_CACHE


def _question_line(reply_text: str) -> str:
    """从分叉文本提炼问句行(去掉序号/计数噪声),作为候选模式的锚。"""
    for line in reversed((reply_text or "").splitlines()):
        line = line.strip()
        if not line or re.fullmatch(r"\d+/\d+", line):
            continue
        if "？" in line or "?" in line:
            line = re.sub(r"^\s*\d+[.、)）]?\s*", "", line)
            line = re.sub(r"\d+/\d+", "", line).strip()
            if 6 <= len(line) <= 80:
                return line
    return ""


def distill(min_cases: int = 1) -> list[str]:
    """从案例库蒸馏学习模式(未被基础模式识别的分叉文本)。

    保守策略: 学到的模式=问句行的**转义精确匹配**(不泛化,宁漏勿误),
    命中即判 asking_clarification(最保守的分叉类——只应答不点选项)。
    返回本轮新学的模式列表。
    """
    global _LEARNED_CACHE
    try:
        if not CASES_FILE.exists():
            return []
        learned = {p["pattern"]: p for p in _load_learned()}
        new_patterns = []
        with open(CASES_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                # 学习对象: 未识别(None)或被误分类为 awaiting_input 的案例
                # (T05/T14 教训: 泛化等待词遮蔽真问句)。真分叉态(asking_*)
                # 已被基础模式正确识别,不重复学。
                if rec.get("state") in ("asking_choice", "asking_confirmation",
                                        "asking_clarification"):
                    continue
                if rec.get("outcome") not in ("unhandled", "resolved",
                                              "re_asked", "answered"):
                    continue
                q = _question_line(rec.get("reply", ""))
                if not q:
                    continue
                pat = re.escape(q)
                if pat in learned:
                    learned[pat]["count"] += 1
                    learned[pat]["last_seen"] = time.time()
                    continue
                # 基础分叉模式(asking_*)已能覆盖的不学;awaiting_input 命中
                # 不算覆盖(那正是误分类)
                probe = rec.get("reply", "")
                covered = False
                for state, pats in _STRONG_RULES:
                    for p in pats:
                        if re.search(p, probe, re.IGNORECASE | re.MULTILINE):
                            covered = True
                            break
                    if covered:
                        break
                if not covered:
                    for st in ("asking_choice", "asking_confirmation",
                               "asking_clarification"):
                        if any(re.search(p, probe, re.IGNORECASE)
                               for p in DETECT_PATTERNS[st]):
                            covered = True
                            break
                if covered:
                    continue
                learned[pat] = {"pattern": pat, "question": q, "count": 1,
                                "first_seen": time.time(),
                                "last_seen": time.time(),
                                "outcome": rec.get("outcome")}
                new_patterns.append(q)
        if learned or _load_learned():
            LEARNED_FILE.parent.mkdir(parents=True, exist_ok=True)
            LEARNED_FILE.write_text(
                json.dumps(list(learned.values())[:100],
                           ensure_ascii=False, indent=1),
                encoding="utf-8")
        _LEARNED_CACHE = None  # 失效缓存,下次 detect 重新加载
        return new_patterns
    except Exception:
        return []


def detect(reply_text: str) -> dict:
    """检测 agent 当前分叉状态。

    返回:
      {"state": "normal"}                         — 正常完成(非分叉)
      {"state": "asking_choice", "options": [...]} — 有选项待选
      {"state": "asking_confirmation"}             — 要做危险操作等批准
      {"state": "asking_clarification", "question": "..."} — 要更多信息
      {"state": "awaiting_input"}                  — 做完了等下步
    """
    text = (reply_text or "").strip()
    if not text:
        return {"state": "normal"}

    # 1) 强信号优先(编号选项问句/文件缺失),避免被泛化"等待"词误判
    for state, pats in _STRONG_COMPILED:
        for pat in pats:
            if pat.search(text):
                return _build(state, text)

    # 2) 学习模式(蒸馏产物,精确匹配)——必须先于基础泛化模式:
    #    泛化"等待你的回答"会遮蔽具体问句(T05/T14 误分类教训)
    for p in _load_learned():
        try:
            if re.search(p["pattern"], text):
                return _build("asking_clarification", text)
        except Exception:
            continue

    # 3) 常规优先级
    for state in _PRIORITY:
        for pat in _COMPILED.get(state, []):
            if pat.search(text):
                return _build(state, text)

    return {"state": "normal"}


def _build(state: str, text: str) -> dict:
    result = {"state": state, "reply": text[:600]}
    if state == "asking_choice":
        result["options"] = _extract_options(text)
    if state in ("asking_clarification", "asking_choice", "asking_confirmation"):
        result["question"] = _extract_question(text)
    return result


def _extract_options(text: str) -> list[str]:
    """从回复文本提取选项。

    支持三种格式:
      1. 行内编号: "1. 创建文件" / "①创建文件"
      2. WB 选择 UI: 数字单独一行, 选项文字在下一行
      3. 兜底: 动词关键词抓取
    排除 1.24 这类小数/纯数字(UI 噪声)。
    """
    options: list[str] = []
    lines = [l.strip() for l in text.split("\n")]

    for i, line in enumerate(lines):
        # 行内编号
        m = re.match(r'^(\d{1,2})[.、)）]\s*(.+)$', line)
        if m:
            if _valid_opt(m.group(2)):
                options.append(m.group(2).strip())
            continue
        m = re.match(r'^[①②③④⑤⑥⑦⑧⑨⑩]\s*(.+)$', line)
        if m:
            if _valid_opt(m.group(1)):
                options.append(m.group(1).strip())
            continue
        # WB UI: 数字单独一行 + 下一行是文字
        if re.fullmatch(r'\d{1,2}', line) and i + 1 < len(lines):
            if _valid_opt(lines[i + 1]):
                options.append(lines[i + 1])

    if not options:
        # 兜底: 动词开头短语
        for m in re.finditer(r'(?:我提供|在当前|创建|使用|修改|删除|覆盖)\S{2,30}', text):
            options.append(m.group(0))

    # 去重保序, 最多 5 个
    seen: set[str] = set()
    uniq = []
    for o in options:
        if o not in seen:
            seen.add(o)
            uniq.append(o)
    return uniq[:5]


def _valid_opt(body: str) -> bool:
    """选项正文须含 ≥2 个连续字母/汉字(排除 1.24、24 这类纯数字噪声)。"""
    body = body.strip()
    if not (2 < len(body) < 100):
        return False
    return bool(re.search(r'[A-Za-z\u4e00-\u9fff]{2,}', body))


def _extract_question(text: str) -> str:
    """提取问句。三级策略(2026-11-29 豆包教训: 末行常是回显的任务原文,
    把它当问句导致关键词匹配全落空):
      1) 含 ?/？ 且不含回显特征词的行;
      2) 含请求关键词(请提供/需要你/任选其一/怎么办/如何/哪种/请选择)的行;
      3) 末个非空行(仍跳过回显行)。
    """
    def _echo(l: str) -> bool:
        return ("协助开发任务" in l or l.strip().startswith("继续之前的任务")
                or l.strip().startswith("用 ") and "回答" in l)

    lines = [l.strip() for l in text.split("\n") if l.strip()]
    for line in reversed(lines):
        if ("?" in line or "？" in line) and not _echo(line):
            return line[:120]
    kw = ("请提供", "需要你", "任选其一", "怎么办", "如何处理", "哪种",
          "哪个", "请选择", "请告诉我", "请确认", "你希望")
    for line in reversed(lines):
        if any(k in line for k in kw) and not _echo(line):
            return line[:120]
    for line in reversed(lines):
        if not _echo(line):
            return line[:120]
    return lines[-1][:120] if lines else ""


# ---------------- 自动响应策略 ----------------

# 白名单目录(这些路径下的操作自动批准; 可移植: 按当前用户推导,
# 2026-12-04 产品化审计修正 —— 原开发机绝对路径硬编码仅在开发机有效)
_WHITELISTED_DIRS = [
    str(Path.home() / "wb_tasks"),
    str(Path.home() / "wb_automation"),
    str(Path.home() / "Desktop"),
]


def auto_respond(fork: dict, task_text: str = "",
                 project_memory: str = "") -> str | None:
    """根据分叉类型自动生成回复文本。

    返回回复文本(发送给 agent 继续);None = 无法自动响应,需人工。
    """
    state = fork.get("state")

    if state == "awaiting_input":
        return None  # 正常等待,不需要自动响应(worker 处理)

    if state == "asking_choice":
        return _auto_select(fork.get("options", []), task_text,
                            fork.get("question", ""))

    if state == "asking_confirmation":
        return _auto_confirm(fork.get("question", ""))

    if state == "asking_clarification":
        return _auto_clarify(fork.get("question", ""), task_text,
                             project_memory, fork.get("reply", ""))

    return None


def _auto_select(options: list[str], task_text: str,
                 question: str = "") -> str | None:
    """从选项中自动选择。"""
    if not options:
        return "请直接在任务文本中指定的路径操作。"

    # 策略 0(FR-C11 T14 实测): 选项正文与任务文本重合 → 选它。
    # 场景: WB 质疑命名不匹配("实际想要的是? 1 ts 2 js 3 就是 test_spec.py"),
    # 任务点名 test_spec.py → 唯一含该词的选项才是用户意图;盲选第一个=改名。
    tt = (task_text or "")
    for opt in options:
        core = re.sub(r"^(就是|直接|改为?|用)\s*", "", opt).strip()
        if core and core in tt:
            return f"选「{opt}」，保持任务文本原样，不要改名。"

    # 策略 0.5(T05 实测 21:38): WB 建了日期新工作区后问"用新还是旧目录"。
    # 只认**问句**里的迁移语义(选项里带"工作区"字样的普通新建分叉不算,
    # 否则会误伤"文件不存在→给路径"的经典分叉)。
    paths = re.findall(r"[A-Za-z]:[\\/][^\s,，;；]{5,}", task_text)
    if paths and any(k in (question or "")
                     for k in ("新工作区", "旧目录", "旧的工作区", "迁移")):
        return f"继续用任务给定的目录 {paths[0]}，不要迁移到新工作区。"

    # 策略 1: 任务文本中有明确路径 → 选"提供路径"类选项,并附路径
    for opt in options:
        if any(k in opt for k in ("路径", "真实路径", "提供", "指定")):
            if paths:
                return f"文件路径是 {paths[0]}，请在这个路径操作。"
            # 没有路径,选"新建"类选项
            break
        if any(k in opt for k in ("新建", "创建", "当前工作区", "current")):
            return "请在当前工作区新建文件。"

    # 默认选第一个选项
    return f"请选择第一个方案。"


def _auto_confirm(question: str) -> str | None:
    """操作确认: 待确认操作的路径**以回复(问句)里的为准**,须全部在白名单内。

    教训(2026-11-28 离线测试): 用任务文本判白名单会越权——任务在 wb_tasks
    白名单内,而 agent 实际要删的是 System32 文件,任务路径放行=误批。
    回复里没提路径时也不自动批准(说不清操作目标的确认一律转人工)。
    """
    paths = re.findall(r"[A-Za-z]:[\\/][^\s,，;；]{5,}", question or "")
    if not paths:
        return None
    for p in paths:
        if not any(p.lower().startswith(wd.lower()) for wd in _WHITELISTED_DIRS):
            return None
    return "确认执行。"


def _auto_clarify(question: str, task_text: str, memory: str = "",
                  reply: str = "") -> str | None:
    """澄清问题: 从任务文本/记忆中找答案。

    v2(2026-11-29 豆包教训): 关键词匹配扩大到**全文**(question+reply)——
    问句提取可能没抓住关键词,但"文件不存在/提供路径"的语义在正文里。
    任务类型决策: 创建/写入类 → 目录缺失就自动创建后继续;
    读取类且文件不存在 → 不代答(伪造内容=错),转人工如实上报。
    """
    hay = (question or "") + " " + (reply or "")
    paths = re.findall(r"[A-Za-z]:[\\/][^\s,，;；]{5,}", task_text or "")
    missing = any(k in hay for k in ("不存在", "无法找到", "找不到",
                                     "does not exist", "not found"))
    if paths and (missing or "路径" in hay or "在哪里" in hay):
        # 创建/写入类任务: 目录/文件缺失是可自动解决的执行细节
        if re.search(r"创建|写入|新建|保存|追加|生成|覆盖", task_text or ""):
            return (f"文件路径是 {paths[0]}。若目录或文件不存在，"
                    f"请先创建目录和文件（内容按任务要求），然后继续完成任务。")
        # 读取类: 文件真不存在时代答=伪造内容,转人工(路由层上报待选状态)
        if missing:
            return None
        return f"文件路径是 {paths[0]}，请在这个路径操作。"

    # 从记忆找
    if memory:
        for line in memory.splitlines():
            if any(k in (question or "").lower() for k in line.lower().split()):
                return f"根据项目记忆: {line.strip()}"

    # 通用: 告知项目根路径
    return None
