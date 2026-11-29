"""Native (numba) floor/ceiling span mapper: obj1+0x69E81 .. 0x6A162 (one screen row).

Reconstructed from a trace of the executed code. Per row: n pixels in passes of 16 (a
remainder pass of r = n & 15 pixels first). Per pass: advance the perspective
accumulators, one 64-bit idiv for the pass's end texture coordinates, a row-table
lookup, then the unrolled pixel copy with a 16.16 carry that steps to the next texture
row. All arithmetic is 32-bit two's complement exactly as the original.
Computed in two phases: everything goes to scratch first and is committed only when no
step would fault (e.g. idiv overflow); otherwise the emulator runs that row itself.
"""
import numpy as np
from numba import njit

ENTRY = 0x69E81          # add edi,[0x2D67E0]
EXIT = 0x6A162           # jmp 0x269C29

# state variables (all 32-bit)
V_DEST = 0x2D67E0
V_N = 0x2D67FC
V_R = 0x2D6800
V_S = 0x2D67AC
V_T = 0x2D67B0
V_S0 = 0x2D6770
V_T0 = 0x2D6774
V_FRAC = 0x2D6804
V_A, V_DA = 0x2D67BC, 0x2D67C4
V_B, V_DB = 0x2D67C0, 0x2D67C8
V_MS, V_MT = 0x2D6788, 0x2D678C
V_AS, V_AT = 0x2D6794, 0x2D6798
V_ROWTAB = 0x2D67F4
V_ROWSTEP = 0x2D67EC
V_TEX = 0x2D67F0
V_STEP = 0x2D6808

# result slots (int64 array): regs + vars to commit
R_OK, R_EAX, R_EBX, R_ECX, R_EDX, R_ESI, R_EDI, R_EBP, R_NPIX = range(9)
R_S, R_T, R_S0, R_T0, R_FRAC, R_A, R_B, R_STEP = range(9, 17)


@njit(cache=True, inline="always")
def r32(mem, a):
    return (np.int64(mem[a]) | (np.int64(mem[a + 1]) << 8) | (np.int64(mem[a + 2]) << 16)
            | (np.int64(mem[a + 3]) << 24))


@njit(cache=True, inline="always")
def s32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


@njit(cache=True, inline="always")
def u32(v):
    return v & 0xFFFFFFFF


@njit(cache=True, inline="always")
def idiv_trunc(num, den):
    """x86 idiv quotient (truncates toward zero). Caller checks den != 0."""
    q = abs(num) // abs(den)
    return -q if (num < 0) != (den < 0) else q


