"""Input recording and deterministic replay.

In deterministic mode the machine clock is the instruction count divided by a fixed
rate (virtual instructions per second), so timer interrupts land on the same
instructions every run. Input is recorded per slice index and re-applied at the same
slice on replay, which reproduces the session exactly. The overlay folder (saves,
config) is snapshotted at record start and restored for each replay.
"""
import json
import os
import shutil

MOUSE_FIELDS = ("x", "y", "fx", "fy", "mx", "my", "buttons")


def snapshot_mouse(mouse):
    s = {k: mouse[k] for k in MOUSE_FIELDS if mouse.get(k) is not None}
    s["presses"] = list(mouse.get("presses", [0, 0, 0]))
    return s


class Recorder:
    def __init__(self, folder, overlay_root, meta):
        self.folder = folder
        if os.path.exists(folder):
            shutil.rmtree(folder)
        os.makedirs(folder)
        if os.path.isdir(overlay_root):
            shutil.copytree(overlay_root, os.path.join(folder, "overlay_start"))
        self.meta = dict(meta)
        self.f = open(os.path.join(folder, "input.jsonl"), "w", encoding="utf-8")
        self.last = None

    def record(self, slice_index, mouse, scans):
        snap = snapshot_mouse(mouse)
        ev = {}
        if snap != self.last:
            ev["m"] = snap
            self.last = snap
        if scans:
            ev["k"] = list(scans)
        if ev:
            ev["s"] = slice_index
            self.f.write(json.dumps(ev) + "\n")

    def close(self, end_slice):
        self.f.close()
        self.meta["end_slice"] = end_slice
        with open(os.path.join(self.folder, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(self.meta, f, indent=2)


class Player:
    def __init__(self, folder, replay_overlay):
        with open(os.path.join(folder, "meta.json"), encoding="utf-8") as f:
            self.meta = json.load(f)
        self.events = {}
        with open(os.path.join(folder, "input.jsonl"), encoding="utf-8") as f:
            for line in f:
                ev = json.loads(line)
                self.events.setdefault(ev["s"], []).append(ev)
        if os.path.exists(replay_overlay):
            shutil.rmtree(replay_overlay)
        start = os.path.join(folder, "overlay_start")
        if os.path.isdir(start):
            shutil.copytree(start, replay_overlay)
        else:
            os.makedirs(replay_overlay)
        self.scan_queue = []

    def time_of(self, slice_index):
        return slice_index * self.meta["slice"] / self.meta["vips"]

    @property
    def end_time(self):
        return self.time_of(self.meta["end_slice"])

    def apply_time(self, now, mouse):
        """Fast-mode replay: apply every event whose recorded game time has passed."""
        if not hasattr(self, "_order"):
            self._order = sorted(self.events)
            self._pos = 0
        while self._pos < len(self._order) and self.time_of(self._order[self._pos]) <= now:
            self.apply(self._order[self._pos], mouse)
            self._pos += 1

    def apply(self, slice_index, mouse):
        for ev in self.events.get(slice_index, ()):
            if "m" in ev:
                for k, v in ev["m"].items():
                    if k == "presses":
                        mouse["presses"] = list(v)
                    else:
                        mouse[k] = v
            if "k" in ev:
                self.scan_queue.extend(ev["k"])
