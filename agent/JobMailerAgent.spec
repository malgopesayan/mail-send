# -*- mode: python ; coding: utf-8 -*-
# Build (on Windows, from the project root):   pyinstaller agent/JobMailerAgent.spec --noconfirm
# Result: dist/JobMailer Agent.exe  (one file, console window)
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas, binaries, hiddenimports = [], [], []
for pkg in ("selenium", "undetected_chromedriver", "certifi", "lxml", "bs4", "openai"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
# the worker is started as "JobMailer Agent.exe --worker ..." and imports these lazily
hiddenimports += collect_submodules("naukri_bot") + collect_submodules("agent") + ["setuptools", "distutils"]

a = Analysis(
    ["run_agent.py"],
    pathex=[".."],                     # so `naukri_bot` and `agent` are found next to this folder
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "firebase_admin", "google", "googleapiclient", "fastapi", "uvicorn"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="JobMailer Agent",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=True,                      # the window shows what the agent is doing; minimize it
)
