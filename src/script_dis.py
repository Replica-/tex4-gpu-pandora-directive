"""Disassembler for Tex Murphy: The Pandora Directive script bytecode (CHARCODE.AP / ROOMCODE.AP).

File format (.AP): u16 count, then count u32 absolute offsets; chunk k spans offs[k]..offs[k+1].
Script chunk: u16 entry_count, u16 code_start, 12 bytes zero, u16 entry[entry_count] (offsets
from chunk start, 0xFFFF = unused), then an ASCIIZ string pool, then bytecode from code_start to
the end. The interpreter (TEX4.EXE 0x2146D8) keeps the absolute PC in [0x2E03E0] and the loaded
chunk's base in [0x2B1CD6] (a 0x55F0-byte buffer); every jump/string operand is a u16 offset
from that base. Opcodes are one byte, operands little-endian, lengths in OPS below (all 0x93
opcodes were read off the handlers; a linear sweep of every chunk lands exactly on all entry
points and on the chunk end, so the lengths are consistent).

Script variables: byte var[i] at 0x2E07B6 + i (i = u16 operand). Story ones:
  var[1]   A path flag      var[2]   C path flag      var[0x20F] good guy points
  var[0x240..0x241] good-guy event bitset (bit n = label n of the debug screen)
  var[0x3BC] wallet found  var[0x3BF] orphanage letter found
Word var w[i] at 0x2E0A41 + 2*i (w[0] = item/topic id picked during a conversation).

Dialogue: MENU (0x34, or 0x79 for the variant UI) has three u16 string offsets, one per
response slot (an empty string = slot not shown; a "^N" prefix sets the slot's kind N). The
handler stores the opcode address in [0x2E04C8], runs the modal choice loop and leaves the
answer in byte [0x2E051C]: 1..3 = response slot, 4/6 = the ASK/OFFER buttons, 7 = an item or
topic (its id goes to w[0]). The script then branches with IFCHOICE (0x38 n L). RET (0x39)
jumps to [0x2E04C8], i.e. back to the menu opcode, which redisplays the menu (GOSUB 0x41 uses
the same single return slot).

Runtime check (probe run): [0x2B1CD6] = 0x6FBA0 in this emulator and held a byte-exact copy of
ROOMCODE chunk 70 while the PC [0x2E03E0] stepped through it.

Endgame (CHARCODE 52): points += 2 for each of objects 285 (wallet) / 288 (letter) whose state is
not 1 or 2; then C == 4 / C == 5 give two separate endings; A == 2 and points >= 10 gives A;
otherwise B.

Usage:
  python script_dis.py                     write ../run/dialogue_effects.json
  python script_dis.py --list CHARCODE 7   disassemble one chunk
"""
import argparse
import json
import os
import struct

_RUN = os.environ.get("PANDORA_RUN") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "run")
GAME_DIR = os.environ.get("PANDORA_GAME") or __import__("gamepath").find_game_dir(_RUN, interactive=False) or ""
OUT_JSON = os.path.join(_RUN, "dialogue_effects.json")

VAR_BASE = 0x2E07B6
STORY_VARS = {1: "A", 2: "C", 0x20F: "points", 0x240: "events_lo", 0x241: "events_hi",
              0x3BC: "wallet_found", 0x3BF: "letter_found"}
EVENT_LABELS = ["+2 Nilo's wallet returned", "+2 Orphanage letter mailed", "+3 Louie paid back",
                "+1 Rook paid back", "+1 Rook, would like to pay", "+1 Rook given compliment",
                "+1 Clint given business", "+1 Zack paid immediately",
                "+1 Lucia, introduced self immediately", "+1 Landlady, brass tacks",
                "+1 Archie warned, Bermuda", "+1 Regan turned down (sauna)",
                "+1 Regan turned down (room)"]

