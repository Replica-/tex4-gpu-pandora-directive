"""Native (numba) replacement for the game's per-frame draw-list build (BSP walk).

obj1+0x6DDCC, called once a frame before the draw loop (~16% of the emulated
instructions in a room). For each object (list 0x2D7E00, 12-byte entries, count
[0x2DB644]), entries of 8 bytes (face, depth key) are appended at [0x2D7DCC] (start
0x2EE594), count [0x2F630C]:
  no BSP ([obj+0x1C] = 0): the [obj+0xC] faces linked from obj+0x28, each one with
    [face+0x1C] != 0 (visible vertex count after clipping) - only the face is written.
  BSP: recursive walk (obj1+0x6DE56) from node [obj+0x1C], camera [0x2D16D1/D5/D9]:
    node +0 face, +4/+8/+C plane normal, +0x10 distance or 0xA5A5A5A5 (a leaf),
    +0x14 / +0x18 children (front side first: sum of 16.16 products + distance >= 0
    -> +0x18 then the node's face then +0x14; else the other way round).
    A leaf is a face list linked by +0x14; its visible faces are insertion-sorted by
    the key [[face + [face+0x38]*32 + 0x44] + 8] (descending) within that leaf.
The native code follows the original instruction by instruction, including the
recursion's stack writes, the scratch variables and the registers left behind (the
results are bit-exact: see the test in the repo history). A zero count (which makes
the original loop run 2^32 times) goes to the original code through a stub.
"""
import struct

import numpy as np
from numba import njit
from unicorn import x86_const as X

ENTRY = 0x6DDCC
NODE = 0x6DE56
RET_OUTER, RET_POS1, RET_POS2, RET_NEG1, RET_NEG2 = 0x6DE46, 0x6DF32, 0x6DF5C, 0x6DF6A, 0x6DF94
OBJ_LIST, OBJ_COUNT = 0x2D7E00, 0x2DB644
OUT_START, OUT_PTR, OUT_COUNT = 0x2EE594, 0x2D7DCC, 0x2F630C
CUR_OBJ, LEFT, LEAF_SAVE, RUN_START = 0x2D7DD0, 0x2D7DD4, 0x2D7DD8, 0x2D7DDC
CAM_X, CAM_Y, CAM_Z = 0x2D16D1, 0x2D16D5, 0x2D16D9
LEAF = 0xA5A5A5A5
VEC = 0xE9
STUB = 0x4E0                   # offset in machine.STUB_BASE (fallback: original bytes, jmp back)
M32 = 0xFFFFFFFF


@njit(cache=True, inline="always")
def _r32(mem, a):
    return (np.int64(mem[a]) | (np.int64(mem[a + 1]) << 8) | (np.int64(mem[a + 2]) << 16)
            | (np.int64(mem[a + 3]) << 24))


@njit(cache=True, inline="always")
def _w32(mem, a, v):
    mem[a] = v & 0xFF
    mem[a + 1] = (v >> 8) & 0xFF
    mem[a + 2] = (v >> 16) & 0xFF
    mem[a + 3] = (v >> 24) & 0xFF


