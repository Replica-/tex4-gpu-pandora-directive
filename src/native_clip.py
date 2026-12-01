"""Native (numba) screen-edge outcode test of the game's clip stage.

obj1+0x6D4C0 (pushad ... popad; ~20% of the emulated instructions in a room) walks every
object's faces (object list 0x2D7E00, current [0x2D7120], left [0x2D7124]; faces of the
object: left [0x2D7128], linked by [face]; the loop head obj1+0x6D4F2 has esi = face):
    n = [face+0x14] (visible vertex count from the face stage); 0 -> [face+0x1C] = 0
    [0x2D712C] = 0; screen polygon [face+0x18] (20-byte vertices: x, y, ...)
    sprites (flag 4) and flag 8 faces in the level view: own code paths
    otherwise per vertex outcodes against x [0x2D3A64, 0x2D3A68), y [0x2D3A70, 0x2D3A6C):
      all outside one edge -> [face+0x1C] = 0
      all inside -> [face+0x20] = [face+0x18], [face+0x1C] = n
      else Sutherland-Hodgman clipping into [0x2D7140] (the game's code)
The trap at the loop head runs the faces of the current object natively and hands the
others (sprites, flag 8, clipping, a zero face count) to the game's code by running
the original first instructions from a stub; the game's loop then comes back to the
trap at the next face. When the object's faces are done, execution continues at the
object step (obj1+0x6DA2A). Registers are left as the original leaves them (bit-exact:
see the test in the repo history).
"""
import struct

import numpy as np
from numba import njit
from unicorn import x86_const as X

HEAD, HEAD_NEXT, OBJ_STEP = 0x6D4F2, 0x6D4F9, 0x6DA2A
FACES_LEFT, ZERO_VAR, TILTED = 0x2D7128, 0x2D712C, 0x2D1605
XMIN, XMAX, YMAX, YMIN = 0x2D3A64, 0x2D3A68, 0x2D3A6C, 0x2D3A70
VEC = 0xEC
STUB = 0x540                   # offset in machine.STUB_BASE
STATE = 0x570                  # stub-area byte: the trap's result for the stub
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
def clip(mem, regs):
    """At the loop head with regs eax, ebx, ecx, edx, esi, edi, ebp (in/out).
    Returns 0 = hand face esi to the game's code (regs as they are at the head),
    1 = the object's faces are done (go to OBJ_STEP)."""
    eax, ebx, ecx, edx, esi, edi, ebp = regs[0], regs[1], regs[2], regs[3], regs[4], regs[5], regs[6]
    if _r32(mem, FACES_LEFT) == 0:
        return 0
    xmin, xmax = _s(_r32(mem, XMIN)), _s(_r32(mem, XMAX))
    ymin, ymax = _s(_r32(mem, YMIN)), _s(_r32(mem, YMAX))
    tilted = _r32(mem, TILTED)
    state = 0
    while True:
        face = esi
        n = _r32(mem, face + 0x14)
        if n == 0:
            eax, ebx, ecx = 0, face, 0
        else:
            flags = _r32(mem, face + 8)
            if (flags & 4) != 0 or ((flags & 8) != 0 and tilted == 0):
                break                                    # sprite / flag 8: the game's code
            poly = _r32(mem, face + 0x18)
            ored = 0
            anded = 0xF
            p = poly
            code = 0
            y = 0
            for i in range(n):
                code = 0
                x = _s(_r32(mem, p))
                if x < xmin:
                    code |= 1
                elif x >= xmax:
                    code |= 2
                y = _r32(mem, p + 4)
                ys = _s(y)
                if ys < ymin:
                    code |= 4
                elif ys >= ymax:
                    code |= 8
                p += 20
                ored |= code
                anded &= code
            if anded == 0 and ored != 0:
                break                                    # clipping: the game's code
            _w32(mem, ZERO_VAR, 0)
            ebx, edx, edi, ebp = face, ored, anded, code
            esi = (poly + 20 * n) & M32
            if anded != 0:
                eax, ecx = y, 0                          # all outside one edge
            else:
                eax = poly                               # all inside
                _w32(mem, face + 0x20, eax)
                ecx = n
        _w32(mem, ebx + 0x1C, ecx)
        esi = _r32(mem, ebx)
        left = (_r32(mem, FACES_LEFT) - 1) & M32
        _w32(mem, FACES_LEFT, left)
        if left == 0:
            state = 1
            break
    regs[0], regs[1], regs[2], regs[3], regs[4], regs[5], regs[6] = eax, ebx, ecx, edx, esi, edi, ebp
    return state


REGS = (X.UC_X86_REG_EAX, X.UC_X86_REG_EBX, X.UC_X86_REG_ECX, X.UC_X86_REG_EDX,
        X.UC_X86_REG_ESI, X.UC_X86_REG_EDI, X.UC_X86_REG_EBP)
ORIG = bytes.fromhex("33c08bde8b4e14")        # xor eax, eax; mov ebx, esi; mov ecx, [esi+0x14]


def patch_code(obj1, stub, state):
    """-> (stub code, head code). The head jumps to the stub:
         int VEC
         cmp byte ptr [state], 1 ; je step
         xor eax, eax; mov ebx, esi; mov ecx, [esi+0x14]; jmp HEAD_NEXT   (0: the game's)
    step: jmp OBJ_STEP"""
    code = bytearray(bytes([0xCD, VEC]))
    code += b"\x80\x3D" + struct.pack("<I", state) + b"\x01"     # cmp byte [state], 1
    j1 = len(code); code += b"\x74\x00"                          # je step
    code += ORIG
    code += b"\xE9" + struct.pack("<i", (obj1 + HEAD_NEXT) - (stub + len(code) + 5))
    step = len(code)
    code += b"\xE9" + struct.pack("<i", (obj1 + OBJ_STEP) - (stub + len(code) + 5))
    code[j1 + 1] = step - (j1 + 2)
    head = b"\xE9" + struct.pack("<i", stub - (obj1 + HEAD + 5)) + b"\x90\x90"
    return bytes(code), head


class NativeClip:
    def __init__(self, m, log=None):
        from machine import STUB_BASE
        self.m = m
        obj1 = m.obj_load[1]
        self.head = obj1 + HEAD
        self.calls = self.handed = 0
        self.regs = np.zeros(7, np.int64)
        clip(np.zeros(0x400000, np.uint8), self.regs)        # compile (no faces left)
        self.stub = STUB_BASE + STUB
        self.state = STUB_BASE + STATE
        code, head = patch_code(obj1, self.stub, self.state)
        orig = m.read(self.head, 7)
        if orig == head:
            return
        if orig != ORIG:
            raise SystemExit(f"nativeclip: unexpected bytes at obj1+0x{HEAD:X}: {orig.hex()}")
        m.write_code_safe(self.stub, code)
        m.write_code_safe(self.state, b"\x00")
        m.write_code_safe(self.head, head)
        m.int_handlers[VEC] = self._trap

    def _trap(self, m):
        mu = m.mu
        r = self.regs
        for i, reg in enumerate(REGS):
            r[i] = mu.reg_read(reg)
        st = clip(m.mem, r)
        self.calls += 1
        self.handed += st == 0
        m.mem[self.state] = st
        for i, reg in enumerate(REGS):
            mu.reg_write(reg, int(r[i]))