# operand kinds: b = u8, sb = s8, w = u16, sw = s16, v = byte-var index (u16), L = jump target
# (u16 offset from base), S = string offset (u16 from base), x = raw bytes
OPS = {
    0x00: ("END", ""),            # stop script ([0x2E051B]=1)
    0x01: ("TEXT", "S"),          # narration/description text
    0x02: ("OP02", ""),
    0x03: ("IFVERB1", "L"),       # jump if current action [0x2E0586]==1
    0x04: ("IFFLAG51E", "L"),     # jump if [0x2E051E] != 0
    0x05: ("IFVERB2", "L"),
    0x06: ("IFVERB4", "L"),
    0x07: ("IFVERB40", "L"),
    0x08: ("IFVERB10", "L"),
    0x09: ("IFVERB8", "L"),
    0x0A: ("MSG", "S"),
    0x0B: ("OP0B", "b"),
    0x0C: ("SET", "v b"),         # var[v] = b
    0x0D: ("IFEQ", "v b L"),      # if var[v] == b goto L
    0x0E: ("GOTO", "L"),
    0x0F: ("OP0F", "w w w w"),
    0x10: ("SETOBJ", "w b"),
    0x11: ("IFOBJ", "sw b L"),    # if obj[w] (0x2E0A55) == b goto L
    0x12: ("NOP12", ""),
    0x13: ("VIDEO13", "b b b"),
    0x14: ("VIDEO14", "b b"),
    0x15: ("IFITEM", "b w L"),
    0x16: ("IFNOITEM", "b L"),
    0x17: ("OP17", "b"),
    0x18: ("OP18", "w L"),
    0x19: ("OP19", ""),
    0x1A: ("IFINRECT", "w w w w L"),
    0x1B: ("OP1B", "b b w"),
    0x1C: ("OP1C", ""),
    0x1D: ("INV1D", "b b"),
    0x1E: ("OP1E", "b w"),
    0x1F: ("OP1F", "b w L"),
    0x20: ("SET167D", "b b"),
    0x21: ("IFVERB20", "L"),
    0x22: ("OP22", "b b"),
    0x23: ("OP23", "b"),
    0x24: ("OP24", "b b"),
    0x25: ("OP25", ""),
    0x26: ("ADDCASH", "w"),       # [0x2E1747] += w
    0x27: ("OP27", "w w b w"),
    0x28: ("OP28", "b"),
    0x29: ("SUBCASH", "w"),
    0x2A: ("OP2A", ""),
    0x2B: ("OP2B", "b"),
    0x2C: ("OP2C", ""),
    0x2D: ("OP2D", ""),
    0x2E: ("IF1079", "b b L"),
    0x2F: ("OP2F", "b w w"),
    0x30: ("OP30", "w w w"),
    0x31: ("OP31", ""),
    0x32: ("TEXT1", "S"),
    0x33: ("OP33", "b"),
    0x34: ("MENU", "S S S"),      # dialogue choice: three response strings
    0x35: ("OP35", "w"),
    0x36: ("OP36", "b"),
    0x37: ("IFCASH", "w L"),
    0x38: ("IFCHOICE", "b L"),    # if [0x2E051C] == b goto L
    0x39: ("RET", ""),            # PC = [0x2E04C8] (back to menu / after GOSUB)
    0x3A: ("OP3A", ""),           # var[0] = f(w[0])
    0x3B: ("OP3B", "b sb"),
    0x3C: ("OP3C", "b"),
    0x3D: ("SETW", "w w"),        # w[i] = value
    0x3E: ("IFEQW", "w sw L"),    # if w[i] == value goto L
    0x3F: ("IFOBJZ", "sw L"),     # if obj[w] == 0 goto L
    0x40: ("OP40", "b"),
    0x41: ("GOSUB", "L"),
    0x42: ("IF167D", "b b L"),
    0x43: ("OP43", ""),
    0x44: ("OP44", "b"),
    0x45: ("OP45", "b"),
    0x46: ("RESTART", "b"),
    0x47: ("QUIT", ""),
    0x48: ("IFNE", "v b L"),      # if var[v] != b goto L
    0x49: ("ADDSCORE", "sb"),     # [0x2E1745] += sb
    0x4A: ("OP4A", "b b"),
    0x4B: ("OP4B", ""),
    0x4C: ("OP4C", "sw"),
    0x4D: ("IFITEMRANGE", "b w w L"),
    0x4E: ("CLIP", "b w S"),     # play talking clip w of actor b, subtitle string S
    0x4F: ("IFINRECT2", "w w w w L"),
    0x50: ("OP50", "b L"),
    0x51: ("OP51", "b"),
    0x52: ("OP52", ""),
    0x53: ("OP53", ""),
    0x54: ("OP54", "b"),
    0x55: ("OP55", "w w"),
    0x56: ("OP56", ""), 0x57: ("OP57", ""), 0x58: ("OP58", ""), 0x59: ("OP59", ""),
    0x5A: ("IFNEAR", "sw sw sw L"),
    0x5B: ("OP5B", ""),
    0x5C: ("IF164B", "b b L"),
    0x5D: ("IF1664", "b b L"),
    0x5E: ("OP5E", "b b"),
    0x5F: ("SET1664", "b b"),
    0x60: ("OP60", "b"), 0x61: ("OP61", "b"), 0x62: ("OP62", "b"),
    0x63: ("IF63", "L"),
    0x64: ("OP64", "w"), 0x65: ("OP65", "w"),
    0x66: ("ADD", "v sb"),        # var[v] += sb
    0x67: ("OP67", "w"),
    0x68: ("ZEROCASH", ""),
    0x69: ("OP69", "b sw sw w"),
    0x6A: ("OP6A", "b w L"),
    0x6B: ("OP6B", ""), 0x6C: ("OP6C", ""),
    0x6D: ("OP6D", "b b"),
    0x6E: ("IF10DE", "b b L"),
    0x6F: ("OP6F", "sw sw w b w"),
    0x70: ("OP70", "w"),
    0x71: ("OP71", "b w w"),
    0x72: ("IFN63", "L"),
    0x73: ("OP73", "w"), 0x74: ("OP74", "w"),
    0x75: ("IFGT", "v b L"),      # if var[v] > b goto L
    0x76: ("IFLT", "v b L"),      # if var[v] < b goto L
    0x77: ("IFBOX", "b w w w w w w L"),
    0x78: ("RAND", "w w v"),      # var[v] = lo + rand % (hi - lo)
    0x79: ("MENU2", "S S S"),
    0x7A: ("OP7A", "L"),
    0x7B: ("IFITEM2", "b w L"),
    0x7C: ("OP7C", ""), 0x7D: ("OP7D", ""), 0x7E: ("OP7E", ""),
    0x7F: ("OP7F", "b"),
    0x80: ("OP80", ""), 0x81: ("OP81", ""),
    0x82: ("COPY", "v v"),        # var[a] = var[b]
    0x83: ("ADD7C9A", "b b"),
    0x84: ("IF7C9A", "b b L"),
    0x85: ("SET7C9A", "b b"),
    0x86: ("OP86", ""),
    0x87: ("OP87", "w"),
    0x88: ("OP88", "b x10"),
    0x89: ("OP89", "b L"),
    0x8A: ("OP8A", ""),
    0x8B: ("OP8B", "b"),
    0x8C: ("ADDSCORE2", "sb"),
    0x8D: ("OR", "v b"),          # var[v] |= b
    0x8E: ("OP8E", "b sb"),
    0x8F: ("OP8F", "b L"),
    0x90: ("OP90", ""),
    0x91: ("OP91", "b"),
    0x92: ("OP92", "b"),
}
SIZES = {"b": 1, "sb": 1, "w": 2, "sw": 2, "v": 2, "L": 2, "S": 2}


