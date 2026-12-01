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


_DOC_EXTS = {
    ".txt", ".md", ".log", ".ini", ".cfg", ".json", ".yaml", ".yml", ".xml",
    ".csv", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".png", ".jpg", ".jpeg", ".webp",
    ".gif", ".bmp", ".mp3", ".wav", ".flac", ".mp4", ".mkv", ".avi",
}

_NOISE_APP_KEYWORDS = (
    "uninstall", "uninst", "hibit uninstaller", "geek uninstaller",
    "mchose hub", "akko cloud", "akko hub", "vxe hub", "atk hub",
)

_LEISURE_FOLDER_KEYWORDS = ("游戏", "影音", "娱乐", "音乐", "视频", "加速", "game", "media")
_LEISURE_APP_KEYWORDS = (
    "steam", "wegame", "epic", "battle.net", "origin", "ea app", "ubisoft",
    "counter-strike", "cs2", "csgo", "valorant", "league of legends", "genshin",
    "yuanshen", "starrail", "minecraft", "mumu", "bluestacks",
    "qqmusic", "qq音乐", "cloudmusic", "网易云音乐", "spotify", "kugou", "kuwo",
    "bilibili", "哔哩哔哩", "potplayer", "vlc", "iqiyi", "youku", "douyin", "抖音",
)

_LNK_TARGET_CACHE = {}


def _resolve_lnk_target(path: str) -> str:
    """轻量解析 .lnk 快捷方式指向的真实目标路径（带进程内缓存），用于跨快捷方式去重。"""
    low = (path or "").lower()
    if not low.endswith(".lnk"):
        return ""
    if low in _LNK_TARGET_CACHE:
        return _LNK_TARGET_CACHE[low]
    target = ""
    if os.name == "nt" and os.path.isfile(path):
        try:
            with open(path, "rb") as fh:
                raw = fh.read(4096)
            # 轻量二进制扫描本地 exe 路径，避免在任意线程初始化 COM
            import re
            m = re.search(rb"[A-Za-z]:\\[^\x00\r\n\"<>|*?]+?\.exe", raw, re.IGNORECASE)
            if m:
                target = m.group(0).decode("ascii", errors="ignore").strip().lower()
        except Exception:
            target = ""
    _LNK_TARGET_CACHE[low] = target
    return target


def _is_recommendable_app(item: dict) -> bool:
    """过滤散落文档（.txt/.pdf 等）与一次性卸载/驱动工具，只推荐真正的应用与游戏。"""
    path = str(item.get("path") or "").strip()
    if not path:
        return False
    name = str(item.get("name") or os.path.basename(path)).strip().lower()
    ext = os.path.splitext(path)[1].lower()
    if ext in _DOC_EXTS:
        return False
    if any(k in name for k in _NOISE_APP_KEYWORDS):
        return False
    return True


def _dedupe_key(item: dict) -> str:
    """将指向同一主程序的多个快捷方式（如 Chrome 与 Google Chrome）归并去重。"""
    path = str(item.get("path") or "")
    target = _resolve_lnk_target(path)
    if target:
        return "exe:" + os.path.normcase(os.path.normpath(target))
    name = str(item.get("name") or os.path.splitext(os.path.basename(path))[0]).strip().lower()
    if name in ("chrome", "google chrome"):
        return "app:google chrome"
    if name in ("edge", "microsoft edge"):
        return "app:microsoft edge"
    return "path:" + _key(path)


def _scene_group(item: dict) -> int:
    """场景分组：0 = 办公 / 效率 / 通讯 / 浏览器 / 开发（前排）；1 = 影音 / 消遣 / 游戏（后排）。"""
    folder = str(item.get("folder") or "").lower()
    name = str(item.get("name") or "").lower()
    path = str(item.get("path") or "").lower()
    target = _resolve_lnk_target(path)
    hay = f"{name} {os.path.basename(path)} {os.path.basename(target)}"
    if any(k in folder for k in _LEISURE_FOLDER_KEYWORDS):
        return 1
    if any(k in hay for k in _LEISURE_APP_KEYWORDS):
        return 1
    return 0


def weekly_score(path: str, now: float = None) -> float:
    """近 7 天稳定全局习惯分（按 7 天半衰，不受单小时时段波动剧烈跳变）。"""
    if not path:
        return 0.0
    entry = _load().get(_key(path))
    if not isinstance(entry, dict):
        return 0.0
    now = now or time.time()
    g, _ = _current_values(entry, now)
    return g


def recommend_weekly(items, limit: int = 8, now: float = None):
    """近 7 天稳定分层推荐：
    1. 过滤一次性散落文档与卸载工具，排除「不再推荐」项；
    2. 跨快捷方式去重（同一软件只留一个入口，分值合并）；
    3. 选出近 7 天最高频的 Top N 应用，按「前排办公/效率 → 后排影音/消遣/游戏」稳定排布。
    """
    now = now or time.time()
    data = _load()
    merged = {}
    for idx, item in enumerate(items or []):
        if not _is_recommendable_app(item):
            continue
        path = item.get("path", "")
        entry = data.get(_key(path))
        if isinstance(entry, dict) and entry.get("dismissed"):
            continue
        sc = weekly_score(path, now)
        dk = _dedupe_key(item)
        prev = merged.get(dk)
        if prev is None:
            merged[dk] = [sc, idx, item]
        else:
            prev[0] += sc
            if sc > weekly_score(prev[2].get("path", ""), now):
                prev[2] = item

    ranked = sorted(merged.values(), key=lambda r: (-r[0], r[1]))
    top = ranked[:limit]
    # 稳定分层：前排办公/效率/通讯，后排影音/消遣/游戏；组内按本周频率降序
    top.sort(key=lambda r: (_scene_group(r[2]), -r[0], r[1]))
    return [r[2] for r in top]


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


