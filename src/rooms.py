"""Visit 3D rooms headless by editing the start save, capture draw lists, compare GPU vs game.

The current room number is byte 330 of GAMES/SAVEGAME.000 (the game loads it at boot):
each room gets its own overlay copy with that byte changed (run/ov_rooms/rNN; the normal
run/overlay is never touched). Route: start click, wait, movement mode, turn, tilt, turn.

  python rooms.py                 all rooms with an R##VR.AP, 4 at a time
  python rooms.py 1 2 3 --jobs 2  some rooms
  python rooms.py --report        compare captured frames (GPU vs game), per room
"""
import argparse
import collections
import glob
import json
import os
import pickle
import re
import shutil
import subprocess
import sys

SRC = os.path.dirname(os.path.abspath(__file__))
RUN = os.path.join(os.path.dirname(SRC), "run")
GAME_DIR = r"D:\SteamLibrary\steamapps\common\Tex Murphy 4\TEX4"
ROOM_BYTE = 330
SECONDS = 75

ROUTE = [{"dur": 0.25, "motion": [-2, 0]}, {"dur": 0.05, "motion": [0, -1]}, {"dur": 0.3},
         {"dur": 0.25, "buttons": 1}, {"dur": 20}, {"shot": "a"},
         {"dur": 0.1, "keys": [57]}, {"dur": 3.0}, {"dur": 4, "motion": [3, 0]},
         {"dur": 0.6, "motion": [0, -2]}, {"dur": 4, "motion": [-3, 0]}, {"dur": 0.6, "motion": [0, 4]},
         {"dur": 3, "motion": [3, 0]}, {"dur": 2, "keys": [17]}, {"shot": "b"}]


# for rooms that open with a conversation: pick the first answer a few times first
def talk_route(rounds=4):
    return ROUTE[:5] + [{"dur": 2.5, "moveto": [560, 388]}, {"dur": 0.2, "buttons": 1}, {"dur": 15}] * rounds + ROUTE[5:]


def rooms_available():
    return sorted(int(m[1]) for f in os.listdir(GAME_DIR) if (m := re.match(r"R(\d+)VR\.AP$", f, re.I)))


LIVE = False      # --live: the default play setup (GPU renderer, widescreen), no capture


def live_route():
    """ROUTE with window screenshots (what the player sees) instead of screen dumps."""
    out = []
    for st in ROUTE:
        if "shot" in st:
            out.append({"winshot": os.path.join(RUN, "shots", f"live_TAG_{st['shot']}.png")})
        else:
            out.append(st)
    return out


def start(n):
    ov = os.path.join(RUN, "ov_rooms", f"r{n:02d}")
    shutil.rmtree(ov, ignore_errors=True)
    shutil.copytree(os.path.join(RUN, "overlay"), ov)
    p = os.path.join(ov, "C", "TEX4", "GAMES", "SAVEGAME.000")
    d = bytearray(open(p, "rb").read())
    d[ROOM_BYTE] = n
    open(p, "wb").write(d)
    tag = f"room{n:02d}"
    shutil.rmtree(os.path.join(RUN, f"draws_{tag}"), ignore_errors=True)
    out = open(os.path.join(RUN, "probes", f"{tag}.out"), "w")
    if LIVE:
        route = os.path.join(RUN, "probes", f"rooms_live_{tag}.json")
        with open(route, "w") as f:
            json.dump(json.loads(json.dumps(live_route()).replace("TAG", tag)), f)
        env = dict(os.environ, PANDORA_HIDDEN="1")
        env.pop("SDL_VIDEODRIVER", None)
        return subprocess.Popen([sys.executable, "run.py", "--window", "--seconds", str(SECONDS), "--overlay", ov,
                                 "--then", route, "--then-at", "25", "--tag", tag],
                                cwd=SRC, stdout=out, stderr=subprocess.STDOUT, env=env)
    env = dict(os.environ, SDL_VIDEODRIVER="dummy")
    return subprocess.Popen([sys.executable, "run.py", "--window", "--widescreen", "off", "--seconds", str(SECONDS),
                             "--overlay", ov, "--then", os.path.join(RUN, "probes", "rooms_route.json"),
                             "--then-at", "25", "--tag", tag, "--capture-draws", "12", "--capture-every", "20"],
                            cwd=SRC, stdout=out, stderr=subprocess.STDOUT, env=env)