def kinds(op):
    return [k for k in OPS[op][1].split() if k]


def op_len(op):
    n = 1
    for k in kinds(op):
        n += int(k[1:]) if k.startswith("x") else SIZES[k]
    return n


COND = {0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0D, 0x11, 0x15, 0x16, 0x18, 0x1A, 0x1F, 0x21,
        0x2E, 0x37, 0x38, 0x3E, 0x3F, 0x42, 0x48, 0x4D, 0x4F, 0x50, 0x5A, 0x5C, 0x5D, 0x63,
        0x6A, 0x6E, 0x72, 0x75, 0x76, 0x77, 0x7A, 0x7B, 0x84, 0x89, 0x8F}
MENUS = {0x34, 0x79}


class Insn:
    __slots__ = ("off", "op", "name", "args", "size")

    def __init__(self, off, op, name, args, size):
        self.off, self.op, self.name, self.args, self.size = off, op, name, args, size

    @property
    def target(self):
        for k, a in self.args:
            if k == "L":
                return a
        return None


def decode(s, off):
    op = s[off]
    if op not in OPS:
        raise ValueError(f"bad opcode {op:02X} at {off:X}")
    p = off + 1
    args = []
    for k in kinds(op):
        if k in ("b",):
            args.append((k, s[p])); p += 1
        elif k == "sb":
            args.append((k, struct.unpack_from("<b", s, p)[0])); p += 1
        elif k == "sw":
            args.append((k, struct.unpack_from("<h", s, p)[0])); p += 2
        elif k.startswith("x"):
            n = int(k[1:]); args.append((k, s[p:p + n].hex())); p += n
        else:
            args.append((k, struct.unpack_from("<H", s, p)[0])); p += 2
    return Insn(off, op, OPS[op][0], args, p - off)


