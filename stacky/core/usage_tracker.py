"""usage_tracker.py - 轻量端侧记忆内核，供文件夹条目按近期习惯与当前时段排序。

每条路径只存「全局衰减分 + 4 个时段折叠分 + 最近时间戳」，不存原始事件日志、
不常驻线程或模型。全局按 7 天半衰、时段按 14 天半衰，纯函数现算。
独立小文件，不写进 config.json：配置迁移、热同步、旧进程覆写都不会影响它。
"""

import json
import os
import re
import struct
import sys
import tempfile
import threading
import time
from typing import Dict, List, Optional, Tuple

from stacky.paths import ROOT, get_user_data_dir

_DEFAULT_STORE = os.path.join(get_user_data_dir(), ".usage_stats.json")
_STORE = _DEFAULT_STORE
_LOCK = threading.RLock()
_cache = None
_cache_sig = None
_LAUNCH_LISTENERS = []


def _collect_prod_store_paths() -> set:
    """采集进程启动时的真实生产 .usage_stats.json 规范路径集合，用于 offscreen 严格防污染。"""
    paths = set()
    candidates = [
        os.path.join(ROOT, ".usage_stats.json"),
        _DEFAULT_STORE,
    ]
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        candidates.append(os.path.join(appdata, "Stacky", ".usage_stats.json"))
    for p in candidates:
        if p:
            try:
                paths.add(os.path.normcase(os.path.normpath(os.path.abspath(p))))
            except Exception:
                pass
    return paths


_PROD_STORE_PATHS = _collect_prod_store_paths()


def _is_using_default_store() -> bool:
    return _STORE == _DEFAULT_STORE


def get_store_path() -> str:
    """返回统计文件路径；若外部/测试显式覆写了 _STORE，则尊重覆写路径。"""
    if _STORE != _DEFAULT_STORE:
        return _STORE
    return os.path.join(get_user_data_dir(), ".usage_stats.json")


