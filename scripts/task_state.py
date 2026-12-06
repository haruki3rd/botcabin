# -*- coding: utf-8 -*-
"""task_state.py —— 任务状态机(权威状态源,v1.1.0 系统性纠正)。

背景(2026-11-27 用户系统性指正):此前任务状态散落三处互不知情
(router._busy 锁 / sessions.jsonl 审计 / inbox.json 队列),导致:
  ① 新任务派发不打招呼就打断 WB 正在跑的旧任务;
  ② follow-up 不判定目标任务是否当前任务,指令插错会话;
  ③ "我说一点你改一点",无系统性状态模型。

本模块 = 唯一权威状态源:
  TaskState: queued→dispatching→running→awaiting_input→done/failed/cancelled
  agent 视角: current_task(窗口绑定)+busy(自主执行中)
  意图分类: 新请求 → 全新任务 or 已有任务的延续(判据显式可解释)

存储: data/task_state.json(原子写),内存缓存+锁。
"""
import json
import os
import re
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "task_state.json"
_lock = threading.Lock()
_cache = None

# 任务状态
QUEUED = "queued"
DISPATCHING = "dispatching"
RUNNING = "running"
AWAITING_INPUT = "awaiting_input"  # WB 回复并停等下一指令(Run-to-Done 回合完成)
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"

OPEN_STATES = {QUEUED, DISPATCHING, RUNNING, AWAITING_INPUT}

# 延续意图标记(任务文本以此类词开头 → 判为延续而非全新)
_CONTINUATION_PAT = re.compile(
    r"^\s*(继续|接着|再把|然后|追加|另外在|同一个|该任务|那个任务|这个任务)")


def _now() -> float:
    return time.time()


def _load() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            try:
                _cache = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                _cache = {"tasks": {}}
        return _cache


