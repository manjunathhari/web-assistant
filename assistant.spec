# PyInstaller recipe for the Windows .exe:  pyinstaller assistant.spec
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules("uvicorn") + collect_submodules("assistant") + ["build", "multipart", "python_multipart"]

a = Analysis(
    ["run_assistant.py"],
    pathex=["."],
    datas=[("assistant/static", "assistant/static")],
    hiddenimports=hidden,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="WebAssistant", console=True, upx=False)
