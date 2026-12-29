# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['main.py'],
    pathex=[
        '.',
        # 不要把 'stacky' 加进来：否则 stacky/widgets/__init__.py 会被识别成
        # 顶层 widgets 包，和 stacky/widgets/widgets.py 模块同名冲突。
        'stacky/core',
        'stacky/widgets',
        'stacky/media',
        'stacky/services',
        'stacky/ui',
        'stacky/utils',
    ],
    binaries=[],
    datas=[],
    hiddenimports=[
        'weather_service',
        'weather_widget',
        'desktop_widgets',
        'everything_widget',
        'layout_scale',
        'usage_tracker',
        'battery_protocols',
        'peripheral_battery',
        'home_cards',
        'taskbar_battery',
        'media_service',
        'player_seek',
        'uiautomation',
        'comtypes',
        'comtypes.client',
        'comtypes.gen',
        'comtypes.gen.stdole',
        'comtypes.gen.UIAutomationClient',
        'comtypes.gen._944DE083_8FB8_45CF_BCB7_C477ACB2F897_0_1_0',
        'comtypes.gen._00020430_0000_0000_C000_000000000046_0_2_0',
        'win32gui',
        'win32process',
        'everything_ipc',
        'update_service',
        'search_utils',
        'file_shelf',
        'web_dialog',
        'legacy_migrator',
        'asset_migrator',
        'grid_snap',
        'autostart_utils',
        'psutil',
        'pypinyin',
        'winrt.windows.media.control',
        'winrt.windows.storage.streams',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
import os

pyz = PYZ(a.pure)

version_file = os.path.join('build', 'version_info.txt')
icon_file = os.path.join('.cache_icons', 'app_icon.ico')

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Stacky',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=version_file if os.path.exists(version_file) else None,
    icon=[icon_file] if os.path.exists(icon_file) else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Stacky',
)
