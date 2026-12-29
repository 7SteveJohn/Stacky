from stacky.paths import ROOT
import os
import re
import shlex
import sys
import winreg

APP_NAME = "Stacky"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
# 旧版本/旧产品遗留的自启项名称，仅用于清理，属于互操作标识
LEGACY_APP_NAMES = ["BigFolderDesktopWidget", "DeskBox"]

def get_launch_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --autostart'
    # Use pythonw if running directly with python to prevent console popping up on reboot
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pythonw):
            exe = pythonw
    main_script = os.path.abspath(os.path.join(ROOT, "main.py"))
    return f'"{exe}" "{main_script}" --autostart'

def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
            try:
                val, _ = winreg.QueryValueEx(key, APP_NAME)
                if val:
                    return True
            except FileNotFoundError:
                pass
            for leg in LEGACY_APP_NAMES:
                try:
                    val, _ = winreg.QueryValueEx(key, leg)
                    if val:
                        return True
                except FileNotFoundError:
                    pass
            return False
    except FileNotFoundError:
        return False
    except Exception:
        return False

def clean_legacy_autostart():
    """Removes any obsolete or competing autostart registry entries."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
            for leg in LEGACY_APP_NAMES:
                try:
                    winreg.DeleteValue(key, leg)
                except FileNotFoundError:
                    pass
    except Exception:
        pass

_PYTHON_EXE_RE = re.compile(r"^(?:pythonw?|pyw?)(?:\d+(?:\.\d+)*)?(?:\.exe)?$", re.IGNORECASE)

def _is_source_python_launch_cmd(cmd: str) -> bool:
    """判断自启命令是否指向源码态 python/pythonw 启动 main.py。"""
    if not cmd or not isinstance(cmd, str):
        return False
    try:
        tokens = [t.strip('"').strip("'") for t in shlex.split(cmd, posix=False) if t.strip()]
    except Exception:
        tokens = [t.strip('"').strip("'") for t in cmd.split() if t.strip()]
    if not tokens:
        return False
    exe_name = os.path.basename(tokens[0]).lower()
    if not _PYTHON_EXE_RE.match(exe_name):
        return False
    return any(os.path.basename(tok).lower() == "main.py" for tok in tokens[1:])

def _is_legacy_exe_launch_cmd(cmd: str) -> bool:
    """判断自启命令是否仍指向旧版主程序 BigFolderLauncher.exe。"""
    if not cmd or not isinstance(cmd, str):
        return False
    try:
        tokens = [t.strip('"').strip("'") for t in shlex.split(cmd, posix=False) if t.strip()]
    except Exception:
        tokens = [t.strip('"').strip("'") for t in cmd.split() if t.strip()]
    if not tokens:
        return False
    return os.path.basename(tokens[0]).lower() == "bigfolderlauncher.exe"

def heal_autostart_if_enabled() -> bool:
    """打包版启动自愈：若已开启自启但注册表仍指向源码 python ... main.py 或旧版 BigFolderLauncher.exe，则自动迁移为当前打包版。"""
    if not getattr(sys, "frozen", False):
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY_PATH,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            try:
                cur_val, _ = winreg.QueryValueEx(key, APP_NAME)
            except FileNotFoundError:
                return False
            if not cur_val:
                return False
            cur_str = str(cur_val)
            is_src_py = _is_source_python_launch_cmd(cur_str)
            is_legacy_exe = (
                _is_legacy_exe_launch_cmd(cur_str)
                and os.path.basename(sys.executable).lower() != "bigfolderlauncher.exe"
            )
            if not (is_src_py or is_legacy_exe):
                return False
            expected = get_launch_command()
            if cur_str.strip() == expected.strip():
                return False
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, expected)
            return True
    except Exception:
        return False

def set_autostart(enable: bool) -> bool:
    try:
        clean_legacy_autostart()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                cmd = get_launch_command()
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        print("Failed to set autostart:", e)
        return False
