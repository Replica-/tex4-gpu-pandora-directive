"""Native (numba) version of the game's textured polygon row loop (objects, flat polygons).

Emulated original: row loop head obj1+0x68142 (dec [0x2D6100]: left edge rows left), the
row body at obj1+0x681E3 (span length, u/v steps by idiv, texture row lookups via the
table at [0x2D6214]) and the unrolled span mapper reached through the jump table at
0x2D6220: 4 variants x 32 entries = transparent/opaque x forward/backward v stepping.
Per pixel: read texel at esi, write it (transparent variants skip 0), ebx += u step,
ch += cl (or -=) with the carry adding (subtracting) the texture row step [0x2D620C],
esi = (ebx >> 12) + texture base.

The edge setup routines (obj1+0x68F23 / 0x69011) stay emulated: a row whose edge
counter is about to run out is handed back to the emulator at the loop head, untouched.
"""
import numpy as np
from numba import njit

HEAD = 0x68142            # dec dword [0x2D6100] (6 bytes)
BODY = 0x681E3            # mov eax,[0x2D617C] (5 bytes)
BODY_NEXT = 0x681E8

VB = 0x2D60F0
VSIZE = 0x130
O_CNT_L, O_CNT_R = 0x6100 - 0x60F0, 0x6184 - 0x60F0
# left edge: (pending, step, value)
L_PAIRS = ((0x616C, 0x6118, 0x6108), (0x6170, 0x611C, 0x610C), (0x6164, 0x6110, 0x60F8))
R_PAIRS = ((0x61F0, 0x619C, 0x618C), (0x61F4, 0x61A0, 0x6190), (0x61E8, 0x6194, 0x617C))
V_DEST = 0x6200
V_CNT = 0x621C
V_VAR = 0x61FC
V_VARBASE = 0x61F8
V_TAB = 0x6214
V_TEX = 0x6210
V_ROWSTEP = 0x620C
PITCH = 0x2D3A74

ST_LIMIT, ST_EDGE, ST_FAULT = 0, 1, 2
Q_STATUS, Q_ROWS, Q_NPIX = 0, 1, 2
M32 = 0xFFFFFFFF


@njit(cache=True, inline="always")
def _o(a):
    return (a & 0xFFFF) - 0x60F0


@njit(cache=True, inline="always")
def rv(vs, a):
    o = _o(a)
    return np.int64(vs[o]) | (np.int64(vs[o + 1]) << 8) | (np.int64(vs[o + 2]) << 16) | (np.int64(vs[o + 3]) << 24)


@njit(cache=True, inline="always")
def wv(vs, a, v):
    o = _o(a)
    v &= M32
    vs[o] = v & 0xFF
    vs[o + 1] = (v >> 8) & 0xFF
    vs[o + 2] = (v >> 16) & 0xFF
    vs[o + 3] = (v >> 24) & 0xFF


@njit(cache=True, inline="always")
def rm(mem, a):
    return np.int64(mem[a]) | (np.int64(mem[a + 1]) << 8) | (np.int64(mem[a + 2]) << 16) | (np.int64(mem[a + 3]) << 24)


@njit(cache=True, inline="always")
def s32(v):
    v &= M32
    return v - 0x100000000 if v & 0x80000000 else v


@njit(cache=True, inline="always")
def idiv12(num, den):
    """cdq; shld edx,eax,12; shl eax,12; idiv den -> (ok, quotient)."""
    a = np.int64(s32(num)) << 12           # 44-bit: fits in int64
    d = np.int64(s32(den))
    if d == 0:
        return False, np.int64(0)
    q = abs(a) // abs(d)
    if (a < 0) != (d < 0):
        q = -q
    if q > 0x7FFFFFFF or q < -0x80000000:
        return False, np.int64(0)
    return True, q