def cstr(s, off):
    if off >= len(s):
        return None
    e = s.find(b"\0", off)
    return s[off:e if e >= 0 else len(s)].decode("latin-1")


class Script:
    def __init__(self, fname, index, data):
        self.fname, self.index, self.s = fname, index, data
        cnt, self.code_start = struct.unpack_from("<HH", data, 0)
        self.entries = list(struct.unpack_from(f"<{cnt}H", data, 0x10))
        self.insns = {}
        p = self.code_start
        while p < len(data):
            ins = decode(data, p)
            self.insns[p] = ins
            p += ins.size
        self.order = sorted(self.insns)

    def next_off(self, off):
        return off + self.insns[off].size

    def fmt(self, ins):
        parts = []
        for k, a in ins.args:
            if k == "v":
                parts.append(STORY_VARS.get(a, f"var[{a:#x}]"))
            elif k == "L":
                parts.append(f"L{a:04X}")
            elif k == "S":
                t = cstr(self.s, a) if a else ""
                parts.append(repr(t))
            elif k in ("b", "w"):
                parts.append(f"{a:#x}")
            else:
                parts.append(str(a))
        return f"{ins.off:04X}: {ins.name:<10} " + ", ".join(parts)

    def listing(self):
        ent = {e: i for i, e in enumerate(self.entries) if e != 0xFFFF}
        out = []
        for off in self.order:
            if off in ent:
                out.append(f"; ---- entry {ent[off]}")
            out.append(self.fmt(self.insns[off]))
        return "\n".join(out)


def load_ap(fname):
    d = open(os.path.join(GAME_DIR, fname + ".AP"), "rb").read()
    n = struct.unpack_from("<H", d, 0)[0]
    offs = list(struct.unpack_from(f"<{n}I", d, 2)) + [len(d)]
    out = []
    for k in range(n):
        c = d[offs[k]:offs[k + 1]]
        out.append(Script(fname, k, c) if len(c) >= 0x12 else None)
    return out


def entry_of(sc, off):
    """Entry index whose code contains off (nearest entry start at or below off)."""
    best = None
    for i, e in enumerate(sc.entries):
        if e != 0xFFFF and e <= off and (best is None or e > sc.entries[best]):
            best = i
    return best


# ---- effect analysis --------------------------------------------------------------------

