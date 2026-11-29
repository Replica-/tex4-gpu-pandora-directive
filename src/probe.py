"""Debug probe: load the image, disassemble the entry point, run to the first trap."""
from le_parse import parse_le, summarize
from machine import Machine, sel, IDX_DATA

GAME_EXE = r"D:\SteamLibrary\steamapps\common\Tex Murphy 4\TEX4\TEX4.EXE"

blob = open(GAME_EXE, "rb").read()
img = parse_le(blob)
print(summarize(img))
m = Machine()
m.load_le(img, blob)
print(f"entry 0x{m.entry:08X} stack 0x{m.stack_top:08X} objects {m.obj_load} selectors {m.obj_sel}")
print("\n".join(m.disasm(m.entry, 40)))
psp = m.new_selector(0x10000, 0xFF)
start = m.start_ring3(m.entry, m.stack_top, ds=sel(IDX_DATA), es=psp)
m.enable_trace()
print("stop:", m.run(start, count=5_000_000))
print(f"CS=0x{m.reg('cs'):04X} SS=0x{m.reg('ss'):04X} DS=0x{m.reg('ds'):04X} ES=0x{m.reg('es'):04X}")
for r in ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp"):
    print(f"  {r}=0x{m.reg(r):08X}", end="")
print()
print("last EIPs:", " ".join(f"{a:08X}" for a in list(m.trace)[-12:]))
print("\n".join(m.disasm(list(m.trace)[-6], 8)))