def _file_signature(path: str):
    try:
        st = os.stat(path)
        return (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return (os.path.normcase(os.path.abspath(path)), None, None)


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

WEEKLY_PRIMARY_WINDOW_SECONDS = 7 * 24 * 3600
WEEKLY_PRIMARY_MIN_SCORE = 0.15
WEEKLY_FALLBACK_WINDOW_SECONDS = 14 * 24 * 3600
WEEKLY_FALLBACK_MIN_SCORE = 0.25

FOLDER_MAX_AGE_SECONDS = 30 * 24 * 3600
FOLDER_MIN_SCORE = 0.35

_TEMP_EPHEMERAL_DIR_RE = re.compile(r"^tmp[a-z0-9_-]{4,}$", re.IGNORECASE)
_TEMP_EPHEMERAL_TOKENS = (
    "stacky_visual_craft_",
    "stacky_test_",
    "stacky_atomic_",
    "stacky_clean_cfg_",
    "pytest",
    "unittest",
)


def _is_ephemeral_test_path(path: str) -> bool:
    """识别位于系统临时目录的自动化测试/一次性路径，防止污染生产记忆。"""
    if not path or not isinstance(path, str):
        return False
    raw = path.strip()
    if not raw:
        return False
    norm = os.path.normcase(os.path.normpath(os.path.abspath(raw)))
    raw_low = raw.replace("/", "\\").lower()

    temp_roots = []
    for candidate in (tempfile.gettempdir(), os.environ.get("TEMP"), os.environ.get("TMP")):
        if candidate:
            try:
                temp_roots.append(os.path.normcase(os.path.normpath(os.path.abspath(candidate))))
            except Exception:
                pass

    rel = ""
    in_temp = False
    for tr in temp_roots:
        prefix = tr.rstrip("\\/") + os.sep
        if norm.startswith(prefix):
            in_temp = True
            rel = norm[len(prefix):]
            break

    if not in_temp:
        for marker in ("\\appdata\\local\\temp\\", "\\windows\\temp\\", "/tmp/"):
            idx = raw_low.find(marker.replace("/", "\\"))
            if idx >= 0:
                in_temp = True
                rel = raw_low[idx + len(marker):]
                break

    if not in_temp:
        return False

    parts = [p.lower() for p in re.split(r"[\\/]+", rel) if p]
    if not parts:
        return False
    if parts[-1] == "demotool.exe":
        return True
    for seg in parts:
        if seg == "tmp" or _TEMP_EPHEMERAL_DIR_RE.match(seg):
            return True
        if any(tok in seg for tok in _TEMP_EPHEMERAL_TOKENS):
            return True
    return False


def _is_offscreen_production_blocked(store_path: Optional[str] = None) -> bool:
    """离屏自动化测试且目标路径命中真实生产 .usage_stats.json 时，禁止向生产文件写脏数据。"""
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() != "offscreen":
        return False
    target = store_path if store_path is not None else get_store_path()
    if not target:
        return False
    try:
        norm = os.path.normcase(os.path.normpath(os.path.abspath(target)))
    except Exception:
        return _is_using_default_store()
    return norm in _PROD_STORE_PATHS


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


def merge_usage_dicts(sources: List[dict], now: Optional[float] = None) -> dict:
    """将多份历史记忆字典过滤脏路径并无损合并（同路径取对齐后的较高分与最新时间戳）。"""
    ref_now = now if now is not None else time.time()
    merged: Dict[str, dict] = {}
    for src in sources or []:
        if not isinstance(src, dict):
            continue
        for raw_k, raw_v in src.items():
            if not isinstance(raw_k, str) or not raw_k.strip() or not isinstance(raw_v, dict):
                continue
            if _is_ephemeral_test_path(raw_k):
                continue
            k = _key(raw_k)
            cand = {
                "score": float(raw_v.get("score", raw_v.get("count", 0.0)) or 0.0),
                "slots": list(raw_v.get("slots")) if isinstance(raw_v.get("slots"), list) and len(raw_v.get("slots")) == _SLOT_COUNT else [0.0] * _SLOT_COUNT,
                "last": float(raw_v.get("last", ref_now) or ref_now),
            }
            if raw_v.get("dismissed"):
                cand["dismissed"] = True

            prev = merged.get(k)
            if prev is None:
                merged[k] = cand
                continue

            ref_last = max(float(prev.get("last", 0.0)), float(cand.get("last", 0.0)))
            g_prev, s_prev = _current_values(dict(prev), ref_last)
            g_cand, s_cand = _current_values(dict(cand), ref_last)
            newer = cand if cand["last"] >= prev["last"] else prev
            combined = {
                "score": max(g_prev, g_cand),
                "slots": [max(s_prev[i], s_cand[i]) for i in range(_SLOT_COUNT)],
                "last": ref_last,
            }
            if newer.get("dismissed"):
                combined["dismissed"] = True
            merged[k] = combined
    return merged


def _migrate_legacy_stores_if_needed(target_store: str) -> Optional[dict]:
    """打包态首次切换到用户数据目录时，自动合并旧路径中的有效记忆并原子写盘。"""
    if not _is_using_default_store() or not getattr(sys, "frozen", False):
        return None
    if os.path.exists(target_store):
        return None

    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    target_norm = os.path.normcase(os.path.abspath(target_store))
    candidates = [
        os.path.join(exe_dir, "_internal", ".usage_stats.json"),
        os.path.join(exe_dir, ".usage_stats.json"),
        os.path.join(ROOT, ".usage_stats.json"),
    ]
    loaded_sources = []
    seen = set()
    for p in candidates:
        p_norm = os.path.normcase(os.path.abspath(p))
        if p_norm == target_norm or p_norm in seen:
            continue
        seen.add(p_norm)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            if isinstance(obj, dict) and obj:
                loaded_sources.append(obj)
        except Exception:
            continue

    if not loaded_sources:
        return None

    merged = merge_usage_dicts(loaded_sources)
    if merged:
        _persist(merged, store_path=target_store)
    return merged


def _persist(data: dict, store_path: Optional[str] = None):
    """原子写盘；失败不影响启动或建议本身。"""
    global _cache_sig
    target_path = store_path if store_path is not None else get_store_path()
    if _is_offscreen_production_blocked(target_path):
        return
    tmp = f"{target_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        parent = os.path.dirname(os.path.abspath(target_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, target_path)
        _cache_sig = _file_signature(target_path)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def _load() -> dict:
    """加载统计数据，并在文件被外部更新或 _STORE 切换时自动热重载。"""
    global _cache, _cache_sig
    with _LOCK:
        store_path = get_store_path()
        sig = _file_signature(store_path)
        if _cache is not None and _cache_sig == sig:
            return _cache

        data = None
        if os.path.isfile(store_path):
            try:
                with open(store_path, "r", encoding="utf-8") as fh:
                    parsed = json.load(fh)
                if isinstance(parsed, dict):
                    data = parsed
            except Exception:
                data = {}
        else:
            migrated = _migrate_legacy_stores_if_needed(store_path)
            if isinstance(migrated, dict):
                data = migrated

        _cache = data if isinstance(data, dict) else {}
        _cache_sig = _file_signature(store_path)
        return _cache


def record_launch(path: str):
    """每次启动：全部维度先衰减，再给全局与当前时段各加 1；顺带清掉失效记录。"""
    if not path or _is_ephemeral_test_path(path):
        return
    if _is_offscreen_production_blocked():
        return
    key = _key(path)
    now = time.time()
    slot = _slot_of(now)
    with _LOCK:
        data = _load()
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
            if not isinstance(v, dict) or _is_ephemeral_test_path(k):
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
    """场景加权分 = 全局习惯 × 0.4 + 当前时段习惯 × 0.6。"""
    if not path or _is_ephemeral_test_path(path):
        return 0.0
    entry = _load().get(_key(path))
    if not isinstance(entry, dict):
        return 0.0
    now = now if now is not None else time.time()
    g, slots = _current_values(entry, now)
    return GLOBAL_WEIGHT * g + SLOT_WEIGHT * slots[_slot_of(now)]


def folder_usage_score(path: str, now: float = None) -> float:
    """大文件夹「常用程序靠前」专用分：
    仅对近 30 天内有启动记录且衰减综合分 >= 0.35 的应用返回有效分，
    超过 30 天未开或衰减过低的旧应用一律归零，不靠残留小数霸占首页前排。
    """
    if not path or _is_ephemeral_test_path(path):
        return 0.0
    entry = _load().get(_key(path))
    if not isinstance(entry, dict):
        return 0.0
    now = now if now is not None else time.time()
    last = entry.get("last")
    if last is None:
        return 0.0
    try:
        age = now - float(last)
    except (TypeError, ValueError):
        return 0.0
    if age < 0 or age > FOLDER_MAX_AGE_SECONDS:
        return 0.0
    g, slots = _current_values(entry, now)
    sc = GLOBAL_WEIGHT * g + SLOT_WEIGHT * slots[_slot_of(now)]
    return sc if sc >= FOLDER_MIN_SCORE else 0.0


def recommend(items, limit: int = 8, now: float = None,
              boost_categories=None, boost_weight: float = 0.35):
    """场景推荐：分数降序，同分沿用 config 里已按使用频率排好的顺序。"""
    now = now if now is not None else time.time()
    data = _load()
    boost_set = set(boost_categories or ())
    rows = []
    for idx, item in enumerate(items or []):
        path = item.get("path", "")
        if not path or _is_ephemeral_test_path(path):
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

_SCRIPT_OR_PROXY_HOSTS = {
    "wscript.exe", "cscript.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
    "python.exe", "pythonw.exe", "javaw.exe", "java.exe", "mshta.exe",
    "chrome_proxy.exe", "msedge_proxy.exe", "rundll32.exe", "explorer.exe",
}

_LNK_INFO_CACHE: Dict[Tuple[str, int, int], Tuple[str, str]] = {}

_LNK_CLSID = b"\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00F"


def _read_cstr_mbcs(buf: bytes, offset: int, limit: int) -> str:
    if offset < 0 or offset >= limit:
        return ""
    end = buf.find(b"\x00", offset, limit)
    if end < 0:
        end = limit
    raw = buf[offset:end]
    if not raw:
        return ""
    for enc in ("mbcs", "gbk", "utf-8"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _read_cstr_utf16le(buf: bytes, offset: int, limit: int) -> str:
    if offset < 0 or offset + 2 > limit:
        return ""
    pos = offset
    while pos + 2 <= limit:
        if buf[pos] == 0 and buf[pos + 1] == 0:
            break
        pos += 2
    raw = buf[offset:pos]
    if not raw:
        return ""
    try:
        return raw.decode("utf-16le", errors="ignore")
    except Exception:
        return ""


def _read_string_data(buf: bytes, pos: int, is_unicode: bool) -> Tuple[str, int]:
    if pos + 2 > len(buf):
        return "", len(buf)
    count = struct.unpack_from("<H", buf, pos)[0]
    pos += 2
    if is_unicode:
        end = min(len(buf), pos + count * 2)
        return buf[pos:end].decode("utf-16le", errors="ignore"), end
    end = min(len(buf), pos + count)
    raw = buf[pos:end]
    for enc in ("mbcs", "gbk", "utf-8"):
        try:
            return raw.decode(enc), end
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore"), end


def _join_linkinfo_path(base: str, suffix: str) -> str:
    base = (base or "").strip()
    suffix = (suffix or "").strip()
    if not base:
        return suffix
    if not suffix:
        return base
    if base.endswith("\\") or suffix.startswith("\\"):
        return base + suffix
    return base + "\\" + suffix


def _parse_lnk_binary(path: str) -> Tuple[str, str]:
    """按 MS-SHLLINK 规范解析 .lnk 的真实目标路径（完整 Unicode/中文）与命令行参数。"""
    try:
        with open(path, "rb") as fh:
            buf = fh.read()
    except OSError:
        return "", ""

    if len(buf) < 0x4C:
        return "", ""
    header_size = struct.unpack_from("<I", buf, 0)[0]
    if header_size != 0x4C or buf[4:20] != _LNK_CLSID:
        return "", ""

    flags = struct.unpack_from("<I", buf, 20)[0]
    has_idlist = bool(flags & 0x00000001)
    has_linkinfo = bool(flags & 0x00000002)
    has_name = bool(flags & 0x00000004)
    has_rel_path = bool(flags & 0x00000008)
    has_working_dir = bool(flags & 0x00000010)
    has_arguments = bool(flags & 0x00000020)
    has_icon_loc = bool(flags & 0x00000040)
    is_unicode = bool(flags & 0x00000080)

    pos = 0x4C
    if has_idlist:
        if pos + 2 > len(buf):
            return "", ""
        idlist_size = struct.unpack_from("<H", buf, pos)[0]
        pos += 2 + idlist_size

    target = ""
    if has_linkinfo and pos + 4 <= len(buf):
        li_start = pos
        li_size = struct.unpack_from("<I", buf, li_start)[0]
        li_end = min(len(buf), li_start + max(4, li_size))
        if li_size >= 28 and li_start + 28 <= li_end:
            li_hdr_size, li_flags = struct.unpack_from("<II", buf, li_start + 4)
            if li_flags & 0x00000001:  # VolumeIDAndLocalBasePath
                if li_hdr_size >= 0x24 and li_start + 36 <= li_end:
                    lb_u_off = struct.unpack_from("<I", buf, li_start + 28)[0]
                    cs_u_off = struct.unpack_from("<I", buf, li_start + 32)[0]
                    base_u = _read_cstr_utf16le(buf, li_start + lb_u_off, li_end) if lb_u_off else ""
                    suf_u = _read_cstr_utf16le(buf, li_start + cs_u_off, li_end) if cs_u_off else ""
                    target = _join_linkinfo_path(base_u, suf_u)
                if not target:
                    lb_off = struct.unpack_from("<I", buf, li_start + 16)[0]
                    cs_off = struct.unpack_from("<I", buf, li_start + 24)[0]
                    base_a = _read_cstr_mbcs(buf, li_start + lb_off, li_end) if lb_off else ""
                    suf_a = _read_cstr_mbcs(buf, li_start + cs_off, li_end) if cs_off else ""
                    target = _join_linkinfo_path(base_a, suf_a)
            if not target and (li_flags & 0x00000002):  # CommonNetworkRelativeLinkAndPathSuffix (UNC)
                cnrl_off = struct.unpack_from("<I", buf, li_start + 20)[0]
                cs_off = struct.unpack_from("<I", buf, li_start + 24)[0]
                cs_u_off = (
                    struct.unpack_from("<I", buf, li_start + 32)[0]
                    if (li_hdr_size >= 0x24 and li_start + 36 <= li_end)
                    else 0
                )
                if cnrl_off and li_start + cnrl_off + 20 <= li_end:
                    cnrl_pos = li_start + cnrl_off
                    cnrl_size, _cnrl_flags, net_off = struct.unpack_from("<III", buf, cnrl_pos)
                    cnrl_end = min(li_end, cnrl_pos + max(20, cnrl_size))
                    net_name = ""
                    if net_off > 0x14 and cnrl_pos + 24 <= cnrl_end:
                        net_u_off = struct.unpack_from("<I", buf, cnrl_pos + 20)[0]
                        if net_u_off:
                            net_name = _read_cstr_utf16le(buf, cnrl_pos + net_u_off, cnrl_end)
                    if not net_name and net_off:
                        net_name = _read_cstr_mbcs(buf, cnrl_pos + net_off, cnrl_end)
                    suf_net = (
                        _read_cstr_utf16le(buf, li_start + cs_u_off, li_end)
                        if cs_u_off
                        else (_read_cstr_mbcs(buf, li_start + cs_off, li_end) if cs_off else "")
                    )
                    target = _join_linkinfo_path(net_name, suf_net)
        pos = li_end

    rel_path = ""
    arguments = ""
    if has_name:
        _, pos = _read_string_data(buf, pos, is_unicode)
    if has_rel_path:
        rel_path, pos = _read_string_data(buf, pos, is_unicode)
    if has_working_dir:
        _, pos = _read_string_data(buf, pos, is_unicode)
    if has_arguments:
        arguments, pos = _read_string_data(buf, pos, is_unicode)
    if has_icon_loc:
        _, pos = _read_string_data(buf, pos, is_unicode)

    # ExtraData: 检查 EnvironmentVariableDataBlock (0xA0000001)
    env_target = ""
    while pos + 8 <= len(buf):
        blk_size = struct.unpack_from("<I", buf, pos)[0]
        if blk_size < 8:
            break
        blk_sig = struct.unpack_from("<I", buf, pos + 4)[0]
        blk_end = min(len(buf), pos + blk_size)
        if blk_sig == 0xA0000001:
            if blk_size >= 788 and pos + 268 < blk_end:
                env_target = _read_cstr_utf16le(buf, pos + 268, min(blk_end, pos + 788))
            if not env_target and blk_size >= 268:
                env_target = _read_cstr_mbcs(buf, pos + 8, min(blk_end, pos + 268))
            if env_target:
                env_target = os.path.expandvars(env_target)
        pos = blk_end

    if not target and env_target:
        target = env_target
    if not target and rel_path:
        # 快捷方式被移动到另一层级目录后（如 Public Desktop -> Stacky\分类\），
        # RelativePath 往往已失效并拼出错误路径（如 C:\Users\Program Files\...）。
        # 仅当相对路径实际存在于磁盘时才采信，否则留空交由 COM fallback 从 LinkTargetIDList 精准解析。
        try:
            rel_cand = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), rel_path))
            if os.path.exists(rel_cand):
                target = rel_cand
        except Exception:
            pass

    return target.strip(), arguments.strip()