@njit(cache=True)
def poly_rows(mem, vs, first_body, max_rows, cap, out_addr, out_val, res):
    """Run rows on the vars copy vs (committed by the caller). first_body: start at the row
    body (polygon start) instead of the loop head. Stops before a row the emulator must do."""
    nmem = mem.shape[0]
    npix = 0
    rows = 0
    pitch = rm(mem, PITCH)
    status = ST_LIMIT
    body_only = first_body
    while rows < max_rows and npix < cap - 8192:
        # ---------------------------------------------------------- loop head
        if not body_only:
            cl_ = rv(vs, 0x6100)
            cr_ = rv(vs, 0x6184)
            if cl_ == 1 or cr_ == 1:
                status = ST_EDGE
                break
        # compute the row on locals; commit only if it can be done natively
        if not body_only:
            nl0 = rv(vs, 0x6108) + rv(vs, 0x616C) + rv(vs, 0x6118)
            nl1 = rv(vs, 0x610C) + rv(vs, 0x6170) + rv(vs, 0x611C)
            nl2 = rv(vs, 0x60F8) + rv(vs, 0x6164) + rv(vs, 0x6110)
            ndest = rv(vs, V_DEST) + pitch
            nr0 = rv(vs, 0x618C) + rv(vs, 0x61F0) + rv(vs, 0x619C)
            nr1 = rv(vs, 0x6190) + rv(vs, 0x61F4) + rv(vs, 0x61A0)
            nr2 = rv(vs, 0x617C) + rv(vs, 0x61E8) + rv(vs, 0x6194)
        else:
            nl0 = rv(vs, 0x6108)
            nl1 = rv(vs, 0x610C)
            nl2 = rv(vs, 0x60F8)
            ndest = rv(vs, V_DEST)
            nr0 = rv(vs, 0x618C)
            nr1 = rv(vs, 0x6190)
            nr2 = rv(vs, 0x617C)
        nl0 &= M32; nl1 &= M32; nl2 &= M32; ndest &= M32; nr0 &= M32; nr1 &= M32; nr2 &= M32
        # ---------------------------------------------------------- row body
        eax = nr2
        ebp = nl2
        ecx = (eax - ebp + 0x2000) & M32
        n = s32(((eax >> 12) - (ebp >> 12)) & M32)
        span = n > 0
        if span:
            ok1, q_u = idiv12(nr0 - nl0, ecx)
            ok2, q_v = idiv12(nr1 - nl1, ecx)
            varbase = rv(vs, V_VARBASE)
            if not (ok1 and ok2) or (varbase & 31) != 0 or varbase > 0x40:
                status = ST_FAULT
                break
            ebx0 = 0
            a = q_v & M32
            if q_v < 0:
                ebx0 = 0x20
                a = (-q_v) & M32
            var = (ebx0 + varbase) & M32
            tab = rv(vs, V_TAB)
            cl = (a >> 8) & 0xFF
            ta = tab + (a >> 16) * 4
            if ta < 0 or ta + 4 > nmem:
                status = ST_FAULT
                break
            e2 = (rm(mem, ta) << 12) & M32
            if q_v < 0:
                e2 = (-e2) & M32
            step = ((q_u >> 4) + e2) & M32           # sar ebp,4 (q_u is signed)
            ch = (nl1 >> 8) & 0xFF
            ta2 = tab + (nl1 >> 16) * 4
            if ta2 < 0 or ta2 + 4 > nmem:
                status = ST_FAULT
                break
            e3 = (rm(mem, ta2) << 12) & M32
            ebx = ((nl0 >> 4) + e3) & M32
            tex = rv(vs, V_TEX)
            edi = ((nl2 >> 12) + ndest) & M32
            rowstep = rv(vs, V_ROWSTEP)
            group = (var + (n & 31)) >> 5
            neg = (group & 1) == 1
            opaque = group >= 2
            # pixels (into the output buffers; checked before anything is committed)
            start = npix
            bad = False
            for _ in range(n):
                esi = (s32(ebx) >> 12) + tex
                esi &= M32
                if esi >= nmem or edi >= nmem:
                    bad = True
                    break
                p = mem[esi]
                if opaque or p != 0:
                    out_addr[npix] = edi
                    out_val[npix] = p
                    npix += 1
                edi = (edi + 1) & M32
                ebx = (ebx + step) & M32
                if neg:
                    if ch < cl:
                        ebx = (ebx - rowstep) & M32
                    ch = (ch - cl) & 0xFF
                else:
                    s = ch + cl
                    if s > 255:
                        ebx = (ebx + rowstep) & M32
                    ch = s & 0xFF
            if bad:
                npix = start
                status = ST_FAULT
                break
        # ---------------------------------------------------------- commit the row
        if not body_only:
            wv(vs, 0x6100, rv(vs, 0x6100) - 1)
            wv(vs, 0x6184, rv(vs, 0x6184) - 1)
            wv(vs, 0x616C, 0); wv(vs, 0x6170, 0); wv(vs, 0x6164, 0)
            wv(vs, 0x61F0, 0); wv(vs, 0x61F4, 0); wv(vs, 0x61E8, 0)
        wv(vs, 0x6108, nl0); wv(vs, 0x610C, nl1); wv(vs, 0x60F8, nl2); wv(vs, V_DEST, ndest)
        wv(vs, 0x618C, nr0); wv(vs, 0x6190, nr1); wv(vs, 0x617C, nr2)
        if span:
            wv(vs, V_VAR, var)
            wv(vs, V_CNT, 0)
        rows += 1
        body_only = False
    res[Q_STATUS] = status
    res[Q_ROWS] = rows
    res[Q_NPIX] = npix


