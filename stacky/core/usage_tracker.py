"""usage_tracker.py - 轻量端侧记忆内核，供文件夹条目按近期习惯与当前时段排序。

每条路径只存「全局衰减分 + 4 个时段折叠分 + 最近时间戳」，不存原始事件日志、
不常驻线程或模型。全局按 7 天半衰、时段按 14 天半衰，纯函数现算。
独立小文件，不写进 config.json：配置迁移、热同步、旧进程覆写都不会影响它。
"""

import json
import os
import threading
import time

from stacky.paths import ROOT

_STORE = os.path.join(ROOT, ".usage_stats.json")
_LOCK = threading.RLock()
_cache = None
_LAUNCH_LISTENERS = []


def add_launch_listener(cb):
    """注册应用启动回调，用于即时触发文件夹重排与建议卡片刷新。"""
    if not callable(cb):
        return
    with _LOCK:
        if cb not in _LAUNCH_LISTENERS:
            _LAUNCH_LISTENERS.append(cb)


def remove_launch_listener(cb):
    with _LOCK:
        try:
            _LAUNCH_LISTENERS.remove(cb)
        except ValueError:
            pass

HALF_LIFE_SECONDS = 7 * 24 * 3600         # 全局习惯半衰期
SLOT_HALF_LIFE_SECONDS = 14 * 24 * 3600   # 时段习惯半衰期（近两周）
MIN_SCORE = 2.0                           # 价值门槛：低于此不置顶、也不猜
GLOBAL_WEIGHT = 0.4
SLOT_WEIGHT = 0.6
_PRUNE_BELOW = 0.01                       # 全部维度衰减到此以下就删除，文件不膨胀
_SLOT_COUNT = 4                           # 早晨 / 白天 / 晚上 / 深夜


def _load() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    with _LOCK:
        if _cache is not None:
            return _cache
        try:
            with open(_STORE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            _cache = data if isinstance(data, dict) else {}
        except Exception:
            _cache = {}
        return _cache


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path or "")))


def _decay(score: float, elapsed: float, half_life: float = HALF_LIFE_SECONDS) -> float:
    if elapsed <= 0:
        return score
    return score * (0.5 ** (elapsed / half_life))


def _slot_of(ts: float) -> int:
    h = time.localtime(ts).tm_hour
    if 5 <= h < 11:
        return 0
    if 11 <= h < 18:
        return 1
    if 18 <= h < 23:
        return 2
    return 3


def _migrate(entry: dict) -> float:
    """兼容早期只记 count / 没有时段桶的格式。"""
    raw = entry.get("score")
    if raw is None:
        raw = float(entry.get("count", 0))
        entry["score"] = raw
        entry.pop("count", None)
    slots = entry.get("slots")
    if not isinstance(slots, list) or len(slots) != _SLOT_COUNT:
        entry["slots"] = [0.0] * _SLOT_COUNT
    return float(raw)


def _current_values(entry: dict, now: float):
    """折叠视图现算：(全局衰减分, 4 个时段衰减分)。纯读，不写盘。"""
    score = _migrate(entry)
    age = max(0.0, now - float(entry.get("last", now)))
    g = _decay(score, age)
    s = [_decay(float(x), age, SLOT_HALF_LIFE_SECONDS) for x in entry["slots"]]
    return g, s


def _persist(data: dict):
    """原子写盘；失败不影响启动或建议本身。"""
    tmp = _STORE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, _STORE)
    except Exception:
        pass


def record_launch(path: str):
    """每次启动：全部维度先衰减，再给全局与当前时段各加 1；顺带清掉失效记录。"""
    if not path:
        return
    key = _key(path)
    data = _load()
    now = time.time()
    slot = _slot_of(now)
    with _LOCK:
        entry = data.get(key)
        if not isinstance(entry, dict):
            entry = {}
        g, slots = _current_values(entry, now)
        entry["score"] = g + 1.0
        slots[slot] += 1.0
        entry["slots"] = slots
        entry["last"] = now
        data[key] = entry

        for k, v in list(data.items()):
            if not isinstance(v, dict):
                del data[k]
                continue
            vg, vs = _current_values(v, now)
            if max(vg, max(vs)) < _PRUNE_BELOW:
                del data[k]

        _persist(data)
        listeners = list(_LAUNCH_LISTENERS)

    for cb in listeners:
        try:
            cb(path)
        except Exception:
            pass


def suggest_score(path: str, now: float = None) -> float:
    """场景加权分 = 全局习惯 × 0.4 + 当前时段习惯 × 0.6。

    数据不足时自然低于 MIN_SCORE，返回空建议，绝不装懂。
    """
    if not path:
        return 0.0
    entry = _load().get(_key(path))
    if not isinstance(entry, dict):
        return 0.0
    now = now or time.time()
    g, slots = _current_values(entry, now)
    return GLOBAL_WEIGHT * g + SLOT_WEIGHT * slots[_slot_of(now)]


def recommend(items, limit: int = 8, now: float = None,
              boost_categories=None, boost_weight: float = 0.35):
    """场景推荐：分数降序，同分沿用 config 里已按使用频率排好的顺序。

    boost_categories 可传入当前情境匹配的分类集合（如 {"开发设计"}），
    做轻度加权而不粗暴压过高频强习惯；排除「不再推荐」项，不编造应用。
    """
    now = now or time.time()
    data = _load()
    boost_set = set(boost_categories or ())
    rows = []
    for idx, item in enumerate(items or []):
        path = item.get("path", "")
        if not path:
            continue
        entry = data.get(_key(path))
        if isinstance(entry, dict) and entry.get("dismissed"):
            continue
        score = suggest_score(path, now)
        if boost_set and item.get("folder") in boost_set:
            score += float(boost_weight)
        rows.append((score, idx, item))
    rows.sort(key=lambda r: (-r[0], r[1]))
    return [item for _, _, item in rows[:limit]]


def dismiss_recommend(path: str):
    """用户明确「不再推荐」：在现有统计条目上打标记，不新增文件。"""
    if not path:
        return
    key = _key(path)
    data = _load()
    entry = data.get(key)
    if not isinstance(entry, dict):
        entry = {}
    entry["dismissed"] = True
    entry.setdefault("score", 0.0)
    entry.setdefault("slots", [0.0] * _SLOT_COUNT)
    entry.setdefault("last", time.time())
    data[key] = entry
    with _LOCK:
        _persist(data)


