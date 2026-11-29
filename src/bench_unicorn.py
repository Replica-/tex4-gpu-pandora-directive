"""Micro-benchmark: Unicorn x86-32 throughput under different hook configurations."""
import time
from unicorn import (Uc, UC_ARCH_X86, UC_MODE_32, UC_PROT_ALL, UC_HOOK_CODE, UC_HOOK_INTR,
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_INSN, UC_HOOK_BLOCK)
from unicorn import x86_const as X

N = 20_000_000
# mov ecx,N ; L: add eax,[esi] ; add [edi],eax ; dec ecx ; jnz L ; hlt-ish end
CODE = bytes([0xB9]) + N.to_bytes(4, "little") + bytes([0x03, 0x06, 0x01, 0x07, 0x49, 0x75, 0xF9, 0x90])
BASE = 0x100000
END = BASE + len(CODE) - 1
INSNS = 1 + N * 4


def make(hooks):
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    mu.mem_map(0, 0x400000, UC_PROT_ALL)
    mu.mem_write(BASE, CODE)
    mu.reg_write(X.UC_X86_REG_ESI, 0x200000)
    mu.reg_write(X.UC_X86_REG_EDI, 0x200100)
    mu.reg_write(X.UC_X86_REG_ESP, 0x300000)
    if "game" in hooks:
        mu.hook_add(UC_HOOK_INTR, lambda *a: None)
        mu.hook_add(UC_HOOK_MEM_UNMAPPED, lambda *a: False)
        mu.hook_add(UC_HOOK_INSN, lambda *a: 0, None, 1, 0, X.UC_X86_INS_IN)
        mu.hook_add(UC_HOOK_INSN, lambda *a: None, None, 1, 0, X.UC_X86_INS_OUT)
    if "ranged" in hooks:
        for a in range(0x380000, 0x380000 + 12 * 16, 16):    # never executed
            mu.hook_add(UC_HOOK_CODE, lambda *a: None, None, a, a)
    if "one" in hooks:
        mu.hook_add(UC_HOOK_CODE, lambda *a: None, None, 0x380000, 0x380000)
    return mu


def run(label, hooks=(), count=0, timeout=0):
    mu = make(hooks)
    t = time.perf_counter()
    if count:
        done = 0
        while done < INSNS:
            mu.emu_start(mu.reg_read(X.UC_X86_REG_EIP) if done else BASE, END, count=min(count, INSNS - done))
            done += count
    else:
        mu.emu_start(BASE, END, timeout=timeout)
    dt = time.perf_counter() - t
    print(f"{label:46s} {INSNS / dt / 1e6:8.1f} MIPS")


if __name__ == "__main__":
    run("no hooks")
    run("game hooks (intr, unmapped, in/out)", ("game",))
    run("game hooks + 12 ranged code hooks", ("game", "ranged"))
    run("no hooks, count slices of 100k", count=100_000)
    run("game + ranged hooks, count slices of 100k", ("game", "ranged"), count=100_000)
    run("game + ONE ranged hook, count slices of 100k", ("game", "one"), count=100_000)
    run("game hooks only, count slices of 100k", ("game",), count=100_000)
