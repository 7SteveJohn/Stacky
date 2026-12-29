from stacky.paths import ROOT, get_user_data_dir
import os
import sys
import json
import shutil
import threading
import time
from typing import Dict, Any, List, Optional

def get_default_config_path() -> str:
    data_dir = get_user_data_dir()
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        user_cfg = os.path.join(data_dir, "config.json")
        if os.path.exists(user_cfg) or os.path.exists(os.path.join(exe_dir, "portable.flag")):
            return user_cfg
        # 首次升级：把旧的程序目录配置迁过来，现有布局无损
        for legacy in (
            os.path.join(exe_dir, "config.json"),
            os.path.join(exe_dir, "_internal", "config.json"),
            os.path.join(os.environ.get("APPDATA", exe_dir), "BigFolderLauncher", "config.json"),
        ):
            if os.path.exists(legacy):
                try:
                    shutil.copyfile(legacy, user_cfg)
                except Exception:
                    pass
                break
        return user_cfg
    return os.path.join(data_dir, "config.json")

CONFIG_FILE = get_default_config_path()

def get_default_items(include_desktop: bool = True) -> List[Dict[str, str]]:
    windir = os.environ.get("windir", r"C:\Windows")
    
    candidates = [
        {"name": "此电脑", "path": os.path.join(windir, "explorer.exe"), "args": ""},
        {"name": "记事本", "path": os.path.join(windir, "notepad.exe"), "args": ""},
        {"name": "计算器", "path": os.path.join(windir, "system32", "calc.exe"), "args": ""},
        {"name": "任务管理器", "path": os.path.join(windir, "system32", "Taskmgr.exe"), "args": ""},
        {"name": "控制面板", "path": os.path.join(windir, "system32", "control.exe"), "args": ""},
    ]

    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    ]
    for p in edge_paths:
        if os.path.exists(p):
            candidates.insert(1, {"name": "Edge 浏览器", "path": p, "args": ""})
            break

    # 首次运行时可自动填充本机桌面快捷方式；生成分发配置时传 False，
    # 避免把打包者的桌面软件清单带进安装包。
    if include_desktop:
        desktop_dir = os.path.expandvars(r"%USERPROFILE%\Desktop")
        if os.path.exists(desktop_dir):
            seen_names = {c["name"].strip().lower() for c in candidates}
            self_skip_tokens = ("uninstall", "卸载", "stacky", "灵叠", "仿手机大文件夹", "deskbox")
            for f in os.listdir(desktop_dir):
                f_low = f.lower()
                if f_low.endswith(".lnk") and not any(k in f_low for k in self_skip_tokens):
                    name = os.path.splitext(f)[0]
                    if name.strip().lower() not in seen_names:
                        seen_names.add(name.strip().lower())
                        candidates.append({"name": name, "path": os.path.join(desktop_dir, f), "args": ""})
                if len(candidates) >= 9:
                    break

    return candidates[:9]