@njit(cache=True)
def floor_span(mem, edi, out_addr, out_val, res):
    res[R_OK] = 0
    edi = u32(edi + r32(mem, V_DEST))
    n = r32(mem, V_N)
    r = r32(mem, V_R)
    if n <= 0 or n > out_addr.shape[0]:
        return
    passes = (n >> 4) + (1 if (n & 15) else 0)

    S = r32(mem, V_S); T = r32(mem, V_T)
    A = r32(mem, V_A); DA = r32(mem, V_DA)
    B = r32(mem, V_B); DB = r32(mem, V_DB)
    MS = s32(r32(mem, V_MS)); MT = s32(r32(mem, V_MT))
    AS = r32(mem, V_AS); AT = r32(mem, V_AT)
    rowtab = r32(mem, V_ROWTAB)
    rowstep = r32(mem, V_ROWSTEP)
    tex = r32(mem, V_TEX)
    S0 = 0; T0 = 0; frac = 0; step = 0
    eax = 0; ebx = 0; ecx = 0; edx = 0; esi = 0; ebp = 0
    npix = 0

    for p in range(passes):
        S0 = S
        T0 = T
        frac = u32(T0 << 16)
        A = u32(A + DA)
        B = u32(B + DB)
        sA = s32(A); sB = s32(B)
        if sB == 0:
            return
        q = idiv_trunc(sA << 16, sB)
        if q > 0x7FFFFFFF or q < -0x80000000:
            return                                   # would be #DE: leave it to the emulator
        ebp = q
        S = u32(((MS * q) >> 16) + AS)
        T = u32(((MT * q) >> 16) + AT)
        ebx = u32((r32(mem, u32(rowtab + (T0 >> 16) * 4)) << 12) + (S0 >> 4))
        step = rowstep
        if r != 0:
            ebp = idiv_trunc(s32(S - S0), s32(r)) >> 4
            eax = s32(idiv_trunc(s32(T - T0), s32(r)))
            ecx = eax
        else:
            ebp = (s32(S - S0) >> 4) >> 4
            eax = s32(T - T0) >> 4
            ecx = eax
        if eax < 0:
            step = u32(-s32(step))
            eax = -eax
        eax = u32(r32(mem, u32(rowtab + (u32(eax) >> 16) * 4)) << 12)
        if s32(ecx) < 0:
            eax = u32(-s32(eax))
            frac = u32(-s32(frac))
            ecx = -ecx
        ebp = u32(ebp + eax)
        ecx = u32(ecx << 16)
        edx = tex
        esi = u32((s32(ebx) >> 12) + edx)
        count = 16
        if r != 0:
            count = r
            eax = r
            r = 0
        for k in range(count):
            out_addr[npix] = edi
            out_val[npix] = mem[esi]
            npix += 1
            edi = u32(edi + 1)
            if k < count - 1:
                ebx = u32(ebx + ebp)
                f = frac + ecx
                frac = u32(f)
                if f > 0xFFFFFFFF:
                    ebx = u32(ebx + step)
                esi = u32((s32(ebx) >> 12) + edx)
        esi = u32(esi + 1)                           # the last movsb advances esi too

    res[R_EAX] = u32(eax); res[R_EBX] = ebx; res[R_ECX] = ecx; res[R_EDX] = edx
    res[R_ESI] = esi; res[R_EDI] = edi; res[R_EBP] = ebp; res[R_NPIX] = npix
    res[R_S] = S; res[R_T] = T; res[R_S0] = S0; res[R_T0] = T0; res[R_FRAC] = frac
    res[R_A] = A; res[R_B] = B; res[R_STEP] = step
    res[R_OK] = 1


# ---------------------------------------------------------------------------- row loop
# Whole polygon rows natively: obj1+0x69C29 (row-loop head) .. back to the head, for as
# long as neither edge counter runs out (then the emulator does that row: it calls the
# edge setup routines 0x26A7A2 / 0x26A92F). State variables live in VBASE..VBASE+VSIZE and
# are processed on a copy, committed row by row.
ROW_HEAD = 0x69C29        # inc dword [0x2D67DC]  (6 bytes)
VBASE, VSIZE = 0x2D6600, 0x240
V_PITCH = 0x2D3A74        # pitch (= row table[1]; the table may be moved, see widescreen.py)

# result slots for floor_rows
Q_ROWS, Q_STATUS, Q_NPIX = 0, 1, 2
Q_EAX, Q_EBX, Q_ECX, Q_EDX, Q_ESI, Q_EDI, Q_EBP = 3, 4, 5, 6, 7, 8, 9
ST_EDGE, ST_LIMIT, ST_FAULT = 1, 2, 3


@njit(cache=True, inline="always")
def v32(vs, a):
    o = a - VBASE
    return (np.int64(vs[o]) | (np.int64(vs[o + 1]) << 8) | (np.int64(vs[o + 2]) << 16)
            | (np.int64(vs[o + 3]) << 24))


@njit(cache=True, inline="always")
def w32v(vs, a, v):
    o = a - VBASE
    v &= 0xFFFFFFFF
    vs[o] = v & 0xFF
    vs[o + 1] = (v >> 8) & 0xFF
    vs[o + 2] = (v >> 16) & 0xFF
    vs[o + 3] = (v >> 24) & 0xFF


