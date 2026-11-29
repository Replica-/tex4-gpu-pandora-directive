# PyInstaller build of dist\Pandora\Pandora.exe (run by build_exe.cmd).
# A folder build with Python, numba, Unicorn and OpenGL inside, a splash screen shown by
# the launcher while the game starts, and src\*.py shipped as data (numba's cache needs
# the source files).
import glob
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(SPECPATH)
SRC = os.path.join(ROOT, "src")

datas = [(f, ".") for f in glob.glob(os.path.join(SRC, "*.py"))]
binaries, hiddenimports = [], []
for pkg in ("unicorn", "capstone", "moderngl", "glcontext", "sounddevice", "_sounddevice_data"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += collect_submodules("numba") + collect_submodules("llvmlite")

a = Analysis([os.path.join(SRC, "pandora_main.py")], pathex=[SRC], binaries=binaries,
             datas=datas, hiddenimports=hiddenimports)
splash = Splash(os.path.join(ROOT, "build", "splash.png"), binaries=a.binaries, datas=a.datas,
                text_pos=(24, 198), text_size=10, text_color="#c8cde0", minify_script=True,
                always_on_top=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, splash, [], exclude_binaries=True, name="Pandora", console=False)
coll = COLLECT(exe, a.binaries, a.datas, splash.binaries, name="Pandora")