@njit(cache=True)
def commit_pixels(mem, out_addr, out_val, n):
    for i in range(n):
        mem[out_addr[i]] = out_val[i]


# ============================================================================ loop 2
# Perspective polygons: obj1+0x69169 head (inc [0x2D654C]; dec [0x2D6430] left rows),
# per edge u/z, v/z, 1/z with one division per row; body obj1+0x69274; opaque spans with
# 16-bit fraction stepping (ax += cx, carry adds [0x2D6534]) through the table 0x2D6550.
HEAD2 = 0x69169           # inc dword [0x2D654C] (6 bytes)
BODY2 = 0x69274           # mov eax,[0x2D64AC] (5 bytes)
BODY2_NEXT = 0x69279
VB2 = 0x2D6420
VSIZE2 = 0x130
TAB2 = 0x2D6550


@njit(cache=True, inline="always")
def rv2(vs, a):
    o = a - VB2
    return np.int64(vs[o]) | (np.int64(vs[o + 1]) << 8) | (np.int64(vs[o + 2]) << 16) | (np.int64(vs[o + 3]) << 24)


@njit(cache=True, inline="always")
def wv2(vs, a, v):
    o = a - VB2
    v &= M32
    vs[o] = v & 0xFF
    vs[o + 1] = (v >> 8) & 0xFF
    vs[o + 2] = (v >> 16) & 0xFF
    vs[o + 3] = (v >> 24) & 0xFF


@njit(cache=True, inline="always")
def idiv16(num, den):
    a = np.int64(s32(num)) << 16
    d = np.int64(s32(den))
    if d == 0:
        return False, np.int64(0)
    q = abs(a) // abs(d)
    if (a < 0) != (d < 0):
        q = -q
    if q > 0x7FFFFFFF or q < -0x80000000:
        return False, np.int64(0)
    return True, q


@njit(cache=True, inline="always")
def mulsh16(a, b):
    """imul; shrd eax,edx,16 -> bits 16..47 of the signed 64-bit product."""
    return ((np.int64(s32(a)) * np.int64(s32(b))) >> 16) & M32


