"""Find the game folder (the one with TEX4.EXE), or ask the user for it.

Order: the PANDORA_GAME environment variable, the folder saved in <run>/settings.json,
Steam (every library in libraryfolders.vdf, via the registry's Steam path), a few usual
install places, then a folder picker. The answer is checked (TEX4.EXE + room data) and
saved in settings.json. A folder that contains a TEX4 subfolder (e.g. "Tex Murphy 4")
is accepted too.
"""
import json
import os
import re
import string

EXE = "TEX4.EXE"
STEAM_DIR_NAMES = ("Tex Murphy 4", "Tex Murphy - The Pandora Directive", "The Pandora Directive")


def is_game_dir(d):
    return bool(d) and os.path.isfile(os.path.join(d, EXE)) and os.path.isfile(os.path.join(d, "R70VR.AP"))


def normalise(d):
    """A folder the user picked -> the game folder, or None."""
    if not d:
        return None
    d = os.path.abspath(d)
    for c in (d, os.path.join(d, "TEX4")):
        if is_game_dir(c):
            return c
    return None


def _settings_path(run_dir):
    return os.path.join(run_dir, "settings.json")


def load_settings(run_dir):
    try:
        with open(_settings_path(run_dir), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(run_dir, data):
    os.makedirs(run_dir, exist_ok=True)
    with open(_settings_path(run_dir), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def steam_libraries():
    roots = []
    try:
        import winreg
        for hive, key, name in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    roots.append(os.path.normpath(winreg.QueryValueEx(k, name)[0]))
            except OSError:
                pass
    except ImportError:
        pass
    roots += [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
    libs = []
    for r in roots:
        vdf = os.path.join(r, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                txt = open(vdf, encoding="utf-8", errors="replace").read()
                libs += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', txt)]
            except OSError:
                pass
        libs.append(r)
    for drive in string.ascii_uppercase[2:]:          # D:\SteamLibrary etc. on other drives
        libs.append(f"{drive}:\\SteamLibrary")
    seen, out = set(), []
    for l in libs:
        k = os.path.normcase(os.path.normpath(l))
        if k not in seen and os.path.isdir(l):
            seen.add(k)
            out.append(l)
    return out


def candidates():
    for lib in steam_libraries():
        common = os.path.join(lib, "steamapps", "common")
        for n in STEAM_DIR_NAMES:
            yield os.path.join(common, n, "TEX4")
            yield os.path.join(common, n)
        # any appmanifest that names the game
        sa = os.path.join(lib, "steamapps")
        try:
            for f in os.listdir(sa):
                if f.startswith("appmanifest_") and f.endswith(".acf"):
                    txt = open(os.path.join(sa, f), encoding="utf-8", errors="replace").read()
                    if "pandora" in txt.lower() or "tex murphy" in txt.lower():
                        m = re.search(r'"installdir"\s+"([^"]+)"', txt)
                        if m:
                            yield os.path.join(common, m[1], "TEX4")
                            yield os.path.join(common, m[1])
        except OSError:
            pass
    for base in (r"C:\GOG Games", r"C:\Program Files (x86)\GOG Galaxy\Games", r"C:\Games"):
        if os.path.isdir(base):
            for n in os.listdir(base):
                if "pandora" in n.lower() or "tex murphy" in n.lower():
                    yield os.path.join(base, n, "TEX4")
                    yield os.path.join(base, n)


def ask_user(initial=None):
    """Folder picker (Tk). Returns a valid game folder or None (cancelled)."""
    import splash
    splash.close()                     # the EXE's splash (also Tk) must not cover the dialog
    import tkinter as tk
    from tkinter import filedialog, messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        messagebox.showinfo("Pandora Directive",
                            "The Pandora Directive was not found.\n\nChoose the game's folder: the one with "
                            "TEX4.EXE (for Steam: ...\\steamapps\\common\\Tex Murphy 4\\TEX4).", parent=root)
        while True:
            d = filedialog.askdirectory(title="Choose the Pandora Directive folder (with TEX4.EXE)",
                                        initialdir=initial or "C:\\", mustexist=True, parent=root)
            if not d:
                return None
            g = normalise(d)
            if g:
                return g
            if not messagebox.askretrycancel("Pandora Directive",
                                             f"No TEX4.EXE with the game's data in:\n{d}\n\nChoose another folder?",
                                             parent=root):
                return None
    finally:
        root.destroy()


def find_game_dir(run_dir, interactive=True):
    """-> the game folder, or None (not found and not chosen)."""
    env = normalise(os.environ.get("PANDORA_GAME"))
    if env:
        return env
    st = load_settings(run_dir)
    saved = normalise(st.get("game_dir"))
    if saved:
        return saved
    for c in candidates():
        g = normalise(c)
        if g:
            st["game_dir"] = g
            save_settings(run_dir, st)
            return g
    if not interactive:
        return None
    g = ask_user()
    if g:
        st["game_dir"] = g
        save_settings(run_dir, st)
    return g