@njit(cache=True, inline="always")
def mulhi_lo(a, b, shift):
    """imul a*b (signed 32x32->64), shrd by shift: returns (low32 result, high dword edx)."""
    p = s32(a) * s32(b)
    return u32(p >> shift), u32(p >> 32)


@njit(cache=True)
def floor_rows(mem, vs, scratch, regs_in, max_rows, max_pix, out_addr, out_val, res):
    """Run polygon rows. vs: copy of the state variables (updated in place per committed
    row; scratch is a same-size work buffer). regs_in: eax..ebp at the head."""
    eax = regs_in[0]; ebx = regs_in[1]; ecx = regs_in[2]; edx = regs_in[3]
    esi = regs_in[4]; edi = regs_in[5]; ebp = regs_in[6]
    rows = 0
    npix = 0
    status = ST_LIMIT
    pitch = r32(mem, V_PITCH)
    while rows < max_rows:
        if v32(vs, 0x2D6660) == 1 or v32(vs, 0x2D66E4) == 1:
            status = ST_EDGE
            break
        if npix + 1024 > max_pix:
            status = ST_LIMIT
            break
        scratch[:] = vs[:]
        s = scratch
        w32v(s, 0x2D67DC, v32(s, 0x2D67DC) + 1)
        # ---- left edge (0x69C41 .. 0x69CCB)
        w32v(s, 0x2D6660, v32(s, 0x2D6660) - 1)
        a = u32(v32(s, 0x2D66C4) + v32(s, 0x2D6670)); w32v(s, 0x2D66C4, 0)
        w32v(s, 0x2D6658, v32(s, 0x2D6658) + a)
        w32v(s, 0x2D67E0, v32(s, 0x2D67E0) + pitch)
        a = u32(v32(s, 0x2D66BC) + v32(s, 0x2D66B4)); w32v(s, 0x2D66B4, a)
        b = u32(v32(s, 0x2D66C0) + v32(s, 0x2D66B8)); w32v(s, 0x2D66B8, b)
        if s32(b) == 0:
            status = ST_FAULT; break
        q = idiv_trunc(s32(a) << 16, s32(b))
        if q > 0x7FFFFFFF or q < -0x80000000:
            status = ST_FAULT; break
        lo, hi = mulhi_lo(v32(s, 0x2D6680), q, 16); w32v(s, 0x2D6668, lo + v32(s, 0x2D668C))
        lo, hi = mulhi_lo(v32(s, 0x2D6684), q, 16); w32v(s, 0x2D666C, lo + v32(s, 0x2D6690))
        lo, hi = mulhi_lo(v32(s, 0x2D6688), q, 16); w32v(s, 0x2D6780, lo + v32(s, 0x2D6694))
        # ---- right edge (0x69CE2 .. 0x69D61)
        w32v(s, 0x2D66E4, v32(s, 0x2D66E4) - 1)
        a = u32(v32(s, 0x2D6748) + v32(s, 0x2D66F4)); w32v(s, 0x2D6748, 0)
        w32v(s, 0x2D66DC, v32(s, 0x2D66DC) + a)
        a = u32(v32(s, 0x2D6740) + v32(s, 0x2D6738)); w32v(s, 0x2D6738, a)
        b = u32(v32(s, 0x2D6744) + v32(s, 0x2D673C)); w32v(s, 0x2D673C, b)
        if s32(b) == 0:
            status = ST_FAULT; break
        q = idiv_trunc(s32(a) << 16, s32(b))
        if q > 0x7FFFFFFF or q < -0x80000000:
            status = ST_FAULT; break
        r_ebx = b
        lo, hi = mulhi_lo(v32(s, 0x2D6704), q, 16); w32v(s, 0x2D66EC, lo + v32(s, 0x2D6710))
        lo, hi = mulhi_lo(v32(s, 0x2D6708), q, 16); w32v(s, 0x2D66F0, lo + v32(s, 0x2D6714))
        lo, hi = mulhi_lo(v32(s, 0x2D670C), q, 16); w32v(s, 0x2D6784, lo + v32(s, 0x2D6718))
        r_edx = hi
        # ---- common (0x69D66 .. 0x69DB5)
        t = v32(s, 0x2D6668)
        w32v(s, 0x2D67AC, t); w32v(s, 0x2D6794, t); w32v(s, 0x2D6788, v32(s, 0x2D66EC) - t)
        t = v32(s, 0x2D666C)
        w32v(s, 0x2D67B0, t); w32v(s, 0x2D6798, t); w32v(s, 0x2D678C, v32(s, 0x2D66F0) - t)
        xr = v32(s, 0x2D66DC)
        xl = v32(s, 0x2D6658)
        r_ecx = u32(xr - xl)
        n = (xr >> 12) - (xl >> 12)
        r_ebp = xl >> 12                 # shr ebp,0xc happens before the empty-row test
        if n <= 0:
            # empty row: back to the head with these registers
            eax = u32(n); ebx = r_ebx; ecx = r_ecx; edx = r_edx; ebp = r_ebp
            vs[:] = scratch[:]
            rows += 1
            continue
        # ---- span setup (0x69DBB .. 0x69E7E)
        w32v(s, 0x2D67FC, n)
        rr = n & 15
        w32v(s, 0x2D6800, rr)
        e = (16 if rr == 0 else rr) << 12
        e = s32(u32(e - (xl & 0xFFF)))
        dv = s32(r_ecx)
        if dv == 0:
            status = ST_FAULT; break
        q = idiv_trunc(e << 12, dv)
        if q > 0x7FFFFFFF or q < -0x80000000:
            status = ST_FAULT; break
        m6780 = v32(s, 0x2D6780); m6784 = v32(s, 0x2D6784)
        lo, hi = mulhi_lo(q, m6780, 12); w32v(s, 0x2D67BC, lo)
        dz = u32(m6780 - m6784)
        lo, hi = mulhi_lo(q, dz, 12); w32v(s, 0x2D67C0, lo + m6784)
        e = s32(u32((((xl >> 12) + n) << 12) - xl))
        q = idiv_trunc(e << 12, dv)
        if q > 0x7FFFFFFF or q < -0x80000000:
            status = ST_FAULT; break
        lo, hi = mulhi_lo(q, m6780, 12)
        d = idiv_trunc(s32(lo), n)
        if d > 0x7FFFFFFF or d < -0x80000000:
            status = ST_FAULT; break
        d = u32(d << 4)
        w32v(s, 0x2D67C4, d); w32v(s, 0x2D67BC, v32(s, 0x2D67BC) - d)
        lo, hi = mulhi_lo(q, dz, 12)
        d = idiv_trunc(s32(lo), n)
        if d > 0x7FFFFFFF or d < -0x80000000:
            status = ST_FAULT; break
        d = u32(d << 4)
        w32v(s, 0x2D67C8, d); w32v(s, 0x2D67C0, v32(s, 0x2D67C0) - d)
        # ---- the span itself (0x69E81 .. 0x6A162)
        ok, reax, rebx, recx, redx, resi, redi, rebp, cnt = span_on_vars(
            mem, s, u32(xl >> 12), out_addr, out_val, npix)
        if not ok:
            status = ST_FAULT; break
        eax = reax; ebx = rebx; ecx = recx; edx = redx; esi = resi; edi = redi; ebp = rebp
        npix += cnt
        vs[:] = scratch[:]
        rows += 1
    res[Q_ROWS] = rows; res[Q_STATUS] = status; res[Q_NPIX] = npix
    res[Q_EAX] = u32(eax); res[Q_EBX] = u32(ebx); res[Q_ECX] = u32(ecx); res[Q_EDX] = u32(edx)
    res[Q_ESI] = u32(esi); res[Q_EDI] = u32(edi); res[Q_EBP] = u32(ebp)