@njit(cache=True)
def poly2_rows(mem, vs, first_body, max_rows, cap, out_addr, out_val, res):
    nmem = mem.shape[0]
    npix = 0
    rows = 0
    pitch = rm(mem, PITCH)
    status = ST_LIMIT
    body_only = first_body
    while rows < max_rows and npix < cap - 8192:
        if not body_only:
            if rv2(vs, 0x2D6430) == 1 or rv2(vs, 0x2D64B4) == 1:
                status = ST_EDGE
                break
            # left edge
            lx = (rv2(vs, 0x2D6428) + rv2(vs, 0x2D6494) + rv2(vs, 0x2D6440)) & M32
            ldest = (rv2(vs, 0x2D6528) + pitch) & M32
            l84 = (rv2(vs, 0x2D6484) + rv2(vs, 0x2D648C)) & M32
            l88 = (rv2(vs, 0x2D6488) + rv2(vs, 0x2D6490)) & M32
            ok, q = idiv16(l84, l88)
            if not ok:
                status = ST_FAULT
                break
            lu = (mulsh16(rv2(vs, 0x2D6450), q) + rv2(vs, 0x2D645C)) & M32
            lv = (mulsh16(rv2(vs, 0x2D6454), q) + rv2(vs, 0x2D6460)) & M32
            # right edge
            rx = (rv2(vs, 0x2D64AC) + rv2(vs, 0x2D6518) + rv2(vs, 0x2D64C4)) & M32
            r08 = (rv2(vs, 0x2D6508) + rv2(vs, 0x2D6510)) & M32
            r0c = (rv2(vs, 0x2D650C) + rv2(vs, 0x2D6514)) & M32
            ok, q = idiv16(r08, r0c)
            if not ok:
                status = ST_FAULT
                break
            ru = (mulsh16(rv2(vs, 0x2D64D4), q) + rv2(vs, 0x2D64E0)) & M32
            rvv = (mulsh16(rv2(vs, 0x2D64D8), q) + rv2(vs, 0x2D64E4)) & M32
        else:
            lx = rv2(vs, 0x2D6428); ldest = rv2(vs, 0x2D6528)
            l84 = rv2(vs, 0x2D6484); l88 = rv2(vs, 0x2D6488)
            lu = rv2(vs, 0x2D6438); lv = rv2(vs, 0x2D643C)
            rx = rv2(vs, 0x2D64AC); r08 = rv2(vs, 0x2D6508); r0c = rv2(vs, 0x2D650C)
            ru = rv2(vs, 0x2D64BC); rvv = rv2(vs, 0x2D64C0)
        # body
        ecx = (rx - lx + 0x2000) & M32
        n = s32(((rx >> 12) - (lx >> 12)) & M32)
        span = n > 0
        if span:
            ok1, q_u = idiv12(ru - lu, ecx)
            ok2, q_v = idiv12(rvv - lv, ecx)
            if not (ok1 and ok2):
                status = ST_FAULT
                break
            base = 0
            a = q_v & M32
            if q_v < 0:
                a = (-q_v) & M32
                base = 0x20
            tab = rv2(vs, 0x2D653C)
            cx = a & 0xFFFF
            ta = tab + (a >> 16) * 4
            if ta < 0 or ta + 4 > nmem:
                status = ST_FAULT
                break
            e = (rm(mem, ta) << 16) & M32
            if q_v < 0:
                e = (-e) & M32
            step = (s32((q_u + e) & M32) >> 4) & M32          # add, then sar 4
            ta2 = tab + (lv >> 16) * 4
            if ta2 < 0 or ta2 + 4 > nmem:
                status = ST_FAULT
                break
            e3 = (rm(mem, ta2) << 12) & M32
            ebx = ((lu >> 4) + e3) & M32
            tex = rv2(vs, 0x2D6538)
            edi = ((lx >> 12) + ldest) & M32
            rowstep = rv2(vs, 0x2D6534)
            entry = rm(mem, TAB2 + ((n & 31) + base) * 4)
            neg = base != 0
            ax = lv & 0xFFFF
            start = npix
            bad = False
            for _ in range(n):
                esi = ((s32(ebx) >> 12) + tex) & M32
                if esi >= nmem or edi >= nmem:
                    bad = True
                    break
                out_addr[npix] = edi
                out_val[npix] = mem[esi]
                npix += 1
                edi = (edi + 1) & M32
                ebx = (ebx + step) & M32
                if neg:
                    if ax < cx:
                        ebx = (ebx - rowstep) & M32
                    ax = (ax - cx) & 0xFFFF
                else:
                    s = ax + cx
                    if s > 0xFFFF:
                        ebx = (ebx + rowstep) & M32
                    ax = s & 0xFFFF
            if bad:
                npix = start
                status = ST_FAULT
                break
        # commit
        if not body_only:
            wv2(vs, 0x2D654C, rv2(vs, 0x2D654C) + 1)
            wv2(vs, 0x2D6430, rv2(vs, 0x2D6430) - 1)
            wv2(vs, 0x2D64B4, rv2(vs, 0x2D64B4) - 1)
            wv2(vs, 0x2D6494, 0)
            wv2(vs, 0x2D6518, 0)
        wv2(vs, 0x2D6428, lx); wv2(vs, 0x2D6528, ldest); wv2(vs, 0x2D6484, l84); wv2(vs, 0x2D6488, l88)
        wv2(vs, 0x2D6438, lu); wv2(vs, 0x2D643C, lv)
        wv2(vs, 0x2D64AC, rx); wv2(vs, 0x2D6508, r08); wv2(vs, 0x2D650C, r0c)
        wv2(vs, 0x2D64BC, ru); wv2(vs, 0x2D64C0, rvv)
        if span:
            wv2(vs, 0x2D6544, 0)
            wv2(vs, 0x2D6548, entry)
        rows += 1
        body_only = False
    res[Q_STATUS] = status
    res[Q_ROWS] = rows
    res[Q_NPIX] = npix


