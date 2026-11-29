"""Does a counted run that ends on a hooked IN instruction resume at the wrong EIP?"""
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_PROT_ALL, UC_HOOK_INSN
from unicorn import x86_const as X

# L: in al,dx ; and al,0x80 ; jne near done ; inc ebx ; jmp L ; done: nop
CODE = bytes([0xEC, 0x24, 0x80, 0x0F, 0x85, 0x03, 0x00, 0x00, 0x00, 0x43, 0xEB, 0xF4, 0x90])
BASE = 0x1000


def run(slice_count):
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    mu.mem_map(0, 0x10000, UC_PROT_ALL)
    mu.mem_write(BASE, CODE)
    mu.reg_write(X.UC_X86_REG_ESP, 0x8000)
    mu.hook_add(UC_HOOK_INSN, lambda uc, port, size, ud: 0x00, None, 1, 0, X.UC_X86_INS_IN)
    valid = {BASE + o for o in (0, 1, 3, 9, 10)}
    eip = BASE
    bad = []
    for _ in range(2000):
        mu.emu_start(eip, BASE + len(CODE) - 1, count=slice_count)
        eip = mu.reg_read(X.UC_X86_REG_EIP)
        if eip not in valid:
            bad.append(eip - BASE)
            break
    return bad, mu.reg_read(X.UC_X86_REG_EBX)


for n in (1, 2, 3, 4, 5, 7, 100):
    bad, ebx = run(n)
    print(f"slice {n:4d}: {'BAD resume offsets ' + str(bad) if bad else 'ok'}  (loop count {ebx})")