DEFAULT_CONFIG: Dict[str, Any] = {
    "launcher_mode": "hybrid",    # "hybrid" (桌面常驻 + 快捷/MyDock呼出), "desktop" (仅桌面常驻), "summon" (仅呼出启动台)
    "summon_target": "card",      # "card" (桌面大文件夹直接浮现), "drawer" (全屏展开抽屉与全局搜索)
    "hotkey": "Alt+Space",        # 全局快捷键
    "theme": "dark",              # "dark" (星空深色磨砂), "light" (灵动浅色毛玻璃), "oled" (极夜透镜)
    "show_title": "always",       # "always" (居中显示在卡片正下方), "hover", "hide"
    "grid_rows": 3,
    "grid_cols": 3,
    "opacity": 0.88,
    "blur_enabled": True,
    "glass_blur_enabled": False,   # 真 Acrylic 背景模糊；默认关闭（避免 DWM 灰底回退），用户可在设置里开启
    "locked": False,
    "layer_mode": "normal",       # "normal" (稳定常驻可见), "bottom" (桌面底层), "top" (置顶)
    "open_app_mode": "double",    # "double" (防误触优先: 全双击打开 · 适合键鼠桌面), "hybrid" (双层模式: 外层单击/抽屉双击), "single" (全单击打开: 极速仿手机)
    "pos_x": 797,
    "pos_y": 49,
    "slot_size": 66,
    "icon_size": 48,
    "border_radius": 26,
    "active_folder_index": 0,
    "managed_storage_enabled": True,       # 是否启用真实物理目录映射
    "managed_storage_root": "",           # 物理根目录 (默认独立 Stacky 目录 %USERPROFILE%\\Stacky)
    "managed_drop_action": "copy",        # 默认只复制/引用，绝不擅自把桌面文件搬走；"move" 需用户显式选择
    "managed_drop_action_ack": False,     # 用户手动在 config 里选回 move 时置 true，避免被迁移覆盖
    "auto_sync_desktop_shortcuts": True,  # 已收纳程序在桌面生成更新快捷方式时自动覆写归位并清理桌面副本
    "layout_auto_optimize": False,        # 默认关闭，不在启动时自动移动卡片；仅由用户手动点击「对齐桌面布局」触发
    "layout_auto_optimize_migrated": True,# 一次性迁移标记：老版本升级后自动关闭开机强排，保护用户手工摆好的布局
    "frequent_first": True,               # 按近期使用强度把常用程序排到分类前面
    "dock_inset_enabled": True,           # 检测底部常驻悬浮栏并为其留出安全区
    "dock_inset_cap": 72,                 # 悬浮栏可见条的保守高度上限（透明预留区不算）
    "home_cards": {                       # 桌面智能建议堆叠卡（此刻建议 ⇄ 外设电量）与可选独立电量卡
        "enabled": True,
        "open_mode": "double",            # 推荐卡片应用打开方式："double" | "single"
        "suggest_slots": 8,
        "battery_low": 20,
        "standalone_battery": False,      # 默认合入建议卡第 2 页，按需可拆分独立电量卡
        "taskbar_battery_enabled": True,  # 在 Windows 任务栏托盘区左侧显示极简外设电量条
        "taskbar_battery_keys": [],       # 勾选固定显示的外设 key 列表（空表示默认展示全部在线外设）
        "taskbar_battery_right_margin": None,  # 右边缘距任务栏右缘的逻辑像素距离（None 表示自动安全停靠）
        "taskbar_battery_offset_x": 0,    # 任务栏电量条水平微调偏移量（兼容旧配置读取）
        "locked": False,
        "suggest_pos": None,              # 用户拖动后写入，画布基准坐标
        "battery_pos": None,
        "suggest_size": None,             # 无极缩放后的内容尺寸，画布基准
        "battery_size": None,
    },
    "desktop_pinned_enabled": True,       # 是否启用 Windows Shell 桌面底层常驻机制
    "everything_enabled": True,           # 是否启用 Everything 毫秒级全盘无感文件检索
    "app_display_mode": "classic",        # "classic" (图标 + 名称) / "large_icon" (仅图标)；仅这两种有实现
    "show_admin_badge": True,             # 是否显示管理员提权角标
    "show_running_badge": True,           # [已废弃] 保留向后兼容读取，无真实进程轮询实现
    "post_launch_action": "close_drawer", # "close_drawer" (启动应用后收起抽屉), "keep_open" (保持展开)
    "weather_widget": {
        "enabled": True,
        "x": 614,
        "y": 180,
        "size": "2x2",
        "locked": False,
        "auto_location": False,  # 分发包默认不向第三方 IP 定位服务发请求，需用户主动开启
        "city": "成都",
        "region": "四川",
        "lat": 30.6586,
        "lon": 104.0648
    },
    "clock_widget": {
        "enabled": False,
        "x": 300,
        "y": 180,
        "size": "2x2",
        "locked": False
    },
    "monitor_widget": {
        "enabled": False,
        "x": 300,
        "y": 450,
        "size": "2x2",
        "locked": False
    },
    "memo_widget": {
        "enabled": False,
        "x": 300,
        "y": 720,
        "size": "2x2",
        "locked": False
    },
    "media_widget": {
        "enabled": True,
        "x": 300,
        "y": 450,
        "size": "2x2",
        "locked": False
    },
    "everything_widget": {
        "enabled": True,
        "x": 300,
        "y": 180,
        "size": "2x2",
        "locked": False
    },
    "file_shelf": {
        "enabled": True,
        "edge": "right",
        "auto_collapse": True,
        "pinned": False,
        "y_ratio": 0.45,
        "hide_in_fullscreen": True
    },
    "double_click_desktop_hide": True,
    "update_settings": {
        "auto_check": True,
        "check_interval_hours": 24,
        "last_check_ts": 0.0,
        "ignored_version": "",
        "notified_version": "",
    },
    "instances": [],
    "folders": [
        {
            "name": "常用应用",
            "items": []
        },
        {
            "name": "工作办公",
            "items": [
                {"name": "记事本", "path": r"C:\WINDOWS\notepad.exe", "args": ""},
                {"name": "计算器", "path": r"C:\WINDOWS\system32\calc.exe", "args": ""},
                {"name": "此电脑", "path": r"C:\WINDOWS\explorer.exe", "args": ""}
            ]
        },
        {
            "name": "系统工具",
            "items": [
                {"name": "任务管理器", "path": r"C:\WINDOWS\system32\Taskmgr.exe", "args": ""},
                {"name": "控制面板", "path": r"C:\WINDOWS\system32\control.exe", "args": ""}
            ]
        }
    ]
}

