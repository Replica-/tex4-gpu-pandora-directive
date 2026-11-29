"""Find instructions that reference an absolute address in the relocated image.

Usage: python xref.py 0x2E516D [0x2E5132 ...] [--context 6]
"""
import argparse
import struct
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
from le_parse import parse_le
from machine import Machine

GAME_EXE = r"D:\SteamLibrary\steamapps\common\Tex Murphy 4\TEX4\TEX4.EXE"


def load():
    blob = open(GAME_EXE, "rb").read()
    img = parse_le(blob)
    m = Machine(log=lambda *_: None)
    m.load_le(img, blob)
    return m, img


def find_refs(m, img, target):
    code_obj = img.objects[0]
    base = m.obj_load[1]
    data = m.read(base, code_obj.virt_size)
    pat = struct.pack("<I", target)
    cs = Cs(CS_ARCH_X86, CS_MODE_32)
    hits = []
    i = data.find(pat)
    while i != -1:
        # find an instruction that starts up to 10 bytes before and covers the operand
        for back in range(1, 11):
            start = i - back
            insns = list(cs.disasm(data[start:start + 16], base + start, 1))
            if insns and insns[0].size >= back + 4 - 0 and start + insns[0].size >= i + 4:
                hits.append(insns[0])
                break
        i = data.find(pat, i + 1)
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("addrs", nargs="+")
    ap.add_argument("--context", type=int, default=0, help="instructions to show after each hit")
    args = ap.parse_args()
    m, img = load()
    for a in args.addrs:
        target = int(a, 16)
        hits = find_refs(m, img, target)
        print(f"== 0x{target:08X}: {len(hits)} reference(s)")
        for ins in hits:
            print(f"  0x{ins.address:08X}: {ins.mnemonic} {ins.op_str}")
            if args.context:
                for line in m.disasm(ins.address + ins.size, args.context):
                    print("      " + line.strip())


if __name__ == "__main__":
    main()
