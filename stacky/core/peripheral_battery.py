"""peripheral_battery.py - 全自动外设电量调度层（零子进程、零句柄泄漏、可扩展原生协议架构）。

底层协议实现全部下沉至 `battery_protocols.py`（插件式 Provider 注册表）：
- 标准蓝牙外设（严格校验 BluetoothAPIs.dll fConnected=True，杜绝未连接幽灵缓存）
- 罗技 2.4G HID++ 2.0（严格四重帧校验 + 独立 sw_id，杜绝与 G HUB 串包误读）
- Windows 本机笔记本/UPS 电池
- 任何后续扩展的 2.4G 私有协议只需调用 `battery_protocols.register_provider()` 即可无缝接入。
"""

import time
from typing import Dict, List, Optional

import battery_protocols as _proto

# 进程内短时休眠缓冲：
# - 罗技 Lightspeed/Bolt (hidpp) 鼠标约 5 分钟不动即进入固件省电休眠，保留 15 分钟防止看视频/打字时凭空消失；
# - 其余 2.4G 外设保留 90 秒，关机/断连后 1.5 分钟内自动干净消失。
_LAST_GOOD: Dict[str, Dict] = {}
_CACHE_TTL_SEC = 90
_CACHE_TTL_HIDPP_SEC = 900


def _is_generic_bt_role(name: str) -> bool:
    low = (name or "").lower()
    return ("audiogateway" in low or ("hands-free" in low and "microsoft" in low)
            or "bluetooth 配置文件" in low or "bluetooth profile" in low)


def _infer_kind(name: str, fallback: str = "无线外设") -> str:
    low = (name or "").lower()
    if any(k in low for k in ("buds", "pods", "enco", "free", "airpods", "headset", "headphone", "ear", "耳机")):
        return "耳机"
    if any(k in low for k in ("mouse", "g502", "gpw", "viper", "deathadder", "mx master", "mx anywhere", "鼠标")):
        return "鼠标"
    if any(k in low for k in ("keyboard", "keychron", "kbd", "键盘")):
        return "键盘"
    if any(k in low for k in ("xbox", "dualsense", "controller", "gamepad", "手柄")):
        return "手柄"
    if any(k in low for k in ("pen", "pencil", "stylus", "笔")):
        return "手写笔"
    return fallback


def _merge_discovered(rows: Dict[str, Dict], items: List[Dict]) -> None:
    for r in items:
        for ek in r.get("evict_keys") or ():
            _LAST_GOOD.pop(ek, None)
        if r.get("offline"):
            continue
        raw_label = r.get("name", "")
        label = "蓝牙音频设备" if _is_generic_bt_role(raw_label) else _proto.clean_device_name(raw_label)
        key = r.get("key") or _proto.normalize_device_key(label)
        pct = r.get("percent")
        if pct is not None and not (0 <= int(pct) <= 100):
            pct = None
        existing = rows.get(key)
        if existing is None:
            rows[key] = {
                "key": key,
                "label": label,
                "kind": _infer_kind(label, r.get("kind") or "无线外设"),
                "percent": int(pct) if pct is not None else None,
                "source": r.get("source"),
                "low": False,
                "wired": bool(r.get("wired", False)),
                "_generic": _is_generic_bt_role(raw_label),
            }
        else:
            if existing["percent"] is None and pct is not None:
                existing["percent"] = int(pct)
                existing["source"] = r.get("source")
            if r.get("wired"):
                existing["wired"] = True

    named_audio_pcts = {
        v["percent"] for v in rows.values()
        if not v.get("_generic") and v.get("kind") == "耳机" and v.get("percent") is not None
    }
    if named_audio_pcts:
        for k in [k for k, v in rows.items()
                  if v.get("_generic") and v.get("percent") in named_audio_pcts]:
            rows.pop(k, None)
            _LAST_GOOD.pop(k, None)


def _finalize_rows(rows: Dict[str, Dict], low_threshold: int) -> List[Dict]:
    now = time.time()
    disconnected_bt = _proto.get_disconnected_bluetooth_keys()
    for dk in disconnected_bt:
        _LAST_GOOD.pop(dk, None)

    for key, row in rows.items():
        row["stale"] = False
        if row["percent"] is not None and row["percent"] > 0:
            _LAST_GOOD[key] = {
                "label": row["label"],
                "kind": row["kind"],
                "percent": row["percent"],
                "source": row["source"],
                "at": now,
            }
        elif key in _LAST_GOOD:
            row["percent"] = _LAST_GOOD[key]["percent"]
            row["source"] = _LAST_GOOD[key]["source"]
            row["stale"] = True

    for key, cached in list(_LAST_GOOD.items()):
        ttl = _CACHE_TTL_HIDPP_SEC if cached.get("source") == "hidpp" else _CACHE_TTL_SEC
        if now - cached.get("at", 0) > ttl or key in disconnected_bt:
            _LAST_GOOD.pop(key, None)
            continue
        if key not in rows:
            rows[key] = {
                "key": key,
                "label": cached["label"],
                "kind": cached["kind"],
                "percent": cached["percent"],
                "source": cached["source"],
                "low": False,
                "wired": False,
                "stale": True,
            }

    out = list(rows.values())
    for row in out:
        row["low"] = row["percent"] is not None and row["percent"] <= low_threshold
    out.sort(key=lambda r: (
        0 if r.get("low") else 1,
        0 if r.get("percent") is not None else 1,
        r.get("label", "").lower(),
    ))
    return out


def snapshot_fast(low_threshold: int = 20) -> List[Dict]:
    """执行全部已注册的原生协议 Provider，零外部进程、快速返回。"""
    rows: Dict[str, Dict] = {}
    _merge_discovered(rows, _proto.collect_all_native())
    return _finalize_rows(rows, low_threshold)


def snapshot(exe_path: Optional[str] = None,
             low_threshold: int = 20,
             retry_probe: bool = False) -> List[Dict]:
    """与 snapshot_fast 共享原生协议管线，彻底零外部探针进程与零内存泄漏。"""
    return snapshot_fast(low_threshold=low_threshold)
