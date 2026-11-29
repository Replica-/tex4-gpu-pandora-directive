"""Locate DIV/IDIV r32 instructions in a code range of the loaded image."""
from capstone import Cs, CS_ARCH_X86, CS_MODE_32


def find(m, img, lo, hi):
    cs = Cs(CS_ARCH_X86, CS_MODE_32)
    data = m.read(lo, hi - lo)
    sites = []
    for i in range(1, len(data) - 1):
        if data[i] != 0xF7 or (data[i + 1] & 0xF0) != 0xF0:
            continue
        for back in range(1, 12):
            if i - back < 0:
                break
            ins = list(cs.disasm(data[i - back:i + 2], lo + i - back))
            if ins and ins[-1].address == lo + i and ins[-1].mnemonic in ("div", "idiv"):
                sites.append(lo + i)
                break
    return sites
