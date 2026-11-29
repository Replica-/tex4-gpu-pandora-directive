"""Headless self-test suite. Runs in parallel, prints PASS/FAIL per check.

  python selftest.py            all checks (needs the "walk1" recording)
"""
import json
import os
import re
import subprocess
import sys
import time

SRC = os.path.dirname(os.path.abspath(__file__))
RUN = os.path.join(os.path.dirname(SRC), "run")
PROBES = os.path.join(RUN, "probes")
SHOTS = os.path.join(RUN, "shots")

ROUTE = [{"dur": 0.1, "raw": [184, 190]}, {"dur": 0.3}, {"dur": 0.1, "keys": [57]}, {"dur": 1.0},
         {"dur": 0.01, "patch": "mouse60"}, {"dur": 0.01, "wallcount": True}, {"shot": "0_start"},
         {"dur": 3, "keys": [17]}, {"dur": 2, "motion": [4, 0]}, {"dur": 2, "keys": [17]},
         {"dur": 1, "keys": [30]}, {"dur": 1, "keys": [32]}, {"dur": 2, "keys": [31]},
         {"dur": 2, "motion": [-4, 1]}, {"dur": 2, "keys": [17]}, {"shot": "1_end"}]
WAIT = [{"dur": 0.5}, {"shot": "1_end"}]
LOOK = [{"dur": 0.25, "motion": [-2, 0]}, {"dur": 0.05, "motion": [0, -1]}, {"dur": 0.3}, {"dur": 0.25, "buttons": 1},
        {"dur": 10}, {"dur": 2.5, "moveto": [48, 266]}, {"dur": 0.2, "buttons": 1}, {"dur": 1},
        {"dur": 2.5, "moveto": [165, 99]}, {"dur": 0.2, "buttons": 1}, {"dur": 8}, {"shot": "d_looked"}]
CLICK = [{"shot": "a_dialog"}, {"dur": 0.25, "motion": [-2, 0]}, {"dur": 0.05, "motion": [0, -1]}, {"dur": 0.3},
         {"shot": "a2_moved"}, {"dur": 0.25, "buttons": 1}, {"dur": 10}, {"shot": "b_room"},
         {"dur": 0.1, "keys": [57]}, {"dur": 3.0}, {"shot": "c_move"},
         {"winshot": os.path.join(SHOTS, "st_click_c_move_win.png")}, {"dur": 2, "keys": [17]}, {"dur": 0.5},
         {"shot": "d_walked"}, {"winshot": os.path.join(SHOTS, "st_click_d_walked_win.png")}]


# Live checks start from a fixed state (the start of the game, in the bedroom), not from the
# player's own saves in run/overlay: each gets a fresh copy of run/selftest_overlay.
START_OVERLAY = os.path.join(RUN, "selftest_overlay")


def start(args, tag):
    out = open(os.path.join(PROBES, f"st_{tag}.out"), "w")
    env = dict(os.environ, SDL_VIDEODRIVER="dummy")
    if "--replay" not in args:
        import shutil
        if not os.path.isdir(START_OVERLAY):
            raise SystemExit(f"missing {START_OVERLAY}: a write overlay at the start of the game "
                             "(e.g. a copy of run/overlay made before playing)")
        ov = os.path.join(RUN, f"selftest_overlay_{tag}")
        shutil.rmtree(ov, ignore_errors=True)
        shutil.copytree(START_OVERLAY, ov)
        args = [*args, "--overlay", ov]
    return subprocess.Popen([sys.executable, "run.py", *args], cwd=SRC, stdout=out, stderr=subprocess.STDOUT, env=env)


def log_lines(tag, name=None):
    p = os.path.join(RUN, f"log_{tag}.txt" if name is None else name)
    return open(p, encoding="utf-8").read().splitlines() if os.path.exists(p) else []


def profile_rows(path):
    rows = []
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            mt = re.match(r"\s+([\d.]+)s\s+([\d.]+) loops/s\s+([\d.]+) 3D fps\s+(\S+)", line)
            if mt:
                rows.append((float(mt[1]), float(mt[2]), float(mt[3]), mt[4]))
    return rows


def fast_stats(lines):
    ticks = [int(m[1]) for l in lines if (m := re.search(r"\[sec\].*ticks=(\d+)", l))][1:]
    watchdog = sum("fallback timeout" in l for l in lines)
    return ticks, watchdog


def stopped(tag):
    p = os.path.join(PROBES, f"st_{tag}.out")
    txt = open(p, encoding="utf-8", errors="replace").read() if os.path.exists(p) else ""
    m = re.search(r"stopped after [\d.]+s: (.*)", txt)
    return m[1] if m else "no result: " + txt[-300:]


def same_file(a, b):
    return os.path.exists(a) and os.path.exists(b) and open(a, "rb").read() == open(b, "rb").read()