def effect_of(sc, ins):
    """Story-variable effect of one instruction, or None."""
    a = dict(enumerate(ins.args))
    if ins.op in (0x0C, 0x66, 0x8D):
        v = a[0][1]
        if v not in STORY_VARS:
            return None
        val = a[1][1]
        kind = {0x0C: "set", 0x66: "add", 0x8D: "or"}[ins.op]
        e = {"var": STORY_VARS[v], "op": kind, "value": val, "at": f"{ins.off:04X}"}
        if v in (0x240, 0x241) and kind == "or":
            base = 0 if v == 0x240 else 8
            e["events"] = [EVENT_LABELS[base + b] for b in range(8) if val >> b & 1 and base + b < len(EVENT_LABELS)]
        return e
    if ins.op == 0x82 and ins.args[0][1] in STORY_VARS:
        return {"var": STORY_VARS[ins.args[0][1]], "op": "copy", "value": f"var[{ins.args[1][1]:#x}]",
                "at": f"{ins.off:04X}"}
    if ins.op == 0x78 and ins.args[2][1] in STORY_VARS:
        return {"var": STORY_VARS[ins.args[2][1]], "op": "random", "value": [ins.args[0][1], ins.args[1][1]],
                "at": f"{ins.off:04X}"}
    return None


def cond_text(sc, ins, taken):
    a = ins.args
    nm = ins.name
    if ins.op in (0x0D, 0x48, 0x75, 0x76):
        v = STORY_VARS.get(a[0][1], f"var[{a[0][1]:#x}]")
        rel = {0x0D: "==", 0x48: "!=", 0x75: ">", 0x76: "<"}[ins.op]
        neg = {"==": "!=", "!=": "==", ">": "<=", "<": ">="}[rel]
        return f"{v} {rel if taken else neg} {a[1][1]}"
    if ins.op == 0x38:
        return f"choice {'==' if taken else '!='} {a[0][1]}"
    if ins.op == 0x3E:
        return f"w[{a[0][1]:#x}] {'==' if taken else '!='} {a[1][1]}"
    if ins.op == 0x11:
        return f"obj[{a[0][1]}] {'==' if taken else '!='} {a[1][1]}"
    if ins.op == 0x3F:
        return f"obj[{a[0][1]}] {'==' if taken else '!='} 0"
    if ins.op == 0x37:
        return f"cash {'>=' if taken else '<'} {a[0][1]} (after offer to pay)"
    if ins.op == 0x04:
        return "skipped" if taken else "not skipped"
    return f"{nm}@{ins.off:04X} {'taken' if taken else 'not taken'}"


def walk(sc, start, menu_off, limit=6000, forbid=None):
    """Collect story effects on code paths from start until a menu, END, RET-to-menu or a
    revisit. Returns (effects, exits). Each effect lists the branch conditions on the first path
    that reached it (see prune_conditions). forbid=(branch_off, taken) blocks one branch arm."""
    effects = {}
    exits = set()
    seen = set()
    stack = [(start, (), False)]   # (offset, conditions, inside GOSUB)
    steps = 0
    while stack and steps < limit:
        off, conds, sub = stack.pop()
        while True:
            steps += 1
            key = (off, sub)
            if off not in sc.insns or key in seen:
                break
            seen.add(key)
            ins = sc.insns[off]
            e = effect_of(sc, ins)
            if e is not None:
                k = e["at"]
                if k not in effects:
                    e = dict(e)
                    e["_conds"] = conds
                    effects[k] = e
            if ins.op in MENUS:
                exits.add(f"menu@{off:04X}")
                break
            if ins.op in (0x00, 0x46, 0x47):
                exits.add("end")
                break
            if ins.op == 0x39:
                if sub:
                    exits.add("ret")       # end of a GOSUB body (caller continues separately)
                    break
                exits.add(f"menu@{menu_off:04X}")
                break
            if ins.op == 0x0E:
                off = ins.target
                continue
            if ins.op == 0x41:
                stack.append((ins.target, conds, True))
                off = sc.next_off(off)
                continue
            if ins.op in COND and ins.target is not None:
                if ins.op == 0x38:        # stray IFCHOICE inside a branch: choice is fixed, skip
                    off = sc.next_off(off)
                    continue
                if forbid != (off, True):
                    stack.append((ins.target, conds + ((off, True),), sub))
                if forbid == (off, False):
                    break
                conds = conds + ((off, False),)
                off = sc.next_off(off)
                continue
            off = sc.next_off(off)
    return effects, exits


