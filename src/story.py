"""Story overlay: path flags, good guy points, and labels on dialogue options.

Data: run/dialogue_effects.json (made by script_dis.py from CHARCODE.AP / ROOMCODE.AP):
for each dialogue menu with story effects, what each option does to the A/C path flags
and the good guy points. Variables are the game's script bytes var[i] = 0x2E07B6 + i.

Path rule (the game's Alt+J K Y debug screen, 0x21C32F): C flag == 4 -> B, C >= 3 -> C,
A >= 2 and points (+2 each for the wallet / orphanage letter bonus) >= 10 -> A, else B.
"""
import json
import os

A_FLAG, C_FLAG, POINTS, EVENTS = 0x2E07B7, 0x2E07B8, 0x2E09C5, 0x2E09F6
WALLET, LETTER = 0x2E0B72, 0x2E0B75
SCRIPT_BASE, SCRIPT_PC, MENU_AT, OPT_MASK = 0x2B1CD6, 0x2E03E0, 0x2E04C8, 0x2B1CCE
SLOTS = 0x2B1CE2                   # 3 records of 11 bytes: u16 x, u16 y, ...

DATA = os.path.join(os.environ.get("PANDORA_RUN") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run"), "dialogue_effects.json")


def option_label(effects, summary):
    """-> (path letters, points) for one option, e.g. ("c", 0) or ("", 1)."""
    letters, pts = [], 0
    for e in effects:
        var, op, val = e.get("var"), e.get("op"), e.get("value")
        if var == "A":
            letters.append("a" if (op == "set" and val) or (op == "add" and val > 0) else "b")
        elif var == "C":
            letters.append("b" if op == "set" and val == 4 else "c")
        elif var == "points" and op == "add":
            pts += val
    out = "".join(dict.fromkeys(letters))
    if summary and "[if" in summary:
        out += "*" if out or pts else ""
    return out, pts


class Story:
    def __init__(self, m):
        self.m = m
        self.menus = {}
        self.labels = []
        try:
            with open(DATA, encoding="utf-8") as f:
                d = json.load(f)
            self.event_labels = d.get("event_labels", [])
            for cp in d.get("choice_points", []):
                if cp.get("opcode") not in ("34", "79"):
                    continue
                key = (int(cp["offset"], 16), cp["operand_hex"])
                self.menus[key] = {o["option"]: (*option_label(o.get("effects", []), o.get("summary") or ""),
                                                 o.get("summary") or "")
                                   for o in cp["options"]}
        except (OSError, ValueError, KeyError):
            self.event_labels = []

    def state(self):
        m = self.m
        a, c, pts = m.r8(A_FLAG), m.r8(C_FLAG), m.r8(POINTS)
        bonus = (2 if m.r8(WALLET) == 0 else 0) + (2 if m.r8(LETTER) == 0 else 0)
        if c == 4:
            path = "B"
        elif c >= 3:
            path = "C"
        elif a >= 2 and pts + bonus >= 10:
            path = "A"
        else:
            path = "B"
        ev = m.r16(EVENTS)
        earned = [self.event_labels[i] for i in range(len(self.event_labels)) if ev >> i & 1]
        return {"A": a, "C": c, "points": pts, "path": path, "events": earned}

    def menu(self):
        """Options of the dialogue menu on screen: [(slot 0..2, game x, game y, letters, points, summary)]."""
        m = self.m
        mask = m.r8(OPT_MASK)
        if not mask:
            return []
        at = m.r32(MENU_AT)
        if not (0x1000 <= at < 0x05000000) or m.r8(at) not in (0x34, 0x79) or m.r32(SCRIPT_PC) != at + 7:
            return []
        opts = self.menus.get((at - m.r32(SCRIPT_BASE), m.read(at + 1, 6).hex()))
        if not opts:
            return []
        out = []
        for slot in range(3):
            if not mask >> slot & 1 or slot + 1 not in opts:
                continue
            letters, pts, summary = opts[slot + 1]
            if not letters and not pts:
                continue
            x, y = m.r16(SLOTS + 11 * slot), m.r16(SLOTS + 11 * slot + 2)
            out.append((slot, x, y, letters, pts, summary))
        return out
