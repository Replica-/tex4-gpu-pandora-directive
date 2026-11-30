"""Native (numba) replacement for the game's per-frame vertex transform.

Every frame the game moves all world vertices into camera space (obj1+0x6BDE0 for the
level view, obj1+0x6BE9F with the view tilted up or down). About 14% of the emulated
instructions in a room. For each object (list at 0x2D7E00, 12-byte entries, count
[0x2DB644]): its vertices (12 bytes: x, y, z, 16.16) from [obj+8], count [obj+4], go to
the camera-space array [0x2F6310] at index ((src - [0x2F62E4]) / 12) * 16:
    dx = x - [0x2D16C9]   dz = z - [0x2D16CD]   (c, s = [0x2D1705], [0x2D1709])
    x' = dx*c - dz*s      y' = y - [0x2D17CC]   z' = dz*c + dx*s
  level:   out = x', y', z' + 0xAAAA, 0
  tilted:  (C, S = [0x2D70B0], [0x2D70B4])
           out = x', y'*S + z'*C, z'*S - y'*C + 0xAAAA, 0
(each product is imul then shrd 16: bits 16..47 of the 64-bit product). The native code
reproduces the results bit for bit, plus the memory and registers the loop leaves behind.
Entry is replaced by INT vec; RET. Zero counts (which would make the original loop run
2^32 times) go to the original code through a stub.
"""
import struct

import numpy as np
from numba import njit
from unicorn import x86_const as X

LEVEL, TILTED = 0x6BDE0, 0x6BE9F
OBJ_LIST, OBJ_COUNT = 0x2D7E00, 0x2DB644
VTX_BASE, OUT_BASE = 0x2F62E4, 0x2F6310
CAM_X, CAM_Z, CAM_Y = 0x2D16C9, 0x2D16CD, 0x2D17CC
COS, SIN = 0x2D1705, 0x2D1709
TCOS, TSIN = 0x2D70B0, 0x2D70B4
T_X, T_Y, T_Z = 0x2D70B8, 0x2D70BC, 0x2D70C0
CNT_V, CUR_OBJ, CNT_OBJ = 0x2D70C8, 0x2D70CC, 0x2D70D0
STUB = 0x4A0                     # offset in machine.STUB_BASE for the fallback stubs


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
def _mul16(a, b):
    """imul a, b; shrd eax, edx, 16 -> (eax, edx) as unsigned 32-bit."""
    p = _s(a) * _s(b)
    return (p >> 16) & 0xFFFFFFFF, (p >> 32) & 0xFFFFFFFF


