"""The packaged EXE's splash screen (PyInstaller's, shown by the launcher before Python
starts): status text while the game starts, closed when the game window opens.
No-ops when not running from the EXE."""
import os

try:
    import pyi_splash          # only inside a PyInstaller build with a splash screen
except ImportError:
    pyi_splash = None


def _alive():
    try:
        return pyi_splash is not None and pyi_splash.is_alive()
    except Exception:
        return False


def first_start():
    """True while numba has not cached the renderer yet (the slow first start)."""
    # numba caches next to the sources when it can write there (the EXE's _internal
    # folder), else in NUMBA_CACHE_DIR
    here = os.path.dirname(os.path.abspath(__file__))
    for d in (os.path.join(here, "__pycache__"), os.environ.get("NUMBA_CACHE_DIR")):
        if d and os.path.isdir(d):
            for _root, _dirs, files in os.walk(d):
                if any(f.startswith("native") and f.endswith(".nbi") for f in files):
                    return False
    return True


def status(text):
    if _alive():
        try:
            pyi_splash.update_text(text)
        except Exception:
            pass


def renderer_step(what):
    if first_start():
        status(f"First start: preparing the renderer (about a minute): {what}...")
    else:
        status(f"Loading the renderer: {what}...")


def close():
    if _alive():
        try:
            pyi_splash.close()
        except Exception:
            pass
