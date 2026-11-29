"""Find the game's busy-wait loops on its timer tick counters.

A spin loop here is a short backward branch whose loop body reads one of the tick
variables the 120 Hz timer handler updates. Those addresses are where the program
waits for time to pass, so they are safe, frequent places to stop emulation and
deliver timer interrupts synchronously.
"""
import struct
from capstone import Cs, CS_ARCH_X86, CS_MODE_32

TICK_VARS = (0x2E516D, 0x2E5132, 0x2BC0EE)   # 120 Hz word, 60 Hz dword, 60 Hz toggle


def find(m, img, max_loop=0x30):
    cs = Cs(CS_ARCH_X86, CS_MODE_32)
    base = m.obj_load[1]
    data = m.read(base, img.objects[0].virt_size)
    loops = set()
    for var in TICK_VARS:
        pat = struct.pack("<I", var)
        i = data.find(pat)
        while i != -1:
            # decode from a few candidate starts to find the instruction holding the operand
            for back in range(1, 11):
                start = i - back
                ins = list(cs.disasm(data[start:start + 64], base + start))
                if not ins or ins[0].address + ins[0].size < base + i + 4:
                    continue
                # look at the next few instructions for a short backward branch
                for nxt in ins[1:6]:
                    if nxt.mnemonic.startswith("j") and nxt.op_str.startswith("0x"):
                        tgt = int(nxt.op_str, 16)
                        if base + start - max_loop <= tgt <= base + start:
                            loops.add(tgt)
                break
            i = data.find(pat, i + 1)
    return sorted(loops)


if __name__ == "__main__":
    from xref import load
    m, img = load()
    for a in find(m, img):
        print(f"0x{a:08X}: " + " | ".join(x.strip() for x in m.disasm(a, 3)))
