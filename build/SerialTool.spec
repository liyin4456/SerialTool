# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec：单文件、无控制台、带图标。
# 由 build.bat 调用：python -m PyInstaller build\SerialTool.spec --distpath dist --workpath .pyi-work

a = Analysis(
    ["../serial_tool/app.py"],
    pathex=[".."],
    binaries=[],
    datas=[
        ("../serial_tool/resources/app.ico", "serial_tool/resources"),
        ("../serial_tool/resources/chevron-*.png", "serial_tool/resources"),
    ],
    hiddenimports=["serial_tool"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SerialTool",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon="app.ico",
)
