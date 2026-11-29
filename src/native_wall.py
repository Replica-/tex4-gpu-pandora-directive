"""Native wall segment loop: obj1+0x67D10 (column-loop head) .. 0x680A7 (ret).

Per column: an optional perspective re-estimate (mode byte [0x2D6048]: 0 none, negative =
every 4th column, positive = when a 16-bit accumulator carries), the texture column from
a table, destination from the row-offset table, clipping, the v step by idiv, then the
unrolled column copy. All divisions of a column happen before any write, so a column that
would fault is left to the emulator untouched.
"""
import numpy as np
from numba import njit

HEAD = 0x67D10
RET = 0x680A7
VBASE, VSIZE = 0x2D5FE0, 0xA0           # 0x2D5FE0 .. 0x2D6080
V_BUF = 0x2D17C4                          # frame buffer pointer
V_ROWOFS = 0x2D3A8C                       # row offset table (dwords): y * pitch
V_PITCH = 0x2D3A74

W_EAX, W_EBX, W_ECX, W_EDX, W_ESI, W_EDI, W_EBP = range(7)
W_COLS, W_STATUS, W_NPIX = 7, 8, 9
S_DONE, S_FAULT, S_LIMIT = 1, 2, 3


@njit(cache=True, inline="always")
def r32(mem, a):
    return (np.int64(mem[a]) | (np.int64(mem[a + 1]) << 8) | (np.int64(mem[a + 2]) << 16)
            | (np.int64(mem[a + 3]) << 24))


@njit(cache=True, inline="always")
def r16(mem, a):
    return np.int64(mem[a]) | (np.int64(mem[a + 1]) << 8)


@njit(cache=True, inline="always")
def w32(mem, a, v):
    v &= 0xFFFFFFFF
    mem[a] = v & 0xFF
    mem[a + 1] = (v >> 8) & 0xFF
    mem[a + 2] = (v >> 16) & 0xFF
    mem[a + 3] = (v >> 24) & 0xFF


@njit(cache=True, inline="always")
def w16(mem, a, v):
    mem[a] = v & 0xFF
    mem[a + 1] = (v >> 8) & 0xFF


@njit(cache=True, inline="always")
def s32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


@njit(cache=True, inline="always")
def u32(v):
    return v & 0xFFFFFFFF


@njit(cache=True, inline="always")
def idiv64(num, den):
    """x86 idiv (64/32 -> 32): returns (ok, quotient, remainder)."""
    if den == 0:
        return False, 0, 0
    q = abs(num) // abs(den)
    if (num < 0) != (den < 0):
        q = -q
    if q > 0x7FFFFFFF or q < -0x80000000:
        return False, 0, 0
    rem = num - q * den
    return True, q, rem


@njit(cache=True, inline="always")
def v(vs, a):
    return r32(vs, a - VBASE)


@njit(cache=True, inline="always")
def vw(vs, a, val):
    w32(vs, a - VBASE, val)