@njit(cache=True)
def transform(mem, tilted):
    """Returns -1 if a count is zero (caller runs the original), else 0; regs in out."""
    nobj = _r32(mem, OBJ_COUNT)
    if nobj == 0:
        return -1, np.zeros(7, np.int64)
    for k in range(nobj):
        o = _r32(mem, OBJ_LIST + 12 * k)
        if _r32(mem, o + 4) == 0:
            return -1, np.zeros(7, np.int64)
    camx, camz, camy = _r32(mem, CAM_X), _r32(mem, CAM_Z), _r32(mem, CAM_Y)
    c, s = _r32(mem, COS), _r32(mem, SIN)
    tc, ts = _r32(mem, TCOS), _r32(mem, TSIN)
    vbase, obase = _r32(mem, VTX_BASE), _r32(mem, OUT_BASE)
    eax = ebx = ecx = edx = esi = edi = ebp = 0
    tx = ty = tz = 0
    for k in range(nobj):
        o = _r32(mem, OBJ_LIST + 12 * k)
        n = _r32(mem, o + 4)
        esi = _r32(mem, o + 8)
        q = ((esi - vbase) & 0xFFFFFFFF) // 12
        edi = (((q << 4) & 0xFFFFFFFF) + obase) & 0xFFFFFFFF
        for i in range(n):
            ecx = (_r32(mem, esi) - camx) & 0xFFFFFFFF
            ebp = (_r32(mem, esi + 8) - camz) & 0xFFFFFFFF
            ebx, edx = _mul16(ebp, s)
            a, edx = _mul16(ecx, c)
            x1 = (a - ebx) & 0xFFFFFFFF
            y1 = (_r32(mem, esi + 4) - camy) & 0xFFFFFFFF
            ebx, edx = _mul16(ebp, c)
            a, edx = _mul16(ecx, s)
            z1 = (a + ebx) & 0xFFFFFFFF
            if not tilted:
                _w32(mem, edi, x1)
                _w32(mem, edi + 4, y1)
                _w32(mem, edi + 8, (z1 + 0xAAAA) & 0xFFFFFFFF)
            else:
                tx, ty, tz = x1, y1, z1
                _w32(mem, edi, x1)
                ebx, edx = _mul16(y1, ts)
                a, edx = _mul16(z1, tc)
                _w32(mem, edi + 4, (a + ebx) & 0xFFFFFFFF)
                ebx, edx = _mul16(y1, tc)
                a, edx = _mul16(z1, ts)
                _w32(mem, edi + 8, (a - ebx + 0xAAAA) & 0xFFFFFFFF)
            _w32(mem, edi + 12, 0)
            esi = (esi + 12) & 0xFFFFFFFF
            edi = (edi + 16) & 0xFFFFFFFF
    end = OBJ_LIST + 12 * nobj
    _w32(mem, CNT_V, 0)
    _w32(mem, CUR_OBJ, end)
    _w32(mem, CNT_OBJ, 0)
    if tilted:
        _w32(mem, T_X, tx)
        _w32(mem, T_Y, ty)
        _w32(mem, T_Z, tz)
    eax = end                                # mov eax, [0x2D70CC] after the last add
    regs = np.zeros(7, np.int64)
    regs[0], regs[1], regs[2], regs[3] = eax, ebx, ecx, edx
    regs[4], regs[5], regs[6] = esi, edi, ebp
    return 0, regs


class NativeTransform:
    VECS = {LEVEL: 0xE7, TILTED: 0xE8}

    def __init__(self, m, log=None):
        from machine import STUB_BASE
        self.m = m
        obj1 = m.obj_load[1]
        self.calls = self.fallbacks = 0
        transform(np.zeros(0x400000, np.uint8), False)      # compile before the first call
        for i, (off, vec) in enumerate(self.VECS.items()):
            entry = obj1 + off
            orig = m.read(entry, 6)
            want = bytes.fromhex("fca1") + OBJ_COUNT.to_bytes(4, "little")    # cld; mov eax, [count]
            if orig != want:
                if orig[:3] == bytes([0xCD, vec, 0xC3]):
                    continue
                raise SystemExit(f"nativexform: unexpected bytes at obj1+0x{off:X}: {orig.hex()}")
            stub = STUB_BASE + STUB + 16 * i                  # the original first 6 bytes, jmp back
            code = orig + b"\xE9" + struct.pack("<i", (entry + 6) - (stub + 11))
            m.write_code_safe(stub, code)
            m.write_code_safe(entry, bytes([0xCD, vec, 0xC3]))
            m.int_handlers[vec] = (lambda mm, t=(off == TILTED), stub=stub: self._trap(mm, t, stub))

    def _trap(self, m, tilted, stub):
        mu = m.mu
        rc, r = transform(m.mem, tilted)
        if rc < 0:
            self.fallbacks += 1
            mu.reg_write(X.UC_X86_REG_EIP, stub)
            return
        self.calls += 1
        for reg, v in zip((X.UC_X86_REG_EAX, X.UC_X86_REG_EBX, X.UC_X86_REG_ECX, X.UC_X86_REG_EDX,
                           X.UC_X86_REG_ESI, X.UC_X86_REG_EDI, X.UC_X86_REG_EBP), r):
            mu.reg_write(reg, int(v))
        # flags as left by the final dec [0x2D70D0] (-> 0): ZF, PF; CF clear; DF clear (cld)
        fl = mu.reg_read(X.UC_X86_REG_EFLAGS)
        fl &= ~(0x001 | 0x004 | 0x010 | 0x040 | 0x080 | 0x400 | 0x800)
        fl |= 0x040 | 0x004
        mu.reg_write(X.UC_X86_REG_EFLAGS, fl)