def _parse_lnk_com_fallback(path: str) -> Tuple[str, str]:
    """COM 兜底解析（仅在二进制解析无目标时触发，如 MSI Advertised 快捷方式），带 CoInitialize 保护。"""
    if os.name != "nt":
        return "", ""
    com_inited = False
    try:
        import pythoncom
        try:
            pythoncom.CoInitialize()
            com_inited = True
        except Exception:
            com_inited = False
    except Exception:
        pass
    shell = None
    sc = None
    try:
        import win32com.client
        shell = win32com.client.Dispatch("WScript.Shell")
        sc = shell.CreateShortcut(path)
        return str(sc.TargetPath or "").strip(), str(sc.Arguments or "").strip()
    except Exception:
        return "", ""
    finally:
        # 必须在 CoUninitialize 之前释放 COM 接口引用，否则函数返回销毁局部对象时会触发 IUnknown 释放异常
        sc = None
        shell = None
        if com_inited:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _resolve_lnk_info(path: str) -> Tuple[str, str]:
    """解析 .lnk 快捷方式的 (target_path, arguments)，带基于 (path, mtime_ns, size) 的线程安全缓存。"""
    low = (path or "").strip().lower()
    if not low.endswith(".lnk") or not os.path.isfile(path):
        return "", ""
    try:
        st = os.stat(path)
        cache_key = (os.path.normcase(os.path.abspath(path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return "", ""

    with _LOCK:
        cached = _LNK_INFO_CACHE.get(cache_key)
        if cached is not None:
            return cached

    target, args = _parse_lnk_binary(path)
    need_com = (
        not target
        or (len(target) >= 3 and target[1] == ":" and not os.path.exists(target))
    )
    if need_com:
        com_target, com_args = _parse_lnk_com_fallback(path)
        if com_target and (not target or os.path.exists(com_target)):
            target = com_target
        if not args and com_args:
            args = com_args

    result = (target, args)
    with _LOCK:
        if len(_LNK_INFO_CACHE) > 2048:
            _LNK_INFO_CACHE.clear()
        _LNK_INFO_CACHE[cache_key] = result
    return result


def _resolve_lnk_target(path: str) -> str:
    """解析 .lnk 快捷方式指向的真实目标路径（兼容历史内部接口）。"""
    target, _ = _resolve_lnk_info(path)
    return target.lower() if target else ""


def _normalize_args(args: str) -> str:
    return " ".join(str(args or "").strip().split()).lower()


def _is_recommendable_app(item: dict) -> bool:
    """过滤散落文档（.txt/.pdf 等）与一次性卸载/驱动工具，只推荐真正的应用与游戏。"""
    path = str(item.get("path") or "").strip()
    if not path:
        return False
    if _is_ephemeral_test_path(path):
        return False
    name = str(item.get("name") or os.path.basename(path)).strip().lower()
    ext = os.path.splitext(path)[1].lower()
    if ext in _DOC_EXTS:
        return False
    if any(k in name for k in _NOISE_APP_KEYWORDS):
        return False
    return True


def _is_existing_target(item: dict) -> bool:
    """检查本地条目路径及 .lnk 指向的目标程序是否仍存在于磁盘（跳过 URL/URI 协议）。"""
    path = str(item.get("path") or "").strip()
    if not path:
        return False
    low = path.lower()
    if low.startswith(("http://", "https://", "shell:", "ms-settings:", "steam://")):
        return True
    if not os.path.exists(path):
        return False
    if low.endswith(".lnk"):
        target, _ = _resolve_lnk_info(path)
        if target and len(target) >= 3 and target[1] == ":" and not os.path.exists(target):
            return False
    return True


def _dedupe_key(item: dict) -> str:
    """精准归并去重键：
    - 通用脚本/解释器宿主、PWA 代理、或带非空命令行参数的快捷方式，必须按 (target, normalized_args) 区分；
      若宿主快捷方式解析不出可靠参数，则退回快捷方式自身路径 _key(path)，严禁误合并不同应用；
    - 仅当两个快捷方式指向同一直接主程序 exe 且无差异参数时才归并去重。
    """
    path = str(item.get("path") or "").strip()
    item_args = _normalize_args(item.get("args", ""))
    low = path.lower()

    target = ""
    lnk_args = ""
    if low.endswith(".lnk"):
        target, raw_lnk_args = _resolve_lnk_info(path)
        lnk_args = _normalize_args(raw_lnk_args)
    elif low.endswith(".exe"):
        target = path

    if lnk_args and item_args and lnk_args != item_args:
        eff_args = f"{lnk_args} {item_args}".strip()
    else:
        eff_args = lnk_args or item_args

    if not target:
        return "path:" + _key(path)

    norm_target = os.path.normcase(os.path.normpath(os.path.abspath(target)))
    exe_name = os.path.basename(norm_target).lower()

    if exe_name in _SCRIPT_OR_PROXY_HOSTS:
        if eff_args:
            return f"exe:{norm_target}|args:{eff_args}"
        return "path:" + _key(path)

    if eff_args:
        return f"exe:{norm_target}|args:{eff_args}"

    return "exe:" + norm_target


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
    if not path or _is_ephemeral_test_path(path):
        return 0.0
    entry = _load().get(_key(path))
    if not isinstance(entry, dict):
        return 0.0
    now = now if now is not None else time.time()
    g, _ = _current_values(entry, now)
    return g


def recommend_weekly(items, limit: int = 8, now: float = None, require_exists: bool = False):
    """近 7 天稳定分层推荐：
    1. 过滤散落文档、卸载/驱动噪声工具、临时测试路径、已「不再推荐」项及失效路径（可选）；
    2. 严格时间窗口与活跃门槛：
       - 主池：近 7 天内启动过（0 <= now - last <= 7d）且 weekly_score >= 0.15；
       - 补齐池（仅主池不足 limit 时）：近 14 天内启动过（<= 14d）且 weekly_score >= 0.25；
       - 绝不拿 0 分从未用过或超过 14 天未打开的条目凑数；
    3. 跨快捷方式精准去重（保留活跃分更高者，综合分取 max 而非虚增累加）；
    4. 保持稳定分层：前排办公/效率/开发/通讯，后排影音/消遣/游戏，组内按 weekly_score 降序。
    """
    if limit <= 0:
        return []
    now = now if now is not None else time.time()
    data = _load()
    merged: Dict[str, list] = {}
    dismissed_keys = set()

    for idx, item in enumerate(items or []):
        if not _is_recommendable_app(item):
            continue
        if require_exists and not _is_existing_target(item):
            continue
        path = item.get("path", "")
        entry = data.get(_key(path))
        if not isinstance(entry, dict):
            continue
        if entry.get("dismissed"):
            dismissed_keys.add(_dedupe_key(item))
            continue
        last = entry.get("last")
        if last is None:
            continue
        try:
            age = now - float(last)
        except (TypeError, ValueError):
            continue
        if age < 0:
            continue

        sc = weekly_score(path, now)
        if age <= WEEKLY_PRIMARY_WINDOW_SECONDS and sc >= WEEKLY_PRIMARY_MIN_SCORE:
            tier = 0
        elif age <= WEEKLY_FALLBACK_WINDOW_SECONDS and sc >= WEEKLY_FALLBACK_MIN_SCORE:
            tier = 1
        else:
            continue

        dk = _dedupe_key(item)
        if dk in dismissed_keys:
            continue
        prev = merged.get(dk)
        if prev is None:
            merged[dk] = [tier, sc, idx, item]
        else:
            # 主池优先于补齐池；同池取更高分入口，综合分采用 max 而非累加虚增
            if tier < prev[0] or (tier == prev[0] and sc > prev[1]):
                prev[0] = tier
                prev[1] = max(prev[1], sc)
                prev[2] = idx
                prev[3] = item
            else:
                prev[1] = max(prev[1], sc)

    for dk in dismissed_keys:
        merged.pop(dk, None)

    primary = [r for r in merged.values() if r[0] == 0]
    primary.sort(key=lambda r: (-r[1], r[2]))
    top = primary[:limit]

    if len(top) < limit:
        fallback = [r for r in merged.values() if r[0] == 1]
        fallback.sort(key=lambda r: (-r[1], r[2]))
        top.extend(fallback[: limit - len(top)])

    # 稳定分层：前排办公/效率/通讯，后排影音/消遣/游戏；组内按 weekly_score 降序
    top.sort(key=lambda r: (_scene_group(r[3]), -r[1], r[2]))
    return [r[3] for r in top]


def dismiss_recommend(path: str):
    """用户明确「不再推荐」：在现有统计条目上打标记，不新增文件。"""
    if not path or _is_ephemeral_test_path(path):
        return
    if _is_offscreen_production_blocked():
        return
    key = _key(path)
    with _LOCK:
        data = _load()
        entry = data.get(key)
        if not isinstance(entry, dict):
            entry = {}
        entry["dismissed"] = True
        entry.setdefault("score", 0.0)
        entry.setdefault("slots", [0.0] * _SLOT_COUNT)
        entry.setdefault("last", time.time())
        data[key] = entry
        _persist(data)


sys.modules.setdefault("usage_tracker", sys.modules[__name__])
sys.modules.setdefault("stacky.core.usage_tracker", sys.modules[__name__])