@njit(cache=True)
def wall_cols(mem, vs, regs, max_cols, write, out_addr, out_val, res):
    """Run wall columns on the variable copy vs (committed per column into vs).
    With write=False, pixels are recorded in out_* instead of written."""
    eax = regs[0]; ebx = regs[1]; ecx = regs[2]; edx = regs[3]
    esi = regs[4]; edi = regs[5]; ebp = regs[6]
    cols = 0
    npix = 0
    status = S_LIMIT
    buf = r32(mem, V_BUF)
    pitch1 = u32(r32(mem, V_PITCH) - 1)
    while cols < max_cols:
        # ---- work on locals; commit to vs only when the column cannot fault
        c_eax = eax; c_ecx = ecx; c_edx = edx; c_ebp = ebp
        m5ff8 = v(vs, 0x2D5FF8)
        new604b = -1
        flag = vs[0x2D6048 - VBASE]
        if flag != 0:
            if flag & 0x80:                                   # every 4th column
                if (v(vs, 0x2D6020) & 3) == 0:
                    a = u32((v(vs, 0x2D6008) << 2) + v(vs, 0x2D6000))
                    c = u32((v(vs, 0x2D600C) << 2) + v(vs, 0x2D6004))
                    c = u32(c - a)
                    num = s32(v(vs, 0x2D603C)) * 0x100000000 + v(vs, 0x2D6038)
                    ok, q, rr = idiv64(num, s32(c))
                    if not ok:
                        status = S_FAULT; break
                    q = u32(q - v(vs, 0x2D6051))
                    prod = s32(q) * s32(v(vs, 0x2D5FF4))
                    ok, q, rr = idiv64(prod, s32(v(vs, 0x2D6059)))
                    if not ok:
                        status = S_FAULT; break
                    q = u32(q + v(vs, 0x2D6040) - v(vs, 0x2D6030))
                    m5ff8 = q >> 2
                    c_eax = m5ff8; c_ecx = c; c_edx = u32(rr)
            else:                                             # on accumulator carry
                ax = r16(vs, 0x2D6049 - VBASE)
                acc = r16(vs, 0x2D604B - VBASE) + ax
                c_eax = (c_eax & 0xFFFF0000) | ax
                if acc > 0xFFFF:
                    new604b = 0
                    c_ebp = v(vs, 0x2D604D)
                    a = u32(v(vs, 0x2D6000) + v(vs, 0x2D601C))
                    c = u32(v(vs, 0x2D6004) + v(vs, 0x2D6018))
                    c = u32(c - a)
                    num = s32(v(vs, 0x2D603C)) * 0x100000000 + v(vs, 0x2D6038)
                    ok, q, rr = idiv64(num, s32(c))
                    if not ok:
                        status = S_FAULT; break
                    q = u32(q - v(vs, 0x2D6051))
                    prod = s32(q) * s32(v(vs, 0x2D5FF4))
                    ok, q, rr = idiv64(prod, s32(v(vs, 0x2D6059)))
                    if not ok:
                        status = S_FAULT; break
                    q = u32(q + v(vs, 0x2D6040) - v(vs, 0x2D6030))
                    ok, q, rr = idiv64(s32(q), s32(c_ebp))
                    if not ok:
                        status = S_FAULT; break
                    m5ff8 = u32(q)
                    c_eax = m5ff8; c_ecx = c; c_edx = u32(rr)
                else:
                    new604b = acc & 0xFFFF
        # ---- common column code (0x67DED)
        s = v(vs, 0x2D6030)
        if s32(s) > s32(v(vs, 0x2D6044)):
            s = v(vs, 0x2D6044)
        col_tex = r32(mem, u32(v(vs, 0x2D602C) + (s32(s) >> 16) * 4))
        new6030 = u32(v(vs, 0x2D6030) + m5ff8)
        x0 = v(vs, 0x2D6000)
        c_ecx = 0
        c_ebp = x0
        top = s32(x0) >> 16
        if top < 0:
            c_ecx = u32(-s32(c_ebp))
            top = 0
        m5ffc = v(vs, 0x2D5FFC)
        c_edi = u32((m5ffc >> 16) + u32(top * r32(mem, V_PITCH)) + buf)   # row table = y * pitch
        new5ffc = u32(m5ffc + 0x10000)
        y1 = v(vs, 0x2D6004)
        c_esi = col_tex
        c_eax = u32(top)
        c_ebx = y1
        draw = False
        n = 0
        if s32(y1) >= 0:
            c_ebp = u32(-s32(c_ebp) + y1)
            c_edx = u32(y1 - v(vs, 0x2D6069))
            if s32(y1) > s32(v(vs, 0x2D6069)):
                c_ebx = u32(c_ebx - c_edx)
            n = s32(u32((c_ebx >> 16) - top))
            c_ebx = u32(n)
            if n > 0:
                draw = True
        if draw:
            num = s32(v(vs, 0x2D5FF0)) << 16
            ok, q, rr = idiv64(num, s32(u32(c_ebp + 0x20000)))
            if not ok:
                status = S_FAULT; break
            c_ebp = u32(c_ebp + 0x20000)
            vstep = u32(q)
            bx = u32(col_tex << 12)
            if c_ecx != 0:
                p = s32(c_ecx) * s32(vstep)
                bx = u32(bx + u32(p >> 20))
            vstep = vstep >> 4
            texbase = v(vs, 0x2D6028)
            bx = u32(bx + (v(vs, 0x2D6034) >> 4))
            # column copy (same as the inner mapper): n pixels
            d = c_edi
            step = u32(pitch1 + 1)
            sb = s32(bx)
            vs32 = s32(vstep)
            for i in range(n):
                src = u32(texbase + (sb >> 12))
                if write:
                    mem[d] = mem[src]
                else:
                    out_addr[npix] = d
                    out_val[npix] = mem[src]
                npix += 1
                d = u32(d + step)
                sb = s32(sb + vs32)
            c_edi = d
            c_ebx = u32(sb)
            c_esi = u32(texbase + (sb >> 12))
            c_ecx = texbase
            c_edx = vstep
            c_ebp = pitch1
            vw(vs, 0x2D6024, 0)
        # ---- commit the column's variable updates
        vw(vs, 0x2D5FF8, m5ff8)
        if new604b >= 0:
            w16(vs, 0x2D604B - VBASE, new604b)
        vw(vs, 0x2D6030, new6030)
        vw(vs, 0x2D5FFC, new5ffc)
        # ---- end of column (0x68073)
        a = u32(v(vs, 0x2D6061) + v(vs, 0x2D6008)); vw(vs, 0x2D6061, 0)
        vw(vs, 0x2D6000, v(vs, 0x2D6000) + a)
        a = u32(v(vs, 0x2D605D) + v(vs, 0x2D600C)); vw(vs, 0x2D605D, 0)
        vw(vs, 0x2D6004, v(vs, 0x2D6004) + a)
        eax = a; ebx = c_ebx; ecx = c_ecx; edx = c_edx; esi = c_esi; edi = c_edi; ebp = c_ebp
        cols += 1
        left = u32(v(vs, 0x2D6020) - 1)
        vw(vs, 0x2D6020, left)
        if left == 0:
            status = S_DONE
            break
    res[W_EAX] = u32(eax); res[W_EBX] = u32(ebx); res[W_ECX] = u32(ecx); res[W_EDX] = u32(edx)
    res[W_ESI] = u32(esi); res[W_EDI] = u32(edi); res[W_EBP] = u32(ebp)
    res[W_COLS] = cols; res[W_STATUS] = status; res[W_NPIX] = npix
