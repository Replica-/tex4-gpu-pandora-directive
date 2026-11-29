"""Story overlay: path flags, good guy points, and labels on dialogue options.

Data: run/dialogue_effects.json (made by script_dis.py from CHARCODE.AP / ROOMCODE.AP):
for every dialogue menu, what each option does to the A/C path flags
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


def condition_hint(option):
    """For an option whose effect only happens under a condition: what it depends on, from the
    game's own event label when there is one (e.g. the +2 for offering Nilo his wallet comes
    with the event "+2 Nilo's wallet returned" -> "Nilo's wallet returned"). "" otherwise."""
    for e in option.get("effects", []):
        if e.get("conditions") and e.get("events"):
            label = e["events"][0]
            return label.split(" ", 1)[1] if label[:1] == "+" and " " in label else label
    return ""


class Story:
    def __init__(self, m):
        self.m = m
        self.menus = {}
        self.labels = []
        try:
            with open(DATA, encoding="utf-8") as f:
                d = json.load(f)
            self.event_labels = d.get("event_labels", [])
            cps = [cp for cp in d.get("choice_points", []) if cp.get("opcode") in ("34", "79")]
            # menus of one script chunk by offset, for following an option's "next menu" exits
            by_chunk = {}
            for cp in cps:
                by_chunk.setdefault((cp["file"], cp["chunk"]), {})[int(cp["offset"], 16)] = cp
            for cp in cps:
                chunk = by_chunk[(cp["file"], cp["chunk"])]
                key = (int(cp["offset"], 16), cp["operand_hex"])
                opts = {}
                for o in cp["options"]:
                    letters, pts = option_label(o.get("effects", []), o.get("summary") or "")
                    later = "" if (letters or pts) else self._later(chunk, o)
                    opts[o["option"]] = (letters, pts, o.get("summary") or "", later, condition_hint(o))
                self.menus[key] = opts
            self.complete = d.get("choice_points_total") == len(d.get("choice_points", []))
        except (OSError, ValueError, KeyError):
            self.event_labels = []

    complete = False

    @staticmethod
    def _later(chunk, option, limit=60):
        """Effects of the answers further down this option's branch (the menus it leads to,
        and the menus those lead to): -> "" (none), or path letters / "+N" (best points).
        Only effects without conditions count: a conditional one (e.g. the +2 for offering
        Nilo his wallet, reachable from every answer of his menu) would badge every answer."""
        seen, todo, letters, best = set(), [option], [], 0
        while todo and len(seen) < limit:
            o = todo.pop()
            for ex in o.get("exits", []):
                if not ex.startswith("menu@"):
                    continue
                off = int(ex[5:], 16)
                if off in seen or off not in chunk:
                    continue
                seen.add(off)
                for o2 in chunk[off]["options"]:
                    plain = [e for e in o2.get("effects", []) if not e.get("conditions")]
                    l2, p2 = option_label(plain, "")
                    letters += [c for c in l2 if c in "abc"]
                    best = max(best, p2)
                    todo.append(o2)
        out = "".join(dict.fromkeys(letters))
        return out + (f"+{best}" if best else "")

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
        """Options of the dialogue menu on screen: [(slot 0..2, game x, game y, letters, points,
        summary, later)]. letters/points: this answer's own effect; later: what answers
        further down its branch can do ("" = nothing anywhere down it)."""
        m = self.m
        mask = m.r8(OPT_MASK)
        if not mask:
            return []
        at = m.r32(MENU_AT)
        # answers on screen (mask), the menu opcode they came from, and that exact menu in the
        # data. (The script PC is not checked: it sits at the menu only for a moment, then the
        # interpreter runs other scripts, e.g. the scene's animation, while the answers show.)
        if not (0x1000 <= at < 0x05000000) or m.r8(at) not in (0x34, 0x79):
            return []
        opts = self.menus.get((at - m.r32(SCRIPT_BASE), m.read(at + 1, 6).hex()))
        if not opts:
            return []
        out = []
        for slot in range(3):
            if not mask >> slot & 1 or slot + 1 not in opts:
                continue
            letters, pts, summary, later, hint = opts[slot + 1]
            x, y = m.r16(SLOTS + 11 * slot), m.r16(SLOTS + 11 * slot + 2)
            out.append((slot, x, y, letters, pts, summary, later, hint))
        return out
