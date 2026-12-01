"""Native (numba) face test of the game's "what is under the cursor" search.

obj1+0x5A45D (called from obj1+0x585D8; ~16% of the emulated instructions in a room)
looks for the frontmost face of the draw list (8-byte entries from 0x2EE594, count
[0x2F630C], walked from the last entry down) whose screen polygon holds the point
([0x2D1562], [0x2D1566]): for each edge, the sign of the 2D cross product (16.16 imul,
shrd 16, sar 31) must equal the first edge's. A hit continues at obj1+0x5A5F5 (object
index lookup); a miss of every face at obj1+0x5A652.
The per-face loop head obj1+0x5A4B2 (current entry [0x2D1546], left [0x2D154A], loop
target [0x2D153A]) jumps to a stub that traps; the native code runs plain faces and
hands these to the game's code, which then comes back to the trap at the next face:
sprites (face flag 4: their own routines), faces with fewer than two vertices (the
original loop would wrap its counter) and a loop target other than the head.
Registers and the scratch variables [0x2D154E..0x2D156A] are left as the original
leaves them (bit-exact: see the test in the repo history).
"""
import struct

import numpy as np
from numba import njit
from unicorn import x86_const as X

HEAD, HIT, MISS = 0x5A4B2, 0x5A5F5, 0x5A652
CUR, LEFT, TARGET = 0x2D1546, 0x2D154A, 0x2D153A
PX, PY = 0x2D1562, 0x2D1566
SIGN, X1, X0, Y1, Y0, Z = 0x2D154E, 0x2D1552, 0x2D1556, 0x2D155A, 0x2D155E, 0x2D156A
VEC = 0xEB
STUB = 0x500                   # offset in machine.STUB_BASE
STATE = 0x530                  # stub-area byte: the trap's result for the stub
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


@njit(cache=True)
def pick(mem, head, regs):
    """At the loop head with regs eax, ebx, ecx, edx, esi, edi (in/out).
    Returns 0 = hand this face to the game's code (regs as they are at the head),
    1 = every face missed (go to MISS), 2 = hit (go to HIT)."""
    eax, ebx, ecx, edx, esi, edi = regs[0], regs[1], regs[2], regs[3], regs[4], regs[5]
    state = 0
    px, py = _r32(mem, PX), _r32(mem, PY)
    while True:
        if _r32(mem, TARGET) != head:
            break
        f = _r32(mem, _r32(mem, CUR))
        if _r32(mem, f + 8) & 4:
            break                                        # sprite
        n = _r32(mem, f + 0x1C)
        if n < 2:
            break
        esi = f
        edi = _r32(mem, esi + 0x20)
        ecx = n - 1
        x0 = (_r32(mem, edi) - px) & M32
        y0 = (_r32(mem, edi + 4) - py) & M32
        _w32(mem, X0, x0)
        _w32(mem, Y0, y0)
        p = _s(ecx) * 20
        eax, edx = p & M32, (p >> 32) & M32
        ebx = (eax + edi) & M32
        x1 = (_r32(mem, ebx) - px) & M32
        y1 = (_r32(mem, ebx + 4) - py) & M32
        _w32(mem, X1, x1)
        _w32(mem, Y1, y1)
        p = _s(x1) * _s(y0)
        ebx = (p >> 16) & M32
        p = _s(x0) * _s(y1)
        eax, edx = (p >> 16) & M32, (p >> 32) & M32
        eax = M32 if (eax - ebx) & 0x80000000 else 0
        sign = eax
        _w32(mem, SIGN, sign)
        edi = (edi + 0x14) & M32
        inside = True
        while True:
            x1, y1 = x0, y0
            _w32(mem, X1, x1)
            ebx = x1
            _w32(mem, Y1, y1)
            y0 = (_r32(mem, edi + 4) - py) & M32
            _w32(mem, Y0, y0)
            x0 = (_r32(mem, edi) - px) & M32
            _w32(mem, X0, x0)
            _w32(mem, Z, _r32(mem, edi + 8))
            p = _s(x1) * _s(y0)
            ebx = (p >> 16) & M32
            p = _s(x0) * _s(y1)
            eax, edx = (p >> 16) & M32, (p >> 32) & M32
            eax = M32 if (eax - ebx) & 0x80000000 else 0
            if eax != sign:
                inside = False
                break
            edi = (edi + 0x14) & M32
            ecx = (ecx - 1) & M32
            if ecx == 0:
                break
        if inside:
            state = 2
            break
        # next face
        _w32(mem, CUR, (_r32(mem, CUR) - 8) & M32)
        left = (_r32(mem, LEFT) - 1) & M32
        _w32(mem, LEFT, left)
        if left == 0:
            state = 1
            break
    regs[0], regs[1], regs[2], regs[3], regs[4], regs[5] = eax, ebx, ecx, edx, esi, edi
    return state