def main():
    os.makedirs(PROBES, exist_ok=True)
    with open(os.path.join(PROBES, "st_route.json"), "w") as f:
        json.dump(ROUTE, f)
    with open(os.path.join(PROBES, "st_wait.json"), "w") as f:
        json.dump(WAIT, f)
    with open(os.path.join(PROBES, "st_look.json"), "w") as f:
        json.dump(LOOK, f)
    with open(os.path.join(PROBES, "st_click.json"), "w") as f:
        json.dump(CLICK, f)
    t0 = time.time()
    procs = {
        "boot": start(["--window", "--seconds", "40", "--profile", "--then", os.path.join(PROBES, "st_wait.json"),
                       "--tag", "st_boot"], "boot"),
        "room": start(["--replay", "walk1", "--then", os.path.join(PROBES, "st_route.json"), "--tag", "st_room",
                       "--profile", "--no-code-hooks"], "room"),
        "sound": start(["--window", "--seconds", "80", "--then", os.path.join(PROBES, "st_look.json"), "--then-at", "30",
                        "--tag", "st_sound", "--wav", os.path.join(RUN, "st_sound.wav")], "sound"),
        "click": start(["--window", "--seconds", "60", "--then", os.path.join(PROBES, "st_click.json"), "--then-at", "25",
                        "--tag", "st_click"], "click"),
        "det_a": start(["--replay", "walk1", "--then", os.path.join(PROBES, "st_wait.json"), "--tag", "st_det_a"], "det_a"),
        "det_b": start(["--replay", "walk1", "--then", os.path.join(PROBES, "st_wait.json"), "--tag", "st_det_b"], "det_b"),
    }
    for p in procs.values():
        p.wait(timeout=900)
    results = []

    # 1. boot in the live default mode (window, dummy video): --then only sets the tag here
    lines = log_lines("st_boot")
    ticks, watchdog = fast_stats(lines)
    avg = sum(ticks) / len(ticks) if ticks else 0
    why = stopped("boot")
    ok = why.startswith("time limit") and avg >= 110 and watchdog == 0
    results.append(("boot (live default mode, 40 s, no input)", ok,
                    f"{why}; ticks/s avg {avg:.0f} min {min(ticks) if ticks else 0}; async stops {watchdog}"))

    # 2. room route, counted slices with no code hooks (the live default), after an exact replay
    lines = log_lines("st_room")
    ticks, watchdog = fast_stats(lines)
    rows = []
    path = os.path.join(RUN, "profile_st_room.txt")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            mt = re.match(r"\s+([\d.]+)s\s+([\d.]+) loops/s\s+[\d.]+ 3D fps\s+13h\s+([\d.]+) MIPS", line)
            if mt:
                rows.append((float(mt[2]), float(mt[3])))
    rows = rows[1:]
    mips = [r[1] for r in rows]
    polls = [r[0] for r in rows]
    why = stopped("room")
    moved = not same_file(os.path.join(SHOTS, "st_room_0_start.png"), os.path.join(SHOTS, "st_room_1_end.png"))
    divides = sum("divide" in l for l in lines)
    avg_mips = sum(mips) / len(mips) if mips else 0
    ok = why == "probe script finished" and avg_mips >= 20 and moved and divides == 0 and watchdog == 0
    results.append(("room route (exact replay, then live default mode)", ok,
                    f"{why}; real MIPS avg {avg_mips:.0f} (about 1 M instructions per 3D frame); "
                    f"mouse polls/s avg {sum(polls) / len(polls) if polls else 0:.0f}; "
                    f"ticks/s avg {sum(ticks) / len(ticks) if ticks else 0:.0f}; "
                    f"view moved {moved}; divide faults {divides}; async stops {watchdog}"))

    # 2b. clicks and keys from a cold boot: click Yes, room loads, Space, walk
    sh = lambda n: os.path.join(SHOTS, f"st_click_{n}.png")
    clicked = not same_file(sh("a2_moved"), sh("b_room"))
    # what the window shows: with the GPU renderer (default) the game's own 3D view in
    # video memory stays blank, so its screenshots cannot show the walk
    walked = not same_file(sh("c_move_win"), sh("d_walked_win"))
    why = stopped("click")
    ok = why == "probe script finished" and clicked and walked
    results.append(("click + walk from cold boot (live default mode)", ok,
                    f"{why}; click loaded the room {clicked}; walking changed the view {walked}"))

    # 2c. sound: LOOK at the bed plays a voice line (digital) while MIDI music plays
    import wave
    rms_peak, notes = 0, 0
    wp = os.path.join(RUN, "st_sound.wav")
    if os.path.exists(wp):
        import numpy as np
        w = wave.open(wp)
        a = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
        sec = 44100 * 2
        rms_peak = max((float(np.sqrt((a[i:i + sec] ** 2).mean())) for i in range(0, len(a), sec)), default=0)
    out = open(os.path.join(PROBES, "st_sound.out"), encoding="utf-8", errors="replace").read()
    mt = re.search(r"\((\d+) note-ons\)", out)
    notes = int(mt[1]) if mt else 0
    irqs = re.search(r"sound: (\d+) SB IRQs", out)
    ok = rms_peak > 200 and notes > 20 and stopped("sound") == "probe script finished"
    results.append(("sound: voice line + MIDI music (LOOK at the bed)", ok,
                    f"{stopped('sound')}; loudest second RMS {rms_peak:.0f}; MIDI note-ons {notes}; "
                    f"SB IRQs {irqs[1] if irqs else 0}"))

    # 3. determinism: two exact replays end identically
    a, b = os.path.join(SHOTS, "st_det_a_1_end.png"), os.path.join(SHOTS, "st_det_b_1_end.png")
    ok = same_file(a, b) and stopped("det_a") == stopped("det_b") == "probe script finished"
    results.append(("determinism (two exact replays)", ok, f"identical end screens: {same_file(a, b)}"))

    print(f"self-test finished in {time.time() - t0:.0f} s")
    for name, ok, detail in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}\n        {detail}")
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)


if __name__ == "__main__":
    main()