def prune_conditions(sc, start, menu_off, effects):
    """Drop a branch condition from an effect when the effect is also reached with that branch
    going the other way (so the branch does not decide it)."""
    out = []
    for k, e in effects.items():
        keep = []
        for (boff, taken) in e["_conds"]:
            other, _ = walk(sc, start, menu_off, forbid=(boff, taken))
            if k in other:
                continue
            keep.append(cond_text(sc, sc.insns[boff], taken))
        e = {x: y for x, y in e.items() if x != "_conds"}
        if keep:
            e["conditions"] = keep
        out.append(e)
    out.sort(key=lambda e: e["at"])
    return out


def branch_effects(sc, start, menu_off):
    eff, ex = walk(sc, start, menu_off)
    return prune_conditions(sc, start, menu_off, eff), sorted(ex)


def snippet(t, n=6):
    if t is None:
        return None
    if t.startswith("^") and len(t) >= 3:
        t = t[3:] if t[2] == " " else t[2:]
    w = t.split()
    return " ".join(w[:n]) + (" ..." if len(w) > n else "")


def option_kind(t):
    if t and t.startswith("^") and len(t) > 1 and t[1].isdigit():
        return int(t[1])
    return None


def summarize(effects):
    parts = []
    for e in effects:
        if e["var"] in ("events_lo", "events_hi") and e["op"] == "or":
            t = "event " + "; ".join(e.get("events", [])) if e.get("events") else f"{e['var']}|={e['value']}"
        elif e["op"] == "set":
            t = f"{e['var']}={e['value']}"
        elif e["op"] == "add":
            t = f"{e['var']}{e['value']:+d}"
        else:
            t = f"{e['var']} {e['op']} {e['value']}"
        if e.get("conditions"):
            t += " [if " + " and ".join(e["conditions"]) + "]"
        parts.append(t)
    return ", ".join(parts)