class ConfigManager:
    """
    Manages configuration for Big Folder Desktop Launcher.
    Supports multi-folder hierarchy, pagination, and backwards compatibility.
    """
    def __init__(self, config_path: str = CONFIG_FILE):
        self.config_path = config_path
        self._save_lock = threading.RLock()
        self.data: Dict[str, Any] = self.load()

    def load(self) -> Dict[str, Any]:
        import copy
        data = copy.deepcopy(DEFAULT_CONFIG)
        user_has_instances = False
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    user_data = json.load(f)
                if not isinstance(user_data, dict):
                    raise ValueError("Root of config.json must be a JSON object")
                user_has_instances = (
                    "instances" in user_data
                    and isinstance(user_data["instances"], list)
                    and len(user_data["instances"]) > 0
                )
                data.update(user_data)
            except Exception as e:
                print("Failed to read config.json, quarantining and attempting .bak recovery:", e)
                corrupt_path = self.config_path + ".corrupt"
                try:
                    shutil.copyfile(self.config_path, corrupt_path)
                except Exception:
                    pass
                bak_path = self.config_path + ".bak"
                if os.path.exists(bak_path):
                    try:
                        with open(bak_path, "r", encoding="utf-8") as bf:
                            bak_data = json.load(bf)
                        if isinstance(bak_data, dict):
                            user_data = bak_data
                            user_has_instances = (
                                "instances" in user_data
                                and isinstance(user_data["instances"], list)
                                and len(user_data["instances"]) > 0
                            )
                            data.update(user_data)
                    except Exception as bak_err:
                        print("Failed to recover from config.json.bak, using defaults:", bak_err)

        # 旧版本默认 move 会在用户不知情时把桌面文件物理搬进托管目录。
        # load() 末尾会把内存配置全量写回文件，所以只改 config.json 会被旧进程覆盖；
        # 在这里一次性规范化。手动写回 move 的用户把 ack 置 true 即可保留。
        if data.get("managed_drop_action") == "move" and not data.get("managed_drop_action_ack"):
            data["managed_drop_action"] = "copy"

        # Migration from legacy single-folder structure:
        # If user config has "items" or "folder_name" at root, migrate into "folders"
        legacy_items = data.get("items")
        legacy_folder_name = data.get("folder_name", "常用应用")

        if "folders" not in data or not isinstance(data["folders"], list) or len(data["folders"]) == 0:
            default_items = legacy_items if legacy_items else get_default_items()
            data["folders"] = [
                {"name": legacy_folder_name, "items": default_items},
                {"name": "工作办公", "items": []},
                {"name": "系统工具", "items": []}
            ]
        else:
            # If the first folder is empty and legacy_items is present, fill it
            if legacy_items and not data["folders"][0].get("items"):
                data["folders"][0]["items"] = legacy_items
            elif not data["folders"][0].get("items") and not data["folders"][0].get("storage_mapped"):
                data["folders"][0]["items"] = get_default_items()

        # Ensure active folder index is valid
        if "active_folder_index" not in data or data["active_folder_index"] >= len(data["folders"]):
            data["active_folder_index"] = 0

        # 一次性温和迁移：1.0.3 及更早版本把 layout_auto_optimize 默认写成了 True，
        # 升级到 1.0.4 后静默关闭，避免覆盖升级把用户原本摆好的桌面卡片再次自动重排打乱。
        if not data.get("layout_auto_optimize_migrated", False):
            if data.get("layout_auto_optimize") is True:
                data["layout_auto_optimize"] = False
            data["layout_auto_optimize_migrated"] = True

        # Multi-instance migration: ensure "instances" list exists and is populated
        instances = data.get("instances")
        if not user_has_instances or not isinstance(instances, list) or len(instances) == 0:
            legacy_folder_name = data.get("folder_name", "常用应用")
            if "folders" in data and isinstance(data["folders"], list) and len(data["folders"]) > 0:
                act_idx = data.get("active_folder_index", 0)
                if 0 <= act_idx < len(data["folders"]):
                    legacy_folder_name = data["folders"][act_idx].get("name", legacy_folder_name)
                else:
                    legacy_folder_name = data["folders"][0].get("name", legacy_folder_name)
            data["instances"] = [
                {
                    "instance_id": "default",
                    "folder_name": legacy_folder_name,
                    "pos_x": data.get("pos_x", 797),
                    "pos_y": data.get("pos_y", 49),
                    "locked": data.get("locked", False)
                }
            ]
        else:
            for idx, inst in enumerate(data["instances"]):
                if not isinstance(inst, dict):
                    continue
                if "instance_id" not in inst or not inst["instance_id"]:
                    inst["instance_id"] = "default" if idx == 0 else f"inst_{idx}"
                if "folder_name" not in inst:
                    inst["folder_name"] = "常用应用"
                if "pos_x" not in inst:
                    inst["pos_x"] = 797
                if "pos_y" not in inst:
                    inst["pos_y"] = 49
                if "locked" not in inst:
                    inst["locked"] = False

        self.save(data)
        return data

    def save(self, data: Dict[str, Any] = None):
        with self._save_lock:
            if data is not None:
                self.data = data
            # 每次写盘用独立临时名：同进程并发/重入 save 时不会互相抢同一个
            # tmp 导致 os.replace 失败被吞，表现为「设置改了但没保存」。
            tmp_path = f"{self.config_path}.{os.getpid()}.{time.time_ns()}.tmp"
            bak_path = self.config_path + ".bak"
            try:
                payload = json.dumps(self.data, ensure_ascii=False, indent=2)
                cfg_dir = os.path.dirname(os.path.abspath(self.config_path))
                if cfg_dir:
                    os.makedirs(cfg_dir, exist_ok=True)

                # 仅在现有 config.json 完整且可解析为合法 JSON dict 时才覆盖 .bak，绝不让截断/损坏文件污染备份
                if os.path.exists(self.config_path):
                    try:
                        if os.path.getsize(self.config_path) > 10:
                            with open(self.config_path, "r", encoding="utf-8") as old_f:
                                parsed_old = json.load(old_f)
                            if isinstance(parsed_old, dict):
                                shutil.copyfile(self.config_path, bak_path)
                    except Exception:
                        pass

                with open(tmp_path, "w", encoding="utf-8") as f:
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())

                try:
                    os.replace(tmp_path, self.config_path)
                except PermissionError:
                    time.sleep(0.02)
                    os.replace(tmp_path, self.config_path)

                if not os.path.exists(bak_path):
                    try:
                        shutil.copyfile(self.config_path, bak_path)
                    except Exception:
                        pass
            except Exception as e:
                print("Failed to save config.json:", e)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass

    def get(self, key: str, default: Any = None) -> Any:
        # Backwards compatibility wrappers
        if key == "items":
            folder = self.get_active_folder()
            return folder.get("items", []) if folder else []
        elif key == "folder_name":
            folder = self.get_active_folder()
            return folder.get("name", "常用应用") if folder else "常用应用"
        return self.data.get(key, default)

    def set(self, key: str, value: Any, auto_save: bool = True):
        # Backwards compatibility wrappers
        if key == "items":
            idx = self.data.get("active_folder_index", 0)
            if 0 <= idx < len(self.data.get("folders", [])):
                self.data["folders"][idx]["items"] = value
        elif key == "folder_name":
            idx = self.data.get("active_folder_index", 0)
            if 0 <= idx < len(self.data.get("folders", [])):
                self.data["folders"][idx]["name"] = value
            if self.data.get("instances"):
                self.data["instances"][0]["folder_name"] = value
        elif key in ("pos_x", "pos_y", "locked"):
            self.data[key] = value
            if self.data.get("instances"):
                self.data["instances"][0][key] = value
        else:
            self.data[key] = value

        if auto_save:
            self.save()


    # --- Multi-Instance Management APIs ---

    def sort_folders_by_usage(self, auto_save: bool = True) -> int:
        """把常用的几项提到文件夹第一页：按近期有效使用分降序，同分保持原顺序。

        卡片第一页与展开抽屉共用 items 顺序，排一次两边同时生效。
        全 0 分（无有效近期使用记录）时顺序不变，不会一上线就打乱原有排布。
        """
        from usage_tracker import folder_usage_score
        changed = 0
        for folder in self.get_folders():
            items = folder.get("items")
            if not isinstance(items, list) or len(items) < 2:
                continue
            scores = [folder_usage_score(it.get("path", "")) for it in items]
            order = sorted(range(len(items)), key=lambda i: (-scores[i], i))
            if order != list(range(len(items))):
                folder["items"] = [items[i] for i in order]
                changed += 1
        if changed and auto_save:
            self.save()
        return changed

    def get_instances(self) -> List[Dict[str, Any]]:
        return self.data.get("instances", [])

    def get_instance(self, instance_id: str) -> Optional[Dict[str, Any]]:
        for inst in self.get_instances():
            if inst.get("instance_id") == instance_id:
                return inst
        return None

    def add_instance(
        self,
        folder_name: str,
        pos_x: int,
        pos_y: int,
        locked: bool = False,
        instance_id: Optional[str] = None,
        rows: int = 3,
        cols: int = 3
    ) -> Dict[str, Any]:
        if not instance_id:
            import uuid
            instance_id = f"inst_{uuid.uuid4().hex[:8]}"

        new_inst = {
            "instance_id": instance_id,
            "folder_name": folder_name.strip() if folder_name else "常用应用",
            "pos_x": int(pos_x),
            "pos_y": int(pos_y),
            "locked": bool(locked),
            "rows": int(rows),
            "cols": int(cols)
        }
        instances = self.get_instances()
        instances.append(new_inst)
        self.data["instances"] = instances
        self.save()
        return new_inst

    def update_instance(self, instance_id: str, updates: Dict[str, Any], auto_save: bool = True) -> bool:
        instances = self.get_instances()
        for idx, inst in enumerate(instances):
            if inst.get("instance_id") == instance_id:
                inst.update(updates)
                # Mirror primary instance pos/lock to top level for 100% backward compat
                if idx == 0 or instance_id == "default":
                    if "pos_x" in updates:
                        self.data["pos_x"] = updates["pos_x"]
                    if "pos_y" in updates:
                        self.data["pos_y"] = updates["pos_y"]
                    if "locked" in updates:
                        self.data["locked"] = updates["locked"]
                    if "rows" in updates:
                        self.data["grid_rows"] = updates["rows"]
                    if "cols" in updates:
                        self.data["grid_cols"] = updates["cols"]
                    if "folder_name" in updates:
                        for f_i, f in enumerate(self.get_folders()):
                            if f.get("name") == updates["folder_name"]:
                                self.data["active_folder_index"] = f_i
                                break
                if auto_save:
                    self.save()
                return True
        return False

    def remove_instance(self, instance_id: str, auto_save: bool = True) -> bool:
        instances = self.get_instances()
        initial_len = len(instances)
        new_instances = [inst for inst in instances if inst.get("instance_id") != instance_id]
        if len(new_instances) < initial_len:
            self.data["instances"] = new_instances
            if new_instances:
                first = new_instances[0]
                self.data["pos_x"] = first.get("pos_x", 797)
                self.data["pos_y"] = first.get("pos_y", 49)
                self.data["locked"] = first.get("locked", False)
                first_f = first.get("folder_name", "常用应用")
                for f_i, f in enumerate(self.get_folders()):
                    if f.get("name") == first_f:
                        self.data["active_folder_index"] = f_i
                        break
            if auto_save:
                self.save()
            return True
        return False

    def set_all_instances_locked(self, locked: bool, auto_save: bool = True):
        self.data["locked"] = locked
        for inst in self.data.get("instances", []):
            inst["locked"] = locked
        if auto_save:
            self.save()


    def get_folder_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        for f in self.get_folders():
            if f.get("name") == name:
                return f
        return None

    def get_folder_items(self, name: str) -> List[Dict[str, Any]]:
        folder = self.get_folder_by_name(name)
        return folder.get("items", []) if folder else []

    def set_folder_items(self, name: str, items: List[Dict[str, Any]], auto_save: bool = True) -> bool:
        folders = self.get_folders()
        for f in folders:
            if f.get("name") == name:
                f["items"] = items
                if auto_save:
                    self.save()
                return True
        return False

    # --- Multi-Folder Management APIs ---

    def get_folders(self) -> List[Dict[str, Any]]:
        return self.data.get("folders", [])

    def get_active_folder_index(self) -> int:
        return self.data.get("active_folder_index", 0)

    def set_active_folder_index(self, index: int, auto_save: bool = True):
        folders = self.get_folders()
        if 0 <= index < len(folders):
            self.data["active_folder_index"] = index
            if auto_save:
                self.save()

    def get_active_folder(self) -> Optional[Dict[str, Any]]:
        folders = self.get_folders()
        idx = self.get_active_folder_index()
        if 0 <= idx < len(folders):
            return folders[idx]
        if folders:
            return folders[0]
        return None

    def add_folder(self, name: str, set_active: bool = True) -> int:
        folders = self.get_folders()
        new_folder = {"name": name.strip(), "items": []}
        folders.append(new_folder)
        self.data["folders"] = folders
        new_idx = len(folders) - 1
        if set_active:
            self.set_active_folder_index(new_idx)
        return new_idx

    def rename_folder(self, index: int, new_name: str):
        folders = self.get_folders()
        if 0 <= index < len(folders):
            old_name = folders[index].get("name", "")
            folders[index]["name"] = new_name.strip()
            for inst in self.data.get("instances", []):
                if inst.get("folder_name") == old_name:
                    inst["folder_name"] = new_name.strip()
            self.save()

    def delete_folder(self, index: int, storage_manager=None) -> bool:
        folders = self.get_folders()
        if len(folders) <= 1:
            return False  # Do not allow deleting the last remaining folder
        if 0 <= index < len(folders):
            deleted_name = folders[index].get("name", "")
            if storage_manager is not None:
                try:
                    storage_manager.dissolve_folder_to_desktop(deleted_name)
                except Exception as e:
                    print(f"Error dissolving folder {deleted_name} to desktop:", e)
            folders.pop(index)
            curr = self.data.get("active_folder_index", 0)
            if curr >= len(folders):
                self.data["active_folder_index"] = len(folders) - 1
            fallback_name = folders[self.data["active_folder_index"]].get("name", "常用应用")
            
            # Prune instances bound to deleted_name if other instances exist to prevent duplicate cards
            existing_instances = self.data.get("instances", [])
            new_instances = []
            for inst in existing_instances:
                if inst.get("folder_name") == deleted_name:
                    if len(existing_instances) == 1:
                        inst["folder_name"] = fallback_name
                        new_instances.append(inst)
                    # Else prune this instance (closed upon folder dissolution)
                else:
                    new_instances.append(inst)

            if not new_instances:
                new_instances.append({
                    "instance_id": "card_01_main",
                    "folder_name": fallback_name,
                    "pos_x": 80,
                    "pos_y": 80,
                    "locked": False
                })
            self.data["instances"] = new_instances
            self.save()
            return True
        return False


    def get_active_folder_name(self) -> str:
        folder = self.get_active_folder()
        return folder.get("name", "常用应用") if folder else "常用应用"

    def get_managed_storage_root(self) -> str:
        root = self.data.get("managed_storage_root", "")
        if not root:
            user_home = os.path.expanduser("~")
            root = os.path.join(user_home, "Stacky")
            try:
                os.makedirs(root, exist_ok=True)
            except Exception:
                pass
            self.data["managed_storage_root"] = root
        return root

    def set_managed_storage_root(self, root_path: str, auto_save: bool = True):
        self.data["managed_storage_root"] = root_path
        if auto_save:
            self.save()


    def is_managed_storage_enabled(self) -> bool:
        return bool(self.data.get("managed_storage_enabled", True))

    def get_managed_drop_action(self) -> str:
        return self.data.get("managed_drop_action", "copy")

    def set_managed_drop_action(self, action: str, auto_save: bool = True):
        """设置桌面拖入文件的默认行为（copy / move）；选择 move 时同步置 ack 防止下次 load 回退。"""
        normalized = "move" if str(action).strip().lower() == "move" else "copy"
        self.data["managed_drop_action"] = normalized
        if normalized == "move":
            self.data["managed_drop_action_ack"] = True
        if auto_save:
            self.save()

    def is_auto_sync_desktop_shortcuts_enabled(self) -> bool:
        return bool(self.data.get("auto_sync_desktop_shortcuts", True))

    def set_auto_sync_desktop_shortcuts_enabled(self, enabled: bool, auto_save: bool = True):
        self.data["auto_sync_desktop_shortcuts"] = bool(enabled)
        if auto_save:
            self.save()

    # --- Weather Widget Configuration ---

    def get_weather_config(self) -> Dict[str, Any]:
        default_weather = {
            "enabled": True,
            "x": 614,
            "y": 180,
            "size": "2x2",
            "locked": False,
            "auto_location": True,
            "city": "成都",
            "region": "四川",
            "district": "",
            "lat": 30.6586,
            "lon": 104.0648
        }
        cfg = self.data.get("weather_widget")
        if isinstance(cfg, dict):
            merged = dict(default_weather)
            merged.update(cfg)
            return merged
        return default_weather

    def set_weather_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["weather_widget"] = cfg
        if auto_save:
            self.save()


    def set_weather_location(
        self,
        city: str,
        region: str = "",
        lat: Optional[float] = None,
        lon: Optional[float] = None,
        auto_location: bool = False,
        district: str = "",
        auto_save: bool = True
    ):
        cfg = self.get_weather_config()
        cfg["district"] = district.strip()
        cfg["auto_location"] = bool(auto_location)
        cfg["city"] = city.strip()
        cfg["region"] = region.strip()
        if lat is not None:
            cfg["lat"] = float(lat)
        if lon is not None:
            cfg["lon"] = float(lon)
        self.set_weather_config(cfg, auto_save=auto_save)

    # --- Clock, System Monitor & Memo Desktop Widgets Configuration ---

    def get_clock_config(self) -> Dict[str, Any]:
        default_clock = {"enabled": False, "x": 300, "y": 180, "size": "2x2", "locked": False}
        cfg = self.data.get("clock_widget")
        if isinstance(cfg, dict):
            merged = dict(default_clock)
            merged.update(cfg)
            return merged
        return default_clock

    def set_clock_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["clock_widget"] = cfg
        if auto_save:
            self.save()


    def get_monitor_config(self) -> Dict[str, Any]:
        default_monitor = {"enabled": False, "x": 300, "y": 450, "size": "2x2",
                           "locked": False, "disk_drive": "C:\\", "disk_drives": ["C:\\"]}
        cfg = self.data.get("monitor_widget")
        if isinstance(cfg, dict):
            merged = dict(default_monitor)
            merged.update(cfg)
            return merged
        return default_monitor

    def set_monitor_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["monitor_widget"] = cfg
        if auto_save:
            self.save()


    def get_memo_config(self) -> Dict[str, Any]:
        default_memo = {"enabled": False, "x": 300, "y": 720, "size": "2x2", "locked": False}
        cfg = self.data.get("memo_widget")
        if isinstance(cfg, dict):
            merged = dict(default_memo)
            merged.update(cfg)
            return merged
        return default_memo

    def set_memo_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["memo_widget"] = cfg
        if auto_save:
            self.save()


    def get_media_config(self) -> Dict[str, Any]:
        default_media = {"enabled": True, "x": 300, "y": 450, "size": "2x2",
                         "locked": False, "show_lyrics": True}
        cfg = self.data.get("media_widget")
        if isinstance(cfg, dict):
            merged = dict(default_media)
            merged.update(cfg)
            return merged
        return default_media

    def set_media_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["media_widget"] = cfg
        if auto_save:
            self.save()

    def get_home_cards_config(self) -> Dict[str, Any]:
        default_cfg = {"enabled": True, "open_mode": "double",
                       "suggest_slots": 8, "battery_low": 20,
                       "standalone_battery": False,
                       "suggest_pos": None, "battery_pos": None,
                       "suggest_size": None, "battery_size": None}
        cfg = self.data.get("home_cards")
        if isinstance(cfg, dict):
            merged = dict(default_cfg)
            merged.update(cfg)
            return merged
        return default_cfg

    def set_home_cards_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["home_cards"] = cfg
        if auto_save:
            self.save()

    def get_home_cards_open_mode(self) -> str:
        raw = self.get_home_cards_config().get("open_mode", "double")
        mode = raw.strip().lower() if isinstance(raw, str) else ""
        return mode if mode in ("double", "single") else "double"

    def set_home_cards_open_mode(self, mode: str, auto_save: bool = True):
        raw = mode.strip().lower() if isinstance(mode, str) else ""
        normalized = raw if raw in ("double", "single") else "double"
        cfg = self.get_home_cards_config()
        cfg["open_mode"] = normalized
        self.set_home_cards_config(cfg, auto_save=auto_save)

    def resolve_home_cards_open_mode(self) -> str:
        return self.get_home_cards_open_mode()

    def get_everything_config(self) -> Dict[str, Any]:
        default_cfg = {"enabled": True, "x": 300, "y": 180, "size": "2x2", "locked": False}
        cfg = self.data.get("everything_widget")
        if isinstance(cfg, dict):
            merged = dict(default_cfg)
            merged.update(cfg)
            return merged
        return default_cfg

    def set_everything_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["everything_widget"] = cfg
        if auto_save:
            self.save()

    def is_double_click_desktop_hide_enabled(self) -> bool:
        return bool(self.data.get("double_click_desktop_hide", True))

    def set_double_click_desktop_hide_enabled(self, enabled: bool, auto_save: bool = True):
        self.data["double_click_desktop_hide"] = bool(enabled)
        if auto_save:
            self.save()

    def get_file_shelf_config(self) -> Dict[str, Any]:
        default_shelf = {"enabled": True, "edge": "right", "auto_collapse": True, "pinned": False, "y_ratio": 0.45, "hide_in_fullscreen": True}
        cfg = self.data.get("file_shelf")
        if isinstance(cfg, dict):
            merged = dict(default_shelf)
            merged.update(cfg)
            return merged
        return default_shelf

    def set_file_shelf_config(self, cfg: Dict[str, Any], auto_save: bool = True):
        self.data["file_shelf"] = cfg
        if auto_save:
            self.save()

    def is_file_shelf_enabled(self) -> bool:
        return bool(self.get_file_shelf_config().get("enabled", True))

    def set_file_shelf_enabled(self, enabled: bool, auto_save: bool = True):
        cfg = self.get_file_shelf_config()
        cfg["enabled"] = bool(enabled)
        self.set_file_shelf_config(cfg, auto_save=auto_save)


    # --- Open App Mode (Double Click Anti-Misclick vs Single Click vs Hybrid) ---

    def get_open_app_mode(self) -> str:
        return self.data.get("open_app_mode", "double")

    def get_open_mode_for_card(self) -> str:
        if "open_app_mode_card" in self.data:
            return self.data["open_app_mode_card"]
        mode = self.get_open_app_mode()
        return "single" if mode in ("single", "hybrid") else "double"

    def get_open_mode_for_drawer(self) -> str:
        if "open_app_mode_drawer" in self.data:
            return self.data["open_app_mode_drawer"]
        mode = self.get_open_app_mode()
        return "single" if mode == "single" else "double"

    def set_open_app_mode(self, mode: str, auto_save: bool = True):
        self.data["open_app_mode"] = mode
        if mode == "double":
            self.data["open_app_mode_card"] = "double"
            self.data["open_app_mode_drawer"] = "double"
        elif mode == "hybrid":
            self.data["open_app_mode_card"] = "single"
            self.data["open_app_mode_drawer"] = "double"
        elif mode == "single":
            self.data["open_app_mode_card"] = "single"
            self.data["open_app_mode_drawer"] = "single"
        if auto_save:
            self.save()

    # --- Everything Integration ---

    def is_everything_enabled(self) -> bool:
        return bool(self.data.get("everything_enabled", True))

    def set_everything_enabled(self, enabled: bool, auto_save: bool = True):
        self.data["everything_enabled"] = bool(enabled)
        if auto_save:
            self.save()

    # --- Display Mode & High-Value Launcher Settings ---

    def get_app_display_mode(self) -> str:
        return self.data.get("app_display_mode", "classic")

    def set_app_display_mode(self, mode: str, auto_save: bool = True):
        self.data["app_display_mode"] = mode
        if auto_save:
            self.save()

    def is_admin_badge_enabled(self) -> bool:
        return bool(self.data.get("show_admin_badge", True))

    def set_admin_badge_enabled(self, enabled: bool, auto_save: bool = True):
        self.data["show_admin_badge"] = bool(enabled)
        if auto_save:
            self.save()

    def is_running_badge_enabled(self) -> bool:
        return bool(self.data.get("show_running_badge", True))

    def set_running_badge_enabled(self, enabled: bool, auto_save: bool = True):
        self.data["show_running_badge"] = bool(enabled)
        if auto_save:
            self.save()

    def get_post_launch_action(self) -> str:
        return self.data.get("post_launch_action", "close_drawer")

    def set_post_launch_action(self, action: str, auto_save: bool = True):
        self.data["post_launch_action"] = action
        if auto_save:
            self.save()

    # --- In-App Update Settings ---

    def get_update_settings(self) -> Dict[str, Any]:
        default_cfg = {
            "auto_check": True,
            "check_interval_hours": 24,
            "last_check_ts": 0.0,
            "ignored_version": "",
            "notified_version": "",
        }
        raw = self.data.get("update_settings")
        if isinstance(raw, dict):
            merged = dict(default_cfg)
            merged.update(raw)
        else:
            merged = dict(default_cfg)
        merged["auto_check"] = bool(merged.get("auto_check", True))
        try:
            merged["check_interval_hours"] = max(1, int(merged.get("check_interval_hours", 24) or 24))
        except Exception:
            merged["check_interval_hours"] = 24
        try:
            merged["last_check_ts"] = float(merged.get("last_check_ts", 0.0) or 0.0)
        except Exception:
            merged["last_check_ts"] = 0.0
        merged["ignored_version"] = str(merged.get("ignored_version") or "").strip()
        merged["notified_version"] = str(merged.get("notified_version") or "").strip()
        return merged

    def set_update_settings(self, cfg: Dict[str, Any], auto_save: bool = True):
        cur = self.get_update_settings()
        if isinstance(cfg, dict):
            cur.update(cfg)
        self.data["update_settings"] = cur
        if auto_save:
            self.save()


sys.modules.setdefault("config_manager", sys.modules[__name__])
sys.modules.setdefault("stacky.core.config_manager", sys.modules[__name__])


