"""Native (numba) face stage: projection, screen polygons and backface test.

obj1+0x6C008 walks every object's faces (~36% of the emulated instructions in a room,
after the vertex transform). Per face (linked list, next = [face], count [0x2D70E0];
the loop head obj1+0x6C03B is entered with esi = face):
    [face+0x14] = 0                                  (visible vertex count)
    flags [face+8]: no 0x202 bit, or 0x80000000 -> skipped
                    4 -> a sprite (own projection: left to the game's code)
    [face+0x18] = out = [0x2D70D8]                   (screen polygon)
    n = [face+4]; camera vertices [face+0x28 + 4i] (x, y, z, cache at +0xC), uv after them
    z > 1.0 for some vertices and not others -> near-plane clipping (game's code)
    all behind -> skipped
    all in front: [face+0x14] = n, [0x2D70DC] = face; per vertex 20 bytes out:
        cached ([v+0xC] != 0): the 3 dwords there, else [v+0xC] = out and
        x' = (x * [0x2D3A5C]) idiv z + [0x2D3A54], y' = [0x2D3A58] - (y * [0x2D3A60]) idiv z, z
        then the vertex's 2 uv dwords.
    backface: sum of (x[prev] - x[i]) * (y[prev] + y[i]) over the polygon (64-bit, stored
    at 0x2D70F8); negative -> [face+0x14] = 0.
The trap at the loop head runs the faces of the current object natively; a face for the
game's code (clipping, sprite, a division that would fault, n = 0) is handed over by
running the original first instruction from a stub; the game's loop then comes back to
the trap at the next face. When the object's faces are done execution continues at the
object step (obj1+0x6C21F). Results are bit-exact (see the test in the repo history).
"""
import struct

import numpy as np
from numba import njit
from unicorn import x86_const as X

HEAD, HEAD_NEXT, OBJ_STEP = 0x6C03B, 0x6C042, 0x6C21F
OUT, LAST_FACE, COUNT = 0x2D70D8, 0x2D70DC, 0x2D70E0
SUM_LO, SUM_HI = 0x2D70F8, 0x2D70FC
FX, CX, FY, CY = 0x2D3A5C, 0x2D3A54, 0x2D3A60, 0x2D3A58
VEC = 0xEA
STUB = 0x4C0                   # offset in machine.STUB_BASE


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
def _idiv(num, den):
    """x86 idiv quotient (truncated toward zero); den != 0."""
    q = abs(num) // abs(den)
    return -q if (num < 0) != (den < 0) else q


@njit(cache=True)
def faces(mem, face, count):
    """Run faces from `face` (count left in this object). Returns (state, face):
    state 0 = all done, 1 = hand `face` to the game's code (count written back)."""
    out = _r32(mem, OUT)
    fx, cx, fy, cy = _s(_r32(mem, FX)), _r32(mem, CX), _s(_r32(mem, FY)), _r32(mem, CY)
    while True:
        _w32(mem, face + 0x14, 0)
        flags = _r32(mem, face + 8)
        if (flags & 0x202) != 0 and (flags & 0x80000000) == 0:
            n = _r32(mem, face + 4)
            if (flags & 4) != 0 or n == 0:
                break                                     # sprite: the game's code
            front = behind = False
            for i in range(n):
                v = _r32(mem, face + 0x28 + 4 * i)
                if _s(_r32(mem, v + 8)) > 0x10000:
                    front = True
                else:
                    behind = True
            if front and behind:
                break                                     # near-plane clipping: game's code
            if front:
                # check every division first (the game's code would fault on an overflow)
                ok = True
                for i in range(n):
                    v = _r32(mem, face + 0x28 + 4 * i)
                    if _r32(mem, v + 0xC) == 0:
                        z = _s(_r32(mem, v + 8))
                        qx = _idiv(_s(_r32(mem, v)) * fx, z)
                        qy = _idiv(_s(_r32(mem, v + 4)) * fy, z)
                        if qx < -0x80000000 or qx > 0x7FFFFFFF or qy < -0x80000000 or qy > 0x7FFFFFFF:
                            ok = False
                            break
                if not ok:
                    break
                _w32(mem, face + 0x18, out)
                _w32(mem, face + 0x14, n)
                _w32(mem, LAST_FACE, face)
                uv = face + 0x28 + 4 * n
                edi = out
                for i in range(n):
                    v = _r32(mem, face + 0x28 + 4 * i)
                    c = _r32(mem, v + 0xC)
                    if c != 0:
                        for k in range(12):
                            mem[edi + k] = mem[c + k]
                    else:
                        _w32(mem, v + 0xC, edi)
                        z = _s(_r32(mem, v + 8))
                        qx = _idiv(_s(_r32(mem, v)) * fx, z)
                        qy = _idiv(_s(_r32(mem, v + 4)) * fy, z)
                        _w32(mem, edi, (qx + cx) & 0xFFFFFFFF)
                        _w32(mem, edi + 4, (cy - qy) & 0xFFFFFFFF)
                        _w32(mem, edi + 8, _r32(mem, v + 8))
                    for k in range(8):
                        mem[edi + 12 + k] = mem[uv + 8 * i + k]
                    edi += 20
                out = edi
                # backface test over the screen polygon
                first = _r32(mem, face + 0x18)
                s = np.int64(0)
                prev = first + (n - 1) * 20
                cur = first
                for i in range(n):
                    a = _s(_r32(mem, prev) - _r32(mem, cur))
                    b = _s(_r32(mem, prev + 4) + _r32(mem, cur + 4))
                    s += a * b                            # 64-bit, wraps like add/adc
                    prev = cur
                    cur += 20
                _w32(mem, SUM_LO, s & 0xFFFFFFFF)
                _w32(mem, SUM_HI, (s >> 32) & 0xFFFFFFFF)
                if s < 0:
                    _w32(mem, face + 0x14, 0)
            else:
                _w32(mem, face + 0x18, out)               # all behind: skipped
        face = _r32(mem, face)
        count -= 1
        if count == 0:
            _w32(mem, OUT, out)
            _w32(mem, COUNT, 0)
            return 0, face
    _w32(mem, OUT, out)
    _w32(mem, COUNT, count)
    return 1, face