def analyse(sc):
    points = []
    for off in sc.order:
        ins = sc.insns[off]
        if ins.op not in MENUS:
            continue
        opts = []
        for slot, (_, so) in enumerate(ins.args):
            t = cstr(sc.s, so) if so else ""
            opts.append({"slot": slot + 1, "string_offset": so, "text": t})
        # IFCHOICE chain following the menu (straight-line instructions may come first)
        branches = {}
        common = []
        p = sc.next_off(off)
        while p in sc.insns:
            b = sc.insns[p]
            if b.op == 0x38:
                branches.setdefault(b.args[0][1], b.target)
            elif branches or b.op in COND or b.op in MENUS or b.op in (0x00, 0x0E, 0x39, 0x41, 0x46, 0x47):
                break
            else:
                e = effect_of(sc, b)
                if e:
                    common.append(e)
            p = sc.next_off(p)
        fallthrough = p
        res_opts = []
        for o in opts:
            n = o["slot"]
            entry = {"option": n, "snippet": snippet(o["text"]), "shown": bool(o["text"])}
            k = option_kind(o["text"])
            if k is not None:
                entry["kind"] = k
            tgt = branches.get(k if k in (4, 6, 7) else n)
            if tgt is None and o["text"]:
                tgt = fallthrough
                entry["branch"] = "fallthrough"
            if tgt is not None:
                entry["target"] = f"{tgt:04X}"
                eff, ex = branch_effects(sc, tgt, off)
                entry["effects"] = common + eff
                entry["exits"] = ex
            res_opts.append(entry)
        extra = {}
        for n, tgt in branches.items():
            if n > 3:
                eff, ex = branch_effects(sc, tgt, off)
                extra[str(n)] = {"target": f"{tgt:04X}", "effects": eff, "exits": ex}
                if n not in (4, 6, 7):
                    extra[str(n)]["note"] = "unreachable: the menu never returns this value"
        for o in res_opts:
            if "effects" in o:
                o["summary"] = summarize(o["effects"])
        shown = [o for o in res_opts if o["shown"]]
        sigs = {json.dumps([{k: v for k, v in e.items() if k != "at"} for e in o.get("effects", [])],
                           sort_keys=True) for o in shown}
        points.append({"file": sc.fname, "chunk": sc.index, "entry": entry_of(sc, off),
                       "offset": f"{off:04X}", "opcode": f"{ins.op:02X}",
                       "operand_hex": sc.s[off + 1:off + 7].hex(),
                       "choice_dependent": len(sigs) > 1,
                       "options": res_opts, "other_choices": extra})
    return points


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", nargs=2, metavar=("FILE", "CHUNK"))
    ap.add_argument("--all", action="store_true", help="include choice points without story effects")
    args = ap.parse_args()
    if args.list:
        sc = load_ap(args.list[0].upper())[int(args.list[1], 0)]
        print(sc.listing())
        return
    allpts = []
    hdr = {}
    for fn in ("CHARCODE", "ROOMCODE"):
        for sc in load_ap(fn):
            if sc is not None:
                allpts.extend(analyse(sc))
                hdr[(fn, sc.index)] = {"file": fn, "chunk": sc.index, "size": len(sc.s),
                                       "header_hex": sc.s[:0x20].hex()}
    story = [p for p in allpts
             if any(o.get("effects") for o in p["options"]) or any(v["effects"] for v in p["other_choices"].values())]
    pts = story if not args.all else allpts
    chunks = [hdr[k] for k in sorted({(p["file"], p["chunk"]) for p in pts})]
    out = {
        "about": "Dialogue choice points in CHARCODE.AP/ROOMCODE.AP and their effects on the story "
                 "variables (A/C path flags, good guy points and event bits). See script_dis.py.",
        "runtime": {
            "script_base_ptr": "0x2B1CD6 (u32: linear address of the loaded chunk)",
            "script_pc": "0x2E03E0 (u32)",
            "menu_opcode_addr": "0x2E04C8 (u32: address of the MENU opcode; offset = value - base)",
            "menu_resume_pc": "0x2E0574 (u32: PC after the operands, saved by the 0x34 menu loop)",
            "menu_active": "byte 0x2E057F bit 0 (0x34 menu loop running)",
            "options_mask": "byte 0x2B1CCE (bit n = slot n+1 shown; cleared after the choice)",
            "option_text": ["0x2E0413", "0x2E0440", "0x2E03E6"],
            "option_slot_struct": "0x2B1CE2 + 11*slot: u16 x, u16 y, u16 ?, u32 text ptr, u8 kind",
            "choice_result": "byte 0x2E051C (1..3 = slot; 4/6 = mode buttons enabled by a '^4'/'^6' slot, "
                             "7 = inventory item presented via a '^7' slot, item id in word 0x2E0A41)",
            "detect": "menu on screen <=> byte[0x2B1CCE] != 0 and byte at u32[0x2E04C8] is 0x34/0x79 and "
                      "u32[0x2E03E0] == u32[0x2E04C8] + 7; offset = u32[0x2E04C8] - u32[0x2B1CD6]; "
                      "identify the chunk by comparing the 32 bytes at u32[0x2B1CD6] with chunks[].header_hex",
            "vars": {"A": "0x2E07B7", "C": "0x2E07B8", "points": "0x2E09C5", "events": "0x2E09F6 (u16)"},
        },
        "event_labels": EVENT_LABELS,
        "chunks": chunks,
        "choice_points_total": len(allpts),
        "choice_points": pts,
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    nopt = sum(1 for p in story for o in p["options"] if o.get("effects"))
    print(f"{len(allpts)} choice points, {len(story)} with story effects ({nopt} options) -> {OUT_JSON}")


if __name__ == "__main__":
    main()
