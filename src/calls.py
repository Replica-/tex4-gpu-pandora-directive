"""Find direct call/jmp sites to code addresses (rel32), and disassemble ranges.

Usage: python calls.py 0x268F23 ...        call sites
       python calls.py --dis 0x268100 0x40  disassemble N instructions
"""
import sys, struct
from xref import load

def main():
    m, img = load()
    base = m.obj_load[1]
    size = img.objects[0].virt_size
    data = m.read(base, size)
    if sys.argv[1] == "--dis":
        a = int(sys.argv[2], 16); n = int(sys.argv[3], 0)
        for line in m.disasm(a, n):
            print(line.rstrip())
        return
    targets = [int(t, 16) for t in sys.argv[1:]]
    for t in targets:
        print(f"== 0x{t:08X}")
        for i in range(size - 5):
            op = data[i]
            if op in (0xE8, 0xE9):
                rel = struct.unpack_from("<i", data, i + 1)[0]
                if base + i + 5 + rel == t:
                    print(f"  {'call' if op == 0xE8 else 'jmp '} from 0x{base + i:08X}")
            elif op == 0x0F and 0x80 <= data[i + 1] <= 0x8F and i + 6 <= size:
                rel = struct.unpack_from("<i", data, i + 2)[0]
                if base + i + 6 + rel == t:
                    print(f"  jcc  from 0x{base + i:08X}")

main()