# ============================================================================ loop 3
# Perspective-correct polygons, divided every 16 pixels: head obj1+0x66B21
# (inc [0x2D5EF0]; dec [0x2D5D74]), body obj1+0x66C5E, block loop obj1+0x66D96, block
# entries through the table 0x2D5F20 (index r = n & 15 for the first, short block).
HEAD3 = 0x66B21           # inc dword [0x2D5EF0] (6 bytes)
BODY3 = 0x66C5E           # mov eax,[0x2D5D7C] (5 bytes)
BODY3_NEXT = 0x66C63
VB3 = 0x2D5D60
VSIZE3 = 0x1C0


@njit(cache=True, inline="always")
def rv3(vs, a):
    o = a - VB3
    return np.int64(vs[o]) | (np.int64(vs[o + 1]) << 8) | (np.int64(vs[o + 2]) << 16) | (np.int64(vs[o + 3]) << 24)


@njit(cache=True, inline="always")
def wv3(vs, a, v):
    o = a - VB3
    v &= M32
    vs[o] = v & 0xFF
    vs[o + 1] = (v >> 8) & 0xFF
    vs[o + 2] = (v >> 16) & 0xFF
    vs[o + 3] = (v >> 24) & 0xFF


@njit(cache=True, inline="always")
def mulsh12(a, b):
    return ((np.int64(s32(a)) * np.int64(s32(b))) >> 12) & M32


@njit(cache=True, inline="always")
def idiv32(a, d):
    """cdq; idiv d (32-bit signed, truncating) -> (ok, q)."""
    a = np.int64(s32(a))
    d = np.int64(s32(d))
    if d == 0:
        return False, np.int64(0)
    q = abs(a) // abs(d)
    if (a < 0) != (d < 0):
        q = -q
    if q > 0x7FFFFFFF or q < -0x80000000:
        return False, np.int64(0)
    return True, q