def patch_code(obj1, stub):
    """-> (stub code, loop-head code). The loop head jumps to the stub:
         int VEC; test eax, eax; jz done
         mov dword ptr [esi+0x14], 0; jmp HEAD_NEXT   (eax 1: this face is the game's)
    done: jmp OBJ_STEP                                (eax 0: the object's faces are done)
    The handler only sets ESI and EAX (writing EIP in a hook makes Unicorn leave its
    translated code: several microseconds a trap)."""
    code = bytearray(bytes([0xCD, VEC]) + bytes.fromhex("85c0") + bytes.fromhex("740c")
                     + bytes.fromhex("c7461400000000"))
    code += b"\xE9" + struct.pack("<i", (obj1 + HEAD_NEXT) - (stub + len(code) + 5))
    code += b"\xE9" + struct.pack("<i", (obj1 + OBJ_STEP) - (stub + len(code) + 5))
    head = b"\xE9" + struct.pack("<i", stub - (obj1 + HEAD + 5)) + b"\x90\x90"
    return bytes(code), head


class NativeFaces:
    def __init__(self, m, log=None):
        from machine import STUB_BASE
        self.m = m
        obj1 = m.obj_load[1]
        self.head = obj1 + HEAD
        self.step = obj1 + OBJ_STEP
        self.calls = self.handed = 0
        import os
        self.nop = bool(os.environ.get("PANDORA_FACES_NOP"))   # measurement: trap only
        z = np.zeros(0x400000, np.uint8)
        z[0x100:0x104] = 1                             # compile (one skipped face)
        faces(z, 0x100, 1)
        orig = m.read(self.head, 7)
        want = bytes.fromhex("c7461400000000")           # mov dword ptr [esi+0x14], 0
        self.stub = STUB_BASE + STUB
        code, head = patch_code(obj1, self.stub)
        if orig == head:
            return
        if orig != want:
            raise SystemExit(f"nativefaces: unexpected bytes at obj1+0x{HEAD:X}: {orig.hex()}")
        m.write_code_safe(self.stub, code)
        m.write_code_safe(self.head, head)
        m.int_handlers[VEC] = self._trap

    def _trap(self, m):
        mu = m.mu
        count = m.r32(COUNT)
        if count == 0 or self.nop:                       # (count 0 never seen) the game's code
            mu.reg_write(X.UC_X86_REG_EAX, 1)
            return
        state, f = faces(m.mem, mu.reg_read(X.UC_X86_REG_ESI), count)
        self.calls += 1
        self.handed += state
        mu.reg_write(X.UC_X86_REG_ESI, f)
        mu.reg_write(X.UC_X86_REG_EAX, state)