def visit(rooms, jobs, talk=0):
    with open(os.path.join(RUN, "probes", "rooms_route.json"), "w") as f:
        json.dump(talk_route(talk) if talk else ROUTE, f)
    pending, running = list(rooms), []
    while pending or running:
        while pending and len(running) < jobs:
            n = pending.pop(0)
            running.append((n, start(n)))
        n, p = running.pop(0)
        p.wait()
        txt = open(os.path.join(RUN, "probes", f"room{n:02d}.out"), errors="replace").read()
        m = re.search(r"stopped after [\d.]+s: (.*)", txt)
        if LIVE:
            log = os.path.join(RUN, f"log_room{n:02d}.txt")
            lt = open(log, errors="replace").read() if os.path.exists(log) else ""
            errs = lt.count("[gpu] render error")
            fps = [float(x) for x in re.findall(r"\[gpu\] ([\d.]+) fps", lt)]
            print(f"room {n:2d}: {m[1] if m else 'no result'}; GPU errors {errs}; "
                  f"GPU fps max {max(fps) if fps else 0:.0f}" + ("  <-- ERRORS" if errs else ""), flush=True)
            continue
        nf = len(glob.glob(os.path.join(RUN, f"draws_room{n:02d}", "*.pkl")))
        print(f"room {n:2d}: {m[1] if m else 'no result'}; {nf} frames captured", flush=True)


def report(rooms):
    import numpy as np
    from gpu_render import GpuRenderer
    from gpu_compare import soft_frame, near_match, to_rgb
    import pygame
    r = GpuRenderer()
    worst = []
    for n in rooms:
        files = sorted(glob.glob(os.path.join(RUN, f"draws_room{n:02d}", "*.pkl")))
        if not files:
            print(f"room {n:2d}: no frames")
            continue
        types = collections.Counter()
        scores = []
        for f in files:
            d = pickle.load(open(f, "rb"))
            v = d["view"]
            for rec in d["draws"]:
                types[(rec["type"], "sprite" if "sprite" in rec else rec["site"])] += 1
            img = r.render(d["draws"], d["textures"], v["pitch"] // d["scale"], v["h"], scale=1)
            soft = soft_frame(d)
            near = near_match(soft, img)
            scores.append((near.mean(), f, d, img, soft, near))
        s = min(scores, key=lambda t: t[0])
        worst.append((s[0], n))
        known = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17}
        odd = sorted({t for t, _ in types if t not in known})
        print(f"room {n:2d}: {len(files)} frames, near-match mean {np.mean([t[0] for t in scores]) * 100:.1f}% "
              f"min {s[0] * 100:.1f}%; types {sorted({t for t, _ in types})}" + (f"  UNKNOWN {odd}" if odd else ""))
        _, f, d, img, soft, near = s
        a, b = to_rgb(soft, d["palette"]), to_rgb(img, d["palette"])
        diff = np.zeros_like(a)
        diff[~near] = (255, 0, 255)
        out = np.concatenate([a, b, diff], axis=1)
        pygame.image.save(pygame.surfarray.make_surface(out.swapaxes(0, 1)),
                          os.path.join(RUN, "shots", f"rooms_cmp_{n:02d}.png"))
    print("worst rooms:", ", ".join(f"{n} ({s * 100:.1f}%)" for s, n in sorted(worst)[:8]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rooms", nargs="*", type=int)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--talk", type=int, default=0, metavar="N", help="first pick the first answer N times (opening conversations)")
    ap.add_argument("--live", action="store_true",
                    help="play setup (GPU renderer, widescreen, hidden window): report GPU errors, window screenshots")
    a = ap.parse_args()
    global LIVE
    LIVE = a.live
    rooms = a.rooms or rooms_available()
    if a.report:
        report(rooms)
    else:
        global SECONDS
        if a.talk:
            SECONDS = 75 + 18 * a.talk
        visit(rooms, a.jobs, a.talk)


if __name__ == "__main__":
    main()