@njit(cache=True)
def _poly3(mem, vs, first_body, max_rows, cap, out_addr, out_val, res, transp):
    nmem = mem.shape[0]
    npix = 0
    rows = 0
    pitch = rm(mem, PITCH)
    status = ST_LIMIT
    body_only = first_body
    while rows < max_rows and npix < cap - 8192:
        tmp = vs.copy()                # this row's writes; committed when the row is done
        if not body_only:
            if rv3(vs, 0x2D5D74) == 1 or rv3(vs, 0x2D5DF8) == 1:
                status = ST_EDGE
                break
            wv3(tmp, 0x2D5EF0, rv3(tmp, 0x2D5EF0) + 1)
            wv3(tmp, 0x2D5D74, rv3(tmp, 0x2D5D74) - 1)
            wv3(tmp, 0x2D5D6C, rv3(tmp, 0x2D5D6C) + rv3(tmp, 0x2D5DD8) + rv3(tmp, 0x2D5D84))
            wv3(tmp, 0x2D5DD8, 0)
            wv3(tmp, 0x2D5EF4, rv3(tmp, 0x2D5EF4) + pitch)
            a = (rv3(tmp, 0x2D5DD0) + rv3(tmp, 0x2D5DC8)) & M32
            b = (rv3(tmp, 0x2D5DD4) + rv3(tmp, 0x2D5DCC)) & M32
            wv3(tmp, 0x2D5DC8, a)
            wv3(tmp, 0x2D5DCC, b)
            ok, q = idiv16(a, b)
            if not ok:
                status = ST_FAULT
                break
            wv3(tmp, 0x2D5D7C, mulsh16(rv3(tmp, 0x2D5D94), q) + rv3(tmp, 0x2D5DA0))
            wv3(tmp, 0x2D5D80, mulsh16(rv3(tmp, 0x2D5D98), q) + rv3(tmp, 0x2D5DA4))
            wv3(tmp, 0x2D5E94, mulsh16(rv3(tmp, 0x2D5D9C), q) + rv3(tmp, 0x2D5DA8))
            wv3(tmp, 0x2D5DF8, rv3(tmp, 0x2D5DF8) - 1)
            wv3(tmp, 0x2D5DF0, rv3(tmp, 0x2D5DF0) + rv3(tmp, 0x2D5E5C) + rv3(tmp, 0x2D5E08))
            wv3(tmp, 0x2D5E5C, 0)
            a = (rv3(tmp, 0x2D5E54) + rv3(tmp, 0x2D5E4C)) & M32
            b = (rv3(tmp, 0x2D5E58) + rv3(tmp, 0x2D5E50)) & M32
            wv3(tmp, 0x2D5E4C, a)
            wv3(tmp, 0x2D5E50, b)
            ok, q = idiv16(a, b)
            if not ok:
                status = ST_FAULT
                break
            wv3(tmp, 0x2D5E00, mulsh16(rv3(tmp, 0x2D5E18), q) + rv3(tmp, 0x2D5E24))
            wv3(tmp, 0x2D5E04, mulsh16(rv3(tmp, 0x2D5E1C), q) + rv3(tmp, 0x2D5E28))
            wv3(tmp, 0x2D5E98, mulsh16(rv3(tmp, 0x2D5E20), q) + rv3(tmp, 0x2D5E2C))
        # ------------------------------------------------------------ body
        u0 = rv3(tmp, 0x2D5D7C)
        wv3(tmp, 0x2D5EC0, u0)
        wv3(tmp, 0x2D5EA8, u0)
        wv3(tmp, 0x2D5E9C, rv3(tmp, 0x2D5E00) - u0)
        v0 = rv3(tmp, 0x2D5D80)
        wv3(tmp, 0x2D5EC4, v0)
        wv3(tmp, 0x2D5EAC, v0)
        wv3(tmp, 0x2D5EA0, rv3(tmp, 0x2D5E04) - v0)
        xr = rv3(tmp, 0x2D5DF0)
        xl = rv3(tmp, 0x2D5D6C)
        ecx = (xr - xl) & M32
        n = s32(((xr >> 12) - (xl >> 12)) & M32)
        fault = False
        start = npix
        if n > 0:
            r = n & 15
            t = r if r else 16
            ok1, q1 = idiv12(((t << 12) - (xl & 0xFFF)) & M32, ecx)
            z = rv3(tmp, 0x2D5E94)
            z98 = rv3(tmp, 0x2D5E98)
            zd = (z - z98) & M32
            ok2, q2 = idiv12(((((xl >> 12) + n) << 12) - xl) & M32, ecx)
            if not (ok1 and ok2):
                status = ST_FAULT
                break
            ed0 = mulsh12(q1, z)
            ed4 = (mulsh12(q1, zd) + z98) & M32
            ok3, d8 = idiv32(mulsh12(q2, z), n)
            ok4, dc = idiv32(mulsh12(q2, zd), n)
            if not (ok3 and ok4):
                status = ST_FAULT
                break
            d8 = (d8 << 4) & M32
            dc = (dc << 4) & M32
            ed0 = (ed0 - d8) & M32
            ed4 = (ed4 - dc) & M32
            wv3(tmp, 0x2D5ED8, d8)
            wv3(tmp, 0x2D5EDC, dc)
            edi = ((xl >> 12) + rv3(tmp, 0x2D5EF4)) & M32
            blocks = (n >> 4) + (1 if r else 0)
            tab = rv3(tmp, 0x2D5F08)
            tex = rv3(tmp, 0x2D5F04)
            rowstep0 = rv3(tmp, 0x2D5F00)
            first = r                      # pixels in the first (short) block; 0 = a full one
            for _blk in range(blocks):
                e84 = rv3(tmp, 0x2D5EC0)
                e88 = rv3(tmp, 0x2D5EC4)
                f18 = (e88 << 16) & M32
                ed0 = (ed0 + d8) & M32
                ed4 = (ed4 + dc) & M32
                ok, q = idiv16(ed0, ed4)
                if not ok:
                    fault = True
                    break
                ec0 = (mulsh16(rv3(tmp, 0x2D5E9C), q) + rv3(tmp, 0x2D5EA8)) & M32
                ec4 = (mulsh16(rv3(tmp, 0x2D5EA0), q) + rv3(tmp, 0x2D5EAC)) & M32
                ta = tab + (e88 >> 16) * 4
                if ta < 0 or ta + 4 > nmem:
                    fault = True
                    break
                ebx = (((rm(mem, ta) << 12) & M32) + (e84 >> 4)) & M32
                f1c = rowstep0
                if first:
                    okA, qa = idiv32(ec0 - e84, first)
                    okB, qb = idiv32(ec4 - e88, first)
                    if not (okA and okB):
                        fault = True
                        break
                    ebp = qa >> 4
                    eax = qb
                else:
                    ebp = (s32(ec0 - e84) >> 4) >> 4
                    eax = s32(ec4 - e88) >> 4
                cx = eax
                if eax < 0:
                    f1c = (-f1c) & M32
                    eax = -eax
                ta2 = tab + ((eax & M32) >> 16) * 4
                if ta2 < 0 or ta2 + 4 > nmem:
                    fault = True
                    break
                e = (rm(mem, ta2) << 12) & M32
                if cx < 0:
                    e = (-e) & M32
                    f18 = (-f18) & M32
                    cx = -cx
                step = (ebp + e) & M32
                cstep = (cx << 16) & M32
                cnt = first if first else 16
                for k in range(cnt):
                    esi = ((s32(ebx) >> 12) + tex) & M32
                    if esi >= nmem or edi >= nmem:
                        fault = True
                        break
                    p = mem[esi]
                    if not transp or p != 0:
                        out_addr[npix] = edi
                        out_val[npix] = p
                        npix += 1
                    edi = (edi + 1) & M32
                    if k < cnt - 1:            # the block's last pixel does not step
                        ebx = (ebx + step) & M32
                        s = f18 + cstep
                        if s > M32:
                            ebx = (ebx + f1c) & M32
                        f18 = s & M32
                if fault:
                    break
                wv3(tmp, 0x2D5E84, e84)
                wv3(tmp, 0x2D5E88, e88)
                wv3(tmp, 0x2D5EC0, ec0)
                wv3(tmp, 0x2D5EC4, ec4)
                wv3(tmp, 0x2D5F18, f18)
                wv3(tmp, 0x2D5F1C, f1c)
                first = 0
            if fault:
                npix = start
                status = ST_FAULT
                break
            wv3(tmp, 0x2D5ED0, ed0)
            wv3(tmp, 0x2D5ED4, ed4)
            wv3(tmp, 0x2D5F10, 0)
            wv3(tmp, 0x2D5F14, 0)
        vs[:] = tmp
        rows += 1
        body_only = False
    res[Q_STATUS] = status
    res[Q_ROWS] = rows
    res[Q_NPIX] = npix


@njit(cache=True)
def poly3_rows(mem, vs, first_body, max_rows, cap, out_addr, out_val, res):
    _poly3(mem, vs, first_body, max_rows, cap, out_addr, out_val, res, False)


# loop 3t: the transparent twin of loop 3 (texel 0 = keep the pixel), same variables:
# head obj1+0x670DC, body obj1+0x67219, blocks through the table 0x2D5F60.
HEAD3T = 0x670DC
BODY3T = 0x67219
BODY3T_NEXT = 0x6721E


@njit(cache=True)
def poly3t_rows(mem, vs, first_body, max_rows, cap, out_addr, out_val, res):
    _poly3(mem, vs, first_body, max_rows, cap, out_addr, out_val, res, True)