REGS = (X.UC_X86_REG_EAX, X.UC_X86_REG_EBX, X.UC_X86_REG_ECX, X.UC_X86_REG_EDX,
        X.UC_X86_REG_ESI, X.UC_X86_REG_EDI)


def patch_code(obj1, stub, state):
    """-> (stub code, head code). The head (mov esi, [CUR]: 6 bytes) jumps to the stub:
         int VEC
         cmp byte ptr [state], 1 ; je miss
         cmp byte ptr [state], 2 ; je hit
         mov esi, [CUR]          ; jmp head + 6        (0: the game's code runs this face)
    miss: jmp MISS
    hit:  jmp HIT
    (the result goes through memory: every register is the game's)"""
    code = bytearray(bytes([0xCD, VEC]))
    code += b"\x80\x3D" + struct.pack("<I", state) + b"\x01"     # cmp byte [state], 1
    j1 = len(code); code += b"\x74\x00"                          # je miss (fixed below)
    code += b"\x80\x3D" + struct.pack("<I", state) + b"\x02"
    j2 = len(code); code += b"\x74\x00"                          # je hit
    code += b"\x8B\x35" + struct.pack("<I", CUR)                 # mov esi, [CUR]
    code += b"\xE9" + struct.pack("<i", (obj1 + HEAD + 6) - (stub + len(code) + 5))
    miss = len(code)
    code += b"\xE9" + struct.pack("<i", (obj1 + MISS) - (stub + len(code) + 5))
    hit = len(code)
    code += b"\xE9" + struct.pack("<i", (obj1 + HIT) - (stub + len(code) + 5))
    code[j1 + 1] = miss - (j1 + 2)
    code[j2 + 1] = hit - (j2 + 2)
    head = b"\xE9" + struct.pack("<i", stub - (obj1 + HEAD + 5)) + b"\x90"
    return bytes(code), head


class NativePick:
    def __init__(self, m, log=None):
        from machine import STUB_BASE
        self.m = m
        obj1 = m.obj_load[1]
        self.head = obj1 + HEAD
        self.calls = self.handed = self.hits = 0
        self.regs = np.zeros(6, np.int64)
        z = np.zeros(0x400000, np.uint8)
        pick(z, 1, self.regs)                              # compile (target != head)
        self.stub = STUB_BASE + STUB
        self.state = STUB_BASE + STATE
        code, head = patch_code(obj1, self.stub, self.state)
        orig = m.read(self.head, 6)
        if orig == head:
            return
        if orig != b"\x8B\x35" + struct.pack("<I", CUR):
            raise SystemExit(f"nativepick: unexpected bytes at obj1+0x{HEAD:X}: {orig.hex()}")
        m.write_code_safe(self.stub, code)
        m.write_code_safe(self.state, b"\x00")
        m.write_code_safe(self.head, head)
        m.int_handlers[VEC] = self._trap

    def _trap(self, m):
        mu = m.mu
        r = self.regs
        for i, reg in enumerate(REGS):
            r[i] = mu.reg_read(reg)
        st = pick(m.mem, self.head, r)
        self.calls += 1
        if st == 0:
            self.handed += 1
        elif st == 2:
            self.hits += 1
        m.mem[self.state] = st
        for i, reg in enumerate(REGS):
            mu.reg_write(reg, int(r[i]))
