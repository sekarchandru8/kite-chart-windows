# PyInstaller recipe for "Kite Chart.exe" (run by build.ps1).
import os

ROOT = os.path.dirname(SPECPATH)
APP = os.path.join(ROOT, "app")
CORE = os.path.join(ROOT, "kitecore")

datas = [
    (os.path.join(APP, "templates"), "templates"),
    (os.path.join(APP, "static"), "static"),
    (os.path.join(SPECPATH, "icon.ico"), "."),
    (os.path.join(ROOT, "LICENSE"), "."),
    (os.environ["KITE_BUILD_JSON"], "."),
    (os.environ["KITE_LICENSES"], "."),
    # The Floorplan tab checks the program against its own sources.
    (os.path.join(APP, "kitedesktop.py"), "source/app"),
    (os.path.join(APP, "kitechart", "*.py"), "source/app/kitechart"),
    (os.path.join(CORE, "src", "*.rs"), "source/kitecore/src"),
]

a = Analysis(
    [os.path.join(APP, "kitedesktop.py")],
    pathex=[APP],
    datas=datas,
    hiddenimports=["kitecore", "keyring.backends.Windows", "win32ctypes.pywin32.win32cred",
                   "webview.platforms.winforms", "webview.platforms.edgechromium"],
    excludes=["tkinter", "PIL", "maturin", "setuptools", "pip"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="Kite Chart",
          icon=os.path.join(SPECPATH, "icon.ico"), console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Kite Chart", upx=False)