@njit(cache=True, inline="always")
def _s(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


@njit(cache=True, inline="always")
def _add_out(mem, face):
    edi = _r32(mem, OUT_PTR)
    _w32(mem, edi, face)
    _w32(mem, OUT_PTR, (edi + 8) & M32)
    _w32(mem, OUT_COUNT, (_r32(mem, OUT_COUNT) + 1) & M32)
    return edi


@njit(cache=True, inline="always")
def _key(mem, face):
    p = _r32(mem, (face + ((_r32(mem, face + 0x38) << 5) & M32) + 0x44) & M32)
    return p, _r32(mem, (p + 8) & M32)


@njit(cache=True)
def drawlist(mem, esp, obj1, regs):
    """regs in/out: eax, ebx, ecx, edx, esi, edi, ebp. Returns -1 (run the original
    code: a zero count) or 0 (done)."""
    nobj = _r32(mem, OBJ_COUNT)
    if nobj == 0:
        return -1
    for k in range(nobj):
        o = _r32(mem, OBJ_LIST + 12 * k)
        if _r32(mem, o + 0x1C) == 0 and _r32(mem, o + 0xC) == 0:
            return -1
    eax, ebx, ecx, edx, esi, edi, ebp = regs[0], regs[1], regs[2], regs[3], regs[4], regs[5], regs[6]
    esi = OBJ_LIST
    _w32(mem, CUR_OBJ, esi)
    ecx = nobj
    _w32(mem, LEFT, ecx)
    eax = OUT_START
    _w32(mem, OUT_PTR, eax)
    _w32(mem, OUT_COUNT, 0)
    r_outer = obj1 + RET_OUTER
    r_pos1, r_pos2 = obj1 + RET_POS1, obj1 + RET_POS2
    r_neg1, r_neg2 = obj1 + RET_NEG1, obj1 + RET_NEG2
    while True:
        esi = _r32(mem, _r32(mem, CUR_OBJ))
        if _r32(mem, esi + 0x1C) != 0:
            esi = _r32(mem, esi + 0x1C)
            ebx = _r32(mem, CAM_X)
            ecx = _r32(mem, CAM_Y)
            ebp = _r32(mem, CAM_Z)
            esp -= 4
            _w32(mem, esp, r_outer)
            state = 0                                   # 0 node entry, 1 after +0x18 (pos), 2 after +0x14 (neg), 3 ret
            while True:
                if state == 0:
                    if _r32(mem, esi + 0x10) != LEAF:
                        p = _s(ebx) * _s(_r32(mem, esi + 4))
                        eax, edx = (p >> 16) & M32, (p >> 32) & M32
                        edi = eax
                        p = _s(ecx) * _s(_r32(mem, esi + 8))
                        eax, edx = (p >> 16) & M32, (p >> 32) & M32
                        edi = (edi + eax) & M32
                        p = _s(ebp) * _s(_r32(mem, esi + 0xC))
                        eax, edx = (p >> 16) & M32, (p >> 32) & M32
                        edi = (edi + eax) & M32
                        edi = (edi + _r32(mem, esi + 0x10)) & M32
                        neg = (edi & 0x80000000) != 0
                        esp -= 4
                        _w32(mem, esp, esi)                 # push esi
                        esi = _r32(mem, esi + (0x14 if neg else 0x18))
                        if esi != 0:
                            esp -= 4
                            _w32(mem, esp, r_neg1 if neg else r_pos1)
                            continue                        # state 0
                        state = 2 if neg else 1
                        continue
                    # leaf: skip to the first visible face
                    found = False
                    while True:
                        eax = _r32(mem, esi)
                        if _r32(mem, eax + 0x1C) != 0:
                            found = True
                            break
                        esi = _r32(mem, esi + 0x14)
                        if esi == 0:
                            break
                    if found:
                        edi, edx = _key(mem, eax)
                        edi = _add_out(mem, eax)
                        _w32(mem, edi + 4, edx)
                        _w32(mem, RUN_START, edi)
                        while True:
                            esi = _r32(mem, esi + 0x14)
                            if esi == 0:
                                break
                            _w32(mem, LEAF_SAVE, esi)
                            eax = _r32(mem, esi)
                            if _r32(mem, eax + 0x1C) == 0:
                                continue
                            _, edx = _key(mem, eax)
                            esi = _r32(mem, OUT_PTR)
                            edi = esi
                            esi = (esi - 8) & M32
                            run = _r32(mem, RUN_START)
                            while True:
                                if _s(_r32(mem, esi + 4)) >= _s(edx):
                                    break
                                _w32(mem, edi, _r32(mem, esi))
                                _w32(mem, edi + 4, _r32(mem, esi + 4))
                                esi = (esi - 8) & M32
                                edi = (edi - 8) & M32
                                if esi < run:
                                    break
                            _w32(mem, edi, eax)
                            _w32(mem, edi + 4, edx)
                            edi = (edi + 8) & M32
                            eax = edx
                            esi = _r32(mem, LEAF_SAVE)
                            _w32(mem, OUT_PTR, (_r32(mem, OUT_PTR) + 8) & M32)
                            _w32(mem, OUT_COUNT, (_r32(mem, OUT_COUNT) + 1) & M32)
                    state = 3
                elif state == 1 or state == 2:
                    esi = _r32(mem, esp)                    # pop esi
                    esp += 4
                    eax = _r32(mem, esi)
                    if _r32(mem, eax + 0x1C) != 0:
                        edi = _r32(mem, OUT_PTR)
                        _w32(mem, edi, eax)
                        _w32(mem, OUT_PTR, (edi + 8) & M32)
                        _w32(mem, OUT_COUNT, (_r32(mem, OUT_COUNT) + 1) & M32)
                    esi = _r32(mem, esi + (0x14 if state == 1 else 0x18))
                    if esi != 0:
                        esp -= 4
                        _w32(mem, esp, r_pos2 if state == 1 else r_neg2)
                        state = 0
                    else:
                        state = 3
                else:                                        # ret
                    a = _r32(mem, esp)
                    esp += 4
                    if a == r_outer:
                        break
                    elif a == r_pos1:
                        state = 1
                    elif a == r_neg1:
                        state = 2
                    else:                                    # r_pos2 / r_neg2: ret again
                        state = 3
        else:
            ecx = _r32(mem, esi + 0xC)
            esi = (esi + 0x28) & M32
            while True:
                if _r32(mem, esi + 0x1C) != 0:
                    edi = _add_out(mem, esi)
                esi = _r32(mem, esi)
                ecx = (ecx - 1) & M32
                if ecx == 0:
                    break
        _w32(mem, CUR_OBJ, (_r32(mem, CUR_OBJ) + 0xC) & M32)
        left = (_r32(mem, LEFT) - 1) & M32
        _w32(mem, LEFT, left)
        if left == 0:
            break
    regs[0], regs[1], regs[2], regs[3], regs[4], regs[5], regs[6] = eax, ebx, ecx, edx, esi, edi, ebp
    return 0


REGS = (X.UC_X86_REG_EAX, X.UC_X86_REG_EBX, X.UC_X86_REG_ECX, X.UC_X86_REG_EDX,
        X.UC_X86_REG_ESI, X.UC_X86_REG_EDI, X.UC_X86_REG_EBP)


class NativeDrawList:
    def __init__(self, m, log=None):
        from machine import STUB_BASE
        self.m = m
        self.obj1 = obj1 = m.obj_load[1]
        self.calls = self.fallbacks = 0
        self.regs = np.zeros(7, np.int64)
        drawlist(np.zeros(0x400000, np.uint8), 0x1000, obj1, self.regs)   # compile (count 0)
        entry = obj1 + ENTRY
        orig = m.read(entry, 5)
        want = bytes([0xBE]) + OBJ_LIST.to_bytes(4, "little")              # mov esi, 0x2D7E00
        if orig != want:
            if orig[:3] == bytes([0xCD, VEC, 0xC3]):
                return
            raise SystemExit(f"nativedrawlist: unexpected bytes at obj1+0x{ENTRY:X}: {orig.hex()}")
        self.stub = STUB_BASE + STUB
        m.write_code_safe(self.stub, orig + b"\xE9" + struct.pack("<i", (entry + 5) - (self.stub + 10)))
        m.write_code_safe(entry, bytes([0xCD, VEC, 0xC3]))
        m.int_handlers[VEC] = self._trap

    def _trap(self, m):
        mu = m.mu
        r = self.regs
        for i, reg in enumerate(REGS):
            r[i] = mu.reg_read(reg)
        if drawlist(m.mem, mu.reg_read(X.UC_X86_REG_ESP), self.obj1, r) < 0:
            self.fallbacks += 1
            mu.reg_write(X.UC_X86_REG_EIP, self.stub)
            return
        self.calls += 1
        for i, reg in enumerate(REGS):
            mu.reg_write(reg, int(r[i]))
        # flags as left by the final dec [0x2D7DD4] (-> 0) after add [0x2D7DD0], 0xC:
        # ZF and PF set; SF, OF, AF clear; CF from the add (clear: no carry out)
        fl = mu.reg_read(X.UC_X86_REG_EFLAGS)
        fl &= ~(0x001 | 0x004 | 0x010 | 0x040 | 0x080 | 0x800)
        fl |= 0x040 | 0x004
        mu.reg_write(X.UC_X86_REG_EFLAGS, fl)