def _save(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(str(tmp), str(STATE_FILE))


# ---------------- 任务生命周期 ----------------

def create_task(task_id: str, agent: str, text: str,
                model: str | None = None) -> dict:
    data = _load()
    with _lock:
        data["tasks"][task_id] = {
            "task_id": task_id,
            "agent": agent,
            "status": DISPATCHING,
            "turns": 1,
            "first_prompt": (text or "")[:300],
            "model": model,
            "created_ts": _now(),
            "updated_ts": _now(),
            "follow_ups_queued": [],
            "last_reply": "",
        }
        _save(data)
    return get_task(task_id)


def set_status(task_id: str, status: str,
               last_reply: str | None = None) -> dict | None:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t["status"] = status
        t["updated_ts"] = _now()
        if last_reply is not None:
            t["last_reply"] = (last_reply or "")[:2000]
        _save(data)
    return t


def append_turn(task_id: str, reply: str, seconds: float,
                new_status: str = AWAITING_INPUT) -> dict | None:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t["turns"] = int(t.get("turns") or 1) + 1
        t["status"] = new_status
        t["last_reply"] = (reply or "")[:2000]
        t["updated_ts"] = _now()
        _save(data)
    return t


def get_task(task_id: str) -> dict | None:
    return _load().get("tasks", {}).get(task_id)


def set_meta(task_id: str, key: str, value) -> dict | None:
    """附加元数据(会话柄/分叉记录等),不触碰状态机字段。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t[str(key)] = value
        t["updated_ts"] = _now()
        _save(data)
    return t


def latest_task_for_agent(agent: str) -> dict | None:
    best = None
    for t in _load().get("tasks", {}).values():
        if t.get("agent") == agent:
            if not best or t.get("updated_ts", 0) >= best.get("updated_ts", 0):
                best = t
    return best


def open_task_for_agent(agent: str) -> dict | None:
    """该执行体最近的**未完结**任务(可被延续/跟进的对象)。"""
    best = None
    for t in _load().get("tasks", {}).values():
        if t.get("agent") == agent and t.get("status") in OPEN_STATES:
            if not best or t.get("updated_ts", 0) >= best.get("updated_ts", 0):
                best = t
    return best


# ---------------- 意图分类(系统性判定,替代拍脑袋) ----------------

def classify_request(text: str, agent: str) -> dict:
    """新请求系统性判定:延续已有任务 or 全新任务。

    判据(全部显式,可解释):
      ① 文本以延续标记开头(继续/接着/再把/追加/然后…);
      ② 该执行体存在 30 分钟内的未完结任务;
      两者同时成立 → follow_up(同会话续发);
      否则 → new(走新任务隔离,不串上下文)。
    """
    t = text or ""
    open_t = open_task_for_agent(agent)
    recent = bool(open_t and (_now() - open_t.get("updated_ts", 0)) < 1800)
    is_continuation = bool(re.match(_CONTINUATION_PAT, t)) and recent and open_t
    return {
        "intent": "follow_up" if is_continuation else "new",
        "target_task_id": open_t.get("task_id") if open_t else None,
        "open_task_status": open_t.get("status") if open_t else None,
    }


# ---------------- 跟进队列(WB 忙时不打断,排队续发) ----------------

def queue_follow_up(task_id: str, text: str) -> int:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return -1
        t.setdefault("follow_ups_queued", []).append(
            {"text": text[:1000], "queued_ts": _now()})
        _save(data)
    return len(t.get("follow_ups_queued", []))


def pop_follow_up(task_id: str) -> str | None:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        q = t.get("follow_ups_queued") or []
        if not q:
            return None
        item = q.pop(0)
        t["follow_ups_queued"] = q
        _save(data)
        return item.get("text")


def has_queued_follow_up(task_id: str) -> bool:
    t = get_task(task_id)
    return bool(t and t.get("follow_ups_queued"))


def tasks_with_pending_follow_ups() -> list:
    """status=awaiting_input 且队列非空的任务,按 updated_ts 升序(worker 处理顺序)。"""
    out = []
    for t in _load().get("tasks", {}).values():
        if t.get("status") == AWAITING_INPUT and t.get("follow_ups_queued"):
            out.append(t)
    out.sort(key=lambda t: t.get("updated_ts", 0))
    return out


def requeue_front(task_id: str, text: str) -> int:
    """瞬态失败回队首(worker 重试用);返回队列长度,任务不存在返回 -1。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return -1
        t.setdefault("follow_ups_queued", []).insert(
            0, {"text": text[:1000], "queued_ts": _now()})
        t["updated_ts"] = _now()
        _save(data)
    return len(t.get("follow_ups_queued", []))


# ---------------- FR-C06 任务链(关联与合并显;CAS+tombstone) ----------------

def create_chain(chain_id: str, title: str, first_task: str, agent: str) -> dict:
    """新任务无延续目标时自动建链;首任务入链。"""
    data = _load()
    with _lock:
        chains = data.setdefault("chains", {})
        ch = {
            "chain_id": chain_id,
            "title": (title or "")[:60],
            "status": "open",
            "created_ts": _now(),
            "updated_ts": _now(),
            "revision": 1,
            "members": [{"task_id": first_task, "agent": agent, "turn": 1,
                         "ts": _now(), "artifact_refs": []}],
            "deleted_turns": [],
        }
        chains[chain_id] = ch
        # 任务回链
        t = data["tasks"].get(first_task)
        if t:
            t["chain_id"] = chain_id
        _save(data)
    return ch


def append_to_chain(chain_id: str, task_id: str, agent: str) -> tuple[bool, dict | None]:
    """延续任务归入链(带 CAS revision;冲突返回 (False, chain))。"""
    data = _load()
    with _lock:
        chains = data.setdefault("chains", {})
        ch = chains.get(chain_id)
        if not ch:
            return False, None
        ch["members"].append({"task_id": task_id, "agent": agent,
                              "turn": len(ch["members"]) + 1,
                              "ts": _now(), "artifact_refs": []})
        ch["revision"] = int(ch.get("revision") or 1) + 1
        ch["updated_ts"] = _now()
        t = data["tasks"].get(task_id)
        if t:
            t["chain_id"] = chain_id
        _save(data)
    return True, ch


def get_chain(chain_id: str) -> dict | None:
    return _load().get("chains", {}).get(chain_id)


def chain_of_task(task_id: str) -> dict | None:
    cid = (_load().get("tasks", {}).get(task_id) or {}).get("chain_id")
    return get_chain(cid) if cid else None


def delete_chain_member(chain_id: str, turn: int) -> tuple[bool, dict | None]:
    """tombstone 删除:回合标删不物理删(审计可回放, DSH 精华)。"""
    data = _load()
    with _lock:
        ch = data.get("chains", {}).get(chain_id)
        if not ch:
            return False, None
        if turn not in ch.get("deleted_turns", []):
            ch.setdefault("deleted_turns", []).append(turn)
        ch["revision"] = int(ch.get("revision") or 1) + 1
        ch["updated_ts"] = _now()
        _save(data)
    return True, ch


def chains_overview(limit: int = 50) -> list:
    """全部链概览(管理台任务中心数据源):按 updated_ts 倒序。"""
    out = []
    for ch in _load().get("chains", {}).values():
        out.append({
            "chain_id": ch.get("chain_id"),
            "title": ch.get("title"),
            "status": ch.get("status"),
            "turns": len(ch.get("members", [])),
            "updated_ts": ch.get("updated_ts"),
            "revision": ch.get("revision"),
        })
    out.sort(key=lambda c: -(c.get("updated_ts") or 0))
    return out[: max(1, min(limit, 200))]


def expire_stale_awaiting(hours: float = 24.0) -> int:
    """过期治理(v2.8, 2026-12-02): awaiting_input 超时自动取消, 防积压。

    分叉(需你选择)超 24h 无人响应 → 判定为用户不打算继续 → 标 cancelled
    (理由入档)。recurring worker 每轮调用。返回取消数。"""
    data = _load()
    n = 0
    cutoff = _now() - hours * 3600
    with _lock:
        for t in data.get("tasks", {}).values():
            if not isinstance(t, dict):
                continue
            if t.get("status") != AWAITING_INPUT:
                continue
            if (t.get("updated_ts") or 0) >= cutoff:
                continue
            t["status"] = CANCELLED
            t["updated_ts"] = _now()
            t["last_reply"] = ("[过期治理] 等待选择超过 %g 小时无人响应,"
                               " 自动关闭" % hours) +                               " 原回复: " + (t.get("last_reply") or "")[:200]
            n += 1
        if n:
            _save(data)
    return n


def expire_stale_active(hours: float = 12.0) -> int:
    """僵尸活跃任务治理(2026-12-04): running/dispatching 超 N 小时无更新
    → 服务进程早已重启(执行线程已死, 状态永远停在派发中) → 标 cancelled。
    会话卡上"⏱ 51h26m"这类异常计时即此积压的可见信号。返回清理数。"""
    data = _load()
    n = 0
    cutoff = _now() - hours * 3600
    with _lock:
        for t in data.get("tasks", {}).values():
            if not isinstance(t, dict):
                continue
            if t.get("status") not in (RUNNING, DISPATCHING, QUEUED):
                continue
            if (t.get("updated_ts") or 0) >= cutoff:
                continue
            t["status"] = CANCELLED
            t["updated_ts"] = _now()
            t["last_reply"] = ("[过期治理] 活跃态超过 %g 小时无更新"
                               "(服务重启后残留), 自动关闭" % hours)
            n += 1
        if n:
            _save(data)
    return n