@njit(cache=True)
def span_on_vars(mem, s, edi, out_addr, out_val, base):
    """floor_span working on the variable copy s; pixels appended at out[base:]."""
    edi = u32(edi + v32(s, V_DEST))
    n = v32(s, V_N)
    r = v32(s, V_R)
    if n <= 0:
        return False, 0, 0, 0, 0, 0, 0, 0, 0
    passes = (n >> 4) + (1 if (n & 15) else 0)
    S = v32(s, V_S); T = v32(s, V_T)
    A = v32(s, V_A); DA = v32(s, V_DA)
    B = v32(s, V_B); DB = v32(s, V_DB)
    MS = s32(v32(s, V_MS)); MT = s32(v32(s, V_MT))
    AS = v32(s, V_AS); AT = v32(s, V_AT)
    rowtab = v32(s, V_ROWTAB); rowstep = v32(s, V_ROWSTEP); tex = v32(s, V_TEX)
    S0 = 0; T0 = 0; frac = 0; step = 0
    eax = 0; ebx = 0; ecx = 0; edx = 0; esi = 0; ebp = 0
    npix = 0
    for p in range(passes):
        S0 = S; T0 = T
        frac = u32(T0 << 16)
        A = u32(A + DA); B = u32(B + DB)
        sA = s32(A); sB = s32(B)
        if sB == 0:
            return False, 0, 0, 0, 0, 0, 0, 0, 0
        q = idiv_trunc(sA << 16, sB)
        if q > 0x7FFFFFFF or q < -0x80000000:
            return False, 0, 0, 0, 0, 0, 0, 0, 0
        ebp = q
        S = u32(((MS * q) >> 16) + AS)
        T = u32(((MT * q) >> 16) + AT)
        ebx = u32((r32(mem, u32(rowtab + (T0 >> 16) * 4)) << 12) + (S0 >> 4))
        step = rowstep
        if r != 0:
            ebp = idiv_trunc(s32(S - S0), s32(r)) >> 4
            eax = s32(idiv_trunc(s32(T - T0), s32(r)))
            ecx = eax
        else:
            ebp = (s32(S - S0) >> 4) >> 4
            eax = s32(T - T0) >> 4
            ecx = eax
        if eax < 0:
            step = u32(-s32(step))
            eax = -eax
        eax = u32(r32(mem, u32(rowtab + (u32(eax) >> 16) * 4)) << 12)
        if s32(ecx) < 0:
            eax = u32(-s32(eax))
            frac = u32(-s32(frac))
            ecx = -ecx
        ebp = u32(ebp + eax)
        ecx = u32(ecx << 16)
        edx = tex
        esi = u32((s32(ebx) >> 12) + edx)
        count = 16
        if r != 0:
            count = r
            eax = r
            r = 0
        for k in range(count):
            out_addr[base + npix] = edi
            out_val[base + npix] = mem[esi]
            npix += 1
            edi = u32(edi + 1)
            if k < count - 1:
                ebx = u32(ebx + ebp)
                f = frac + ecx
                frac = u32(f)
                if f > 0xFFFFFFFF:
                    ebx = u32(ebx + step)
                esi = u32((s32(ebx) >> 12) + edx)
        esi = u32(esi + 1)
    w32v(s, V_S, S); w32v(s, V_T, T); w32v(s, V_S0, S0); w32v(s, V_T0, T0)
    w32v(s, V_FRAC, frac); w32v(s, V_A, A); w32v(s, V_B, B); w32v(s, V_STEP, step)
    w32v(s, V_N, 0); w32v(s, V_R, 0)
    return True, u32(eax), ebx, ecx, edx, esi, edi, ebp, npix


@njit(cache=True)
def commit_pixels(mem, out_addr, out_val, npix):
    for i in range(npix):
        mem[out_addr[i]] = out_val[i]
