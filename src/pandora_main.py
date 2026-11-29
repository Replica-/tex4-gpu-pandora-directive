"""Entry point of the packaged game (Pandora.exe, built by build_exe.cmd).

Self-contained: everything the game writes (the write overlay with saves and settings,
logs, screenshots, recordings, the story overlay data, settings.json with the game
folder) goes to a "run" folder next to the EXE. The game folder is found (Steam, usual
install places) or asked for once (see gamepath.py).

Without arguments it starts the game window (GPU renderer at 2x with the game's own
polygon fillers off: run.py's default). Arguments are passed to run.py (Pandora.exe --help), e.g.
  Pandora.exe --window --scale 1 --gpu 0    the game's own renderer, no GPU
  Pandora.exe --game "E:\\Games\\TEX4"       use this game folder (saved for next time)
"""
import os
import sys


def main():
    frozen = getattr(sys, "frozen", False)
    here = os.path.dirname(sys.executable if frozen else os.path.abspath(__file__))
    run_dir = os.environ.get("PANDORA_RUN") or os.path.join(here if frozen else os.path.dirname(here), "run")
    os.makedirs(run_dir, exist_ok=True)
    os.environ["PANDORA_RUN"] = run_dir
    os.environ.setdefault("NUMBA_CACHE_DIR", os.path.join(run_dir, "numba_cache"))
    import splash
    splash.status("Starting...")
    if os.environ.get("PANDORA_SMOKETEST"):      # CI self-check without the game
        splash.close()
        import smoketest
        sys.exit(smoketest.main(run_dir))
    import faulthandler                # a native crash writes the Python stack here
    _fh = open(os.path.join(run_dir, "faulthandler.txt"), "w")
    faulthandler.enable(_fh)
    if len(sys.argv) == 1:
        sys.argv += ["--window", "--scale", "1"]      # GPU renderer by default (run.py)
    try:
        import run
        run.main()
        splash.close()
    except SystemExit as e:
        splash.close()
        if frozen and e.code not in (None, 0) and isinstance(e.code, str):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, e.code, "Pandora Directive", 0x30)
        raise
    except BaseException:
        splash.close()
        import traceback
        txt = traceback.format_exc()
        crash = os.path.join(run_dir, "crash.txt")
        with open(crash, "w", encoding="utf-8") as f:
            f.write(txt)
        if frozen:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, txt[-1500:] + "\n\n(also in " + crash + ")",
                                             "Pandora Directive", 0x10)
        raise


if __name__ == "__main__":
    main()
