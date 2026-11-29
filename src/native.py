"""Native (numba) replacements for the game's hottest 3D inner loops.

wall column mapper (obj1+0x67EC5 .. 0x68073), unrolled x32 in the original:
    for each pixel:  [edi] = [esi];  edi += pitch (1 + ebp);  ebx += edx;
                     esi = ecx + (ebx >> 12)          (arithmetic shift, 20.12 fixed point)
    pixel count in [0x2D6024]; on exit [0x2D6024] = 0 and execution continues at 0x68073.

Modes:
  shadow  compute the result natively but let the emulated loop run, then compare
          registers and every written pixel at the loop exit (validation)
  on      run natively and jump straight to the loop exit
"""
import numpy as np
from numba import njit
from unicorn import UC_HOOK_CODE
from unicorn import x86_const as X

WALL_ENTRY = 0x67EC5
WALL_EXIT = 0x68073
WALL_COUNT = 0x2D6024


@njit(cache=True)
def _s32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


@njit(cache=True)
def wall_column(mem, ebx, ecx, edx, edi, step, n, write, out_addr, out_val):
    """Run n pixels. Returns (edi, ebx). With write=False only records what it would write."""
    ebx = _s32(ebx)
    edx = _s32(edx)
    for i in range(n):
        src = (ecx + (ebx >> 12)) & 0xFFFFFFFF
        v = mem[src]
        if write:
            mem[edi] = v
        else:
            out_addr[i] = edi
            out_val[i] = v
        edi = (edi + step) & 0xFFFFFFFF
        ebx = _s32(ebx + edx)
    return edi, ebx & 0xFFFFFFFF


class NativeRenderer:
    def __init__(self, m, log, mode="on"):
        self.m, self.log, self.mode = m, log, mode
        obj1 = m.obj_load[1]
        self.entry = obj1 + WALL_ENTRY
        self.exit = obj1 + WALL_EXIT
        self.calls = 0
        self.pixels = 0
        self.checked = 0
        self.mismatches = 0
        self.pending = None
        self.buf_addr = np.zeros(4096, dtype=np.int64)
        self.buf_val = np.zeros(4096, dtype=np.uint8)
        # warm up the JIT so the first in-game call is not slow
        import splash
        splash.renderer_step("wall columns")
        wall_column(m.mem, 0, 0, 0, 0, 1, 1, False, self.buf_addr, self.buf_val)
        if mode == "shadow":
            m.mu.hook_add(UC_HOOK_CODE, self._on_entry, None, self.entry, self.entry)
            m.mu.hook_add(UC_HOOK_CODE, self._on_exit, None, self.exit, self.exit)
        else:
            # Patch the loop entry (mov eax,[0x2D6024], 5 bytes) with INT F1h + NOPs: a
            # synchronous trap with no code hook (code hooks slow every instruction when
            # counting) and no EIP redirect from inside a code hook.
            orig = m.read(self.entry, 5)
            if orig != bytes([0xA1]) + (WALL_COUNT).to_bytes(4, "little"):
                raise RuntimeError(f"unexpected bytes at wall mapper entry: {orig.hex()}")
            m.write_code_safe(self.entry, bytes([0xCD, 0xF1, 0x90, 0x90, 0x90]))
            m.int_handlers[0xF1] = self._on_trap
        log(f"[native] wall column mapper: {mode}")
        splash.renderer_step("floors and ceilings")
        self._init_floor(mode)
        splash.renderer_step("walls")
        self._init_wallseg(mode)
        splash.renderer_step("polygons")
        self._init_poly(mode)
        self._init_clear(mode)
        splash.status("Starting the game...")

    # ------------------------------------------------------------------ wall segments
    def _init_wallseg(self, mode):
        import native_wall as nw
        self.nw = nw
        m = self.m
        obj1 = m.obj_load[1]
        self.w_head = obj1 + nw.HEAD
        self.w_ret = obj1 + nw.RET
        self.w_regs = np.zeros(7, dtype=np.int64)
        self.w_res = np.zeros(10, dtype=np.int64)
        self.w_addr = np.zeros(1 << 16, dtype=np.int64)
        self.w_val = np.zeros(1 << 16, dtype=np.uint8)
        self.w_calls = self.w_cols = self.w_fault = self.w_checked = self.w_mism = 0
        self.w_pending = None
        vs = m.mem[nw.VBASE:nw.VBASE + nw.VSIZE].copy()
        nw.wall_cols(m.mem, vs, self.w_regs, 0, False, self.w_addr, self.w_val, self.w_res)   # JIT warm-up
        if mode == "shadow":
            m.mu.hook_add(UC_HOOK_CODE, self._wall_shadow, None, self.w_head, self.w_head)
            m.mu.hook_add(UC_HOOK_CODE, self._wall_shadow, None, self.w_ret, self.w_ret)
        else:
            orig = m.read(self.w_head, 7)
            if orig != bytes([0xF6, 0x05]) + (0x2D6048).to_bytes(4, "little") + b"\xFF":
                raise RuntimeError(f"unexpected bytes at wall loop head: {orig.hex()}")
            m.write_code_safe(self.w_head, bytes([0xCD, 0xF3, 0x90, 0x90, 0x90, 0x90, 0x90]))
            m.int_handlers[0xF3] = self._wall_trap
        self.log(f"[native] wall segment loop: {mode}")

    def _wall_trap(self, m):
        """INT F3h at the wall column-loop head: draw the rest of the wall segment natively."""
        nw, mu = self.nw, m.mu
        self._read_regs_into(mu, self.w_regs)
        vs = m.mem[nw.VBASE:nw.VBASE + nw.VSIZE].copy()
        nw.wall_cols(m.mem, vs, self.w_regs, 1 << 30, True, self.w_addr, self.w_val, self.w_res)
        res = self.w_res
        cols = int(res[nw.W_COLS])
        self.w_calls += 1
        if cols:
            m.mem[nw.VBASE:nw.VBASE + nw.VSIZE] = vs
            for i, r in enumerate(self.RREGS):
                mu.reg_write(getattr(X, "UC_X86_REG_" + r), int(res[i]))
            self.w_cols += cols
        if int(res[nw.W_STATUS]) == nw.S_DONE:
            mu.reg_write(X.UC_X86_REG_EIP, self.w_ret)
            return
        # this column goes to the emulator: emulate the patched `test byte [0x2D6048],0xFF`
        self.w_fault += 1
        b = int(m.mem[0x2D6048])
        fl = mu.reg_read(X.UC_X86_REG_EFLAGS) & ~(0x40 | 0x80 | 0x01 | 0x800 | 0x04)
        if b == 0:
            fl |= 0x40                                       # ZF
        if b & 0x80:
            fl |= 0x80                                       # SF
        if bin(b).count("1") % 2 == 0:
            fl |= 0x04                                       # PF
        mu.reg_write(X.UC_X86_REG_EFLAGS, fl)
        mu.reg_write(X.UC_X86_REG_EIP, self.w_head + 7)

    def _read_regs_into(self, uc, arr):
        for i, r in enumerate(self.RREGS):
            arr[i] = uc.reg_read(getattr(X, "UC_X86_REG_" + r))

    def _wall_shadow(self, uc, addr, size, _ud):
        nw, m = self.nw, self.m
        p = self.w_pending
        self.w_pending = None
        if p is not None:
            regs, vs_pred, addrs, vals, expect = p
            bad = []
            if addr != expect:
                bad.append(f"arrived at {addr:08X}, expected {expect:08X}")
            for i, r in enumerate(self.RREGS):
                got = uc.reg_read(getattr(X, "UC_X86_REG_" + r))
                if got != int(regs[i]):
                    bad.append(f"{r} emu={got:08X} nat={int(regs[i]):08X}")
            cur = m.mem[nw.VBASE:nw.VBASE + nw.VSIZE]
            diff = np.nonzero(cur != vs_pred)[0]
            if len(diff):
                bad.append("vars differ at " + ",".join(f"{nw.VBASE + int(o):X}" for o in diff[:6]))
            if len(vals) and not np.array_equal(m.mem[addrs], vals):
                bad.append(f"pixels differ ({int((m.mem[addrs] != vals).sum())}/{len(vals)})")
            self.w_checked += 1
            if bad:
                self.w_mism += 1
                if self.w_mism <= 8:
                    self.log("[native] wall column MISMATCH: " + "; ".join(bad))
        if addr != self.w_head:
            return
        self._read_regs_into(uc, self.w_regs)
        vs = m.mem[nw.VBASE:nw.VBASE + nw.VSIZE].copy()
        nw.wall_cols(m.mem, vs, self.w_regs, 1, False, self.w_addr, self.w_val, self.w_res)
        res = self.w_res
        if int(res[nw.W_COLS]) == 1:
            n = int(res[nw.W_NPIX])
            expect = self.w_ret if int(res[nw.W_STATUS]) == nw.S_DONE else self.w_head
            self.w_pending = (res[:7].copy(), vs.copy(), self.w_addr[:n].copy(), self.w_val[:n].copy(), expect)
            self.w_cols += 1

    # ------------------------------------------------------------------ floors/ceilings
    def _init_floor(self, mode):
        import native_floor as nf
        self.nf = nf
        obj1 = self.m.obj_load[1]
        self.f_entry = obj1 + nf.ENTRY
        self.f_exit = obj1 + nf.EXIT
        self.f_calls = self.f_pixels = self.f_bail = self.f_checked = self.f_mism = 0
        self.f_addr = np.zeros(8192, dtype=np.int64)
        self.f_val = np.zeros(8192, dtype=np.uint8)
        self.f_res = np.zeros(17, dtype=np.int64)
        self.f_pending = None
        nf.floor_span(self.m.mem, 0, self.f_addr, self.f_val, self.f_res)      # JIT warm-up
        nf.commit_pixels(self.m.mem, self.f_addr, self.f_val, 0)
        m = self.m
        # row loop (whole polygons) -----------------------------------------------
        self.r_head = obj1 + nf.ROW_HEAD
        self.r_addr = np.zeros(1 << 20, dtype=np.int64)
        self.r_val = np.zeros(1 << 20, dtype=np.uint8)
        self.r_res = np.zeros(10, dtype=np.int64)
        self.r_regs = np.zeros(7, dtype=np.int64)
        self.r_scratch = np.zeros(nf.VSIZE, dtype=np.uint8)
        self.r_calls = self.r_rows = self.r_edge = self.r_fault = self.r_checked = self.r_mism = 0
        self.r_pending = None
        vs = m.mem[nf.VBASE:nf.VBASE + nf.VSIZE].copy()
        nf.floor_rows(m.mem, vs, self.r_scratch, self.r_regs, 0, 1 << 20, self.r_addr, self.r_val, self.r_res)
        if mode == "shadow":
            m.mu.hook_add(UC_HOOK_CODE, self._rows_shadow, None, self.r_head, self.r_head)
        else:
            orig = m.read(self.r_head, 6)
            if orig != bytes([0xFF, 0x05]) + (0x2D67DC).to_bytes(4, "little"):
                raise RuntimeError(f"unexpected bytes at floor row loop head: {orig.hex()}")
            m.write_code_safe(self.r_head, bytes([0xCD, 0xF2, 0x90, 0x90, 0x90, 0x90]))
            m.int_handlers[0xF2] = self._rows_trap
        self.log(f"[native] floor/ceiling row loop: {mode}")

    RREGS = ("EAX", "EBX", "ECX", "EDX", "ESI", "EDI", "EBP")

    def _read_regs(self, uc):
        for i, r in enumerate(self.RREGS):
            self.r_regs[i] = uc.reg_read(getattr(X, "UC_X86_REG_" + r))

    def _rows_trap(self, m):
        """INT F2h at the row-loop head: run polygon rows natively until an edge ends."""
        nf, mu = self.nf, m.mu
        self._read_regs(mu)
        vs = m.mem[nf.VBASE:nf.VBASE + nf.VSIZE].copy()
        nf.floor_rows(m.mem, vs, self.r_scratch, self.r_regs, 1 << 30, self.r_addr.shape[0],
                      self.r_addr, self.r_val, self.r_res)
        res = self.r_res
        rows = int(res[nf.Q_ROWS])
        self.r_calls += 1
        if rows:
            m.mem[nf.VBASE:nf.VBASE + nf.VSIZE] = vs
            nf.commit_pixels(m.mem, self.r_addr, self.r_val, int(res[nf.Q_NPIX]))
            for i, r in enumerate(self.RREGS):
                mu.reg_write(getattr(X, "UC_X86_REG_" + r), int(res[nf.Q_EAX + i]))
            self.r_rows += rows
            self.f_pixels += int(res[nf.Q_NPIX])
        st = int(res[nf.Q_STATUS])
        if st == nf.ST_LIMIT:
            mu.reg_write(X.UC_X86_REG_EIP, self.r_head)          # more rows: trap again
            return
        if st == nf.ST_EDGE:
            self.r_edge += 1
        else:
            self.r_fault += 1
        # the emulator does this row: perform the patched instruction, continue after it
        m.w32(0x2D67DC, m.r32(0x2D67DC) + 1)
        mu.reg_write(X.UC_X86_REG_EIP, self.r_head + 6)

    def _rows_shadow(self, uc, addr, size, _ud):
        nf, m = self.nf, self.m
        p = self.r_pending
        self.r_pending = None
        if p is not None:
            regs, vs_pred, addrs, vals = p
            bad = []
            for i, r in enumerate(self.RREGS):
                got = uc.reg_read(getattr(X, "UC_X86_REG_" + r))
                if got != int(regs[i]):
                    bad.append(f"{r} emu={got:08X} nat={int(regs[i]):08X}")
            cur = m.mem[nf.VBASE:nf.VBASE + nf.VSIZE]
            diff = np.nonzero(cur != vs_pred)[0]
            if len(diff):
                bad.append("vars differ at " + ",".join(f"{nf.VBASE + int(o):X}" for o in diff[:6]))
            if len(vals) and not np.array_equal(m.mem[addrs], vals):
                bad.append(f"pixels differ ({int((m.mem[addrs] != vals).sum())}/{len(vals)})")
            self.r_checked += 1
            if bad:
                self.r_mism += 1
                if self.r_mism <= 8:
                    self.log("[native] floor row MISMATCH: " + "; ".join(bad))
        # predict exactly one row from here
        self._read_regs(uc)
        vs = m.mem[nf.VBASE:nf.VBASE + nf.VSIZE].copy()
        nf.floor_rows(m.mem, vs, self.r_scratch, self.r_regs, 1, self.r_addr.shape[0],
                      self.r_addr, self.r_val, self.r_res)
        res = self.r_res
        if int(res[nf.Q_ROWS]) == 1:
            n = int(res[nf.Q_NPIX])
            self.r_pending = (res[nf.Q_EAX:nf.Q_EAX + 7].copy(), vs.copy(), self.r_addr[:n].copy(),
                              self.r_val[:n].copy())
            self.r_rows += 1

    def _floor_compute(self, edi):
        nf = self.nf
        nf.floor_span(self.m.mem, edi, self.f_addr, self.f_val, self.f_res)
        return self.f_res

    def _floor_commit_vars(self, res):
        nf, m = self.nf, self.m
        for v, slot in ((nf.V_S, nf.R_S), (nf.V_T, nf.R_T), (nf.V_S0, nf.R_S0), (nf.V_T0, nf.R_T0),
                        (nf.V_FRAC, nf.R_FRAC), (nf.V_A, nf.R_A), (nf.V_B, nf.R_B), (nf.V_STEP, nf.R_STEP)):
            m.w32(v, int(res[slot]))
        m.w32(nf.V_N, 0)
        m.w32(nf.V_R, 0)

    REGS = (("eax", 1), ("ebx", 2), ("ecx", 3), ("edx", 4), ("esi", 5), ("edi", 6), ("ebp", 7))

    def _floor_trap(self, m):
        """INT F2h at the row entry: render the whole floor/ceiling row natively."""
        nf = self.nf
        mu = m.mu
        edi = mu.reg_read(X.UC_X86_REG_EDI)
        res = self._floor_compute(edi)
        if not res[nf.R_OK]:
            # rare: let the emulator do this row (redo the patched instruction, continue)
            self.f_bail += 1
            mu.reg_write(X.UC_X86_REG_EDI, (edi + m.r32(nf.V_DEST)) & 0xFFFFFFFF)
            mu.reg_write(X.UC_X86_REG_EIP, self.f_entry + 6)
            return
        npix = int(res[nf.R_NPIX])
        nf.commit_pixels(m.mem, self.f_addr, self.f_val, npix)
        self._floor_commit_vars(res)
        for name, slot in self.REGS:
            mu.reg_write(getattr(X, "UC_X86_REG_" + name.upper()), int(res[slot]))
        mu.reg_write(X.UC_X86_REG_EIP, self.f_exit)
        self.f_calls += 1
        self.f_pixels += npix

    def _floor_shadow_entry(self, uc, addr, size, _ud):
        res = self._floor_compute(uc.reg_read(X.UC_X86_REG_EDI)).copy()
        if res[self.nf.R_OK]:
            n = int(res[self.nf.R_NPIX])
            self.f_pending = (res, self.f_addr[:n].copy(), self.f_val[:n].copy())
        else:
            self.f_bail += 1
            self.f_pending = None

    def _floor_shadow_exit(self, uc, addr, size, _ud):
        p = self.f_pending
        if p is None:
            return
        self.f_pending = None
        res, addrs, vals = p
        nf, m = self.nf, self.m
        bad = []
        for name, slot in self.REGS:
            got = uc.reg_read(getattr(X, "UC_X86_REG_" + name.upper()))
            if got != int(res[slot]):
                bad.append(f"{name} emu={got:08X} nat={int(res[slot]):08X}")
        for v, slot, lab in ((nf.V_S, nf.R_S, "S"), (nf.V_T, nf.R_T, "T"), (nf.V_S0, nf.R_S0, "S0"),
                             (nf.V_T0, nf.R_T0, "T0"), (nf.V_FRAC, nf.R_FRAC, "frac"), (nf.V_A, nf.R_A, "A"),
                             (nf.V_B, nf.R_B, "B"), (nf.V_STEP, nf.R_STEP, "step")):
            if m.r32(v) != int(res[slot]):
                bad.append(f"{lab} emu={m.r32(v):08X} nat={int(res[slot]):08X}")
        if not np.array_equal(m.mem[addrs], vals):
            bad.append(f"pixels differ ({int((m.mem[addrs] != vals).sum())}/{len(vals)})")
        self.f_checked += 1
        self.f_calls += 1
        self.f_pixels += len(vals)
        if bad:
            self.f_mism += 1
            if self.f_mism <= 8:
                self.log("[native] floor MISMATCH: " + "; ".join(bad))

    trap_time = 0.0

    def _on_trap(self, m):
        """INT F1h at the loop entry: render the column natively, continue at the exit."""
        import time as _tm
        _t0 = _tm.perf_counter()
        mu = m.mu
        rd = mu.reg_read
        ebx, ecx, edx, edi, ebp = (rd(X.UC_X86_REG_EBX), rd(X.UC_X86_REG_ECX), rd(X.UC_X86_REG_EDX),
                                   rd(X.UC_X86_REG_EDI), rd(X.UC_X86_REG_EBP))
        mem = m.mem
        n = int(mem[WALL_COUNT:WALL_COUNT + 4].view(np.uint32)[0])
        step = (ebp + 1) & 0xFFFFFFFF
        self.calls += 1
        self.pixels += n
        edi_out, ebx_out = wall_column(mem, ebx, ecx, edx, edi, step, n, True, self.buf_addr, self.buf_val)
        sb = ebx_out - 0x100000000 if ebx_out & 0x80000000 else ebx_out
        wr = mu.reg_write
        wr(X.UC_X86_REG_EDI, edi_out)
        wr(X.UC_X86_REG_EBX, ebx_out)
        wr(X.UC_X86_REG_ESI, (ecx + (sb >> 12)) & 0xFFFFFFFF)
        wr(X.UC_X86_REG_EAX, n & 0x1F)
        mem[WALL_COUNT:WALL_COUNT + 4] = 0
        wr(X.UC_X86_REG_EIP, self.exit)
        self.trap_time += _tm.perf_counter() - _t0

    def _on_entry(self, uc, addr, size, _ud):
        rd = uc.reg_read
        ebx, ecx, edx, edi, ebp = (rd(X.UC_X86_REG_EBX), rd(X.UC_X86_REG_ECX), rd(X.UC_X86_REG_EDX),
                                   rd(X.UC_X86_REG_EDI), rd(X.UC_X86_REG_EBP))
        mem = self.m.mem
        n = int(mem[WALL_COUNT]) | int(mem[WALL_COUNT + 1]) << 8 | int(mem[WALL_COUNT + 2]) << 16 | int(mem[WALL_COUNT + 3]) << 24
        if n <= 0 or n > 4096:
            return                                   # unexpected: leave it to the emulator
        step = (ebp + 1) & 0xFFFFFFFF
        self.calls += 1
        self.pixels += n
        if self.mode == "shadow":
            edi_out, ebx_out = wall_column(mem, ebx, ecx, edx, edi, step, n, False, self.buf_addr, self.buf_val)
            self.pending = (n, edi_out, ebx_out, ecx, self.buf_addr[:n].copy(), self.buf_val[:n].copy())
            return
        edi_out, ebx_out = wall_column(mem, ebx, ecx, edx, edi, step, n, True, self.buf_addr, self.buf_val)
        sb = ebx_out - 0x100000000 if ebx_out & 0x80000000 else ebx_out
        wr = uc.reg_write
        wr(X.UC_X86_REG_EDI, edi_out)
        wr(X.UC_X86_REG_EBX, ebx_out)
        wr(X.UC_X86_REG_ESI, (ecx + (sb >> 12)) & 0xFFFFFFFF)
        wr(X.UC_X86_REG_EAX, n & 0x1F)
        mem[WALL_COUNT:WALL_COUNT + 4] = 0
        wr(X.UC_X86_REG_EIP, self.exit)

    def _on_exit(self, uc, addr, size, _ud):
        p = self.pending
        if p is None:
            return
        self.pending = None
        n, edi_out, ebx_out, ecx, addrs, vals = p
        rd = uc.reg_read
        sb = ebx_out - 0x100000000 if ebx_out & 0x80000000 else ebx_out
        ok = (rd(X.UC_X86_REG_EDI) == edi_out and rd(X.UC_X86_REG_EBX) == ebx_out
              and rd(X.UC_X86_REG_ESI) == (ecx + (sb >> 12)) & 0xFFFFFFFF)
        if ok:
            ok = bool(np.array_equal(self.m.mem[addrs], vals))
        self.checked += 1
        if not ok:
            self.mismatches += 1
            if self.mismatches <= 5:
                self.log(f"[native] wall column MISMATCH n={n}: emu edi={rd(X.UC_X86_REG_EDI):08X} "
                         f"ebx={rd(X.UC_X86_REG_EBX):08X} esi={rd(X.UC_X86_REG_ESI):08X}; "
                         f"native edi={edi_out:08X} ebx={ebx_out:08X}")

    # ------------------------------------------------------------------ textured polygons
    def _init_poly(self, mode):
        """Two polygon row loops (native_poly.py): 1 = textured polygons/objects (affine,
        transparent or opaque), 2 = perspective polygons. Trapped at the loop head and at
        the row body (a polygon's first row starts there)."""
        import native_poly as npl
        self.npl = npl
        m = self.m
        obj1 = m.obj_load[1]
        self.p_addr = np.zeros(1 << 21, dtype=np.int64)
        self.p_val = np.zeros(1 << 21, dtype=np.uint8)
        self.p_res = np.zeros(4, dtype=np.int64)
        self.polys = []
        specs = (
            dict(name="textured polygons", fn=npl.poly_rows, vb=npl.VB, vsize=npl.VSIZE,
                 head=obj1 + npl.HEAD, body=obj1 + npl.BODY, body_next=obj1 + npl.BODY_NEXT,
                 head_bytes=bytes([0xFF, 0x0D]) + (0x2D6100).to_bytes(4, "little"),
                 body_bytes=bytes([0xA1]) + (0x2D617C).to_bytes(4, "little"), body_var=0x2D617C,
                 head_kind="dec", head_var=0x2D6100, vecs=(0xF7, 0xF8)),
            dict(name="perspective polygons", fn=npl.poly2_rows, vb=npl.VB2, vsize=npl.VSIZE2,
                 head=obj1 + npl.HEAD2, body=obj1 + npl.BODY2, body_next=obj1 + npl.BODY2_NEXT,
                 head_bytes=bytes([0xFF, 0x05]) + (0x2D654C).to_bytes(4, "little"),
                 body_bytes=bytes([0xA1]) + (0x2D64AC).to_bytes(4, "little"), body_var=0x2D64AC,
                 head_kind="inc", head_var=0x2D654C, vecs=(0xFA, 0xFB)),
            dict(name="perspective-correct polygons", fn=npl.poly3_rows, vb=npl.VB3, vsize=npl.VSIZE3,
                 head=obj1 + npl.HEAD3, body=obj1 + npl.BODY3, body_next=obj1 + npl.BODY3_NEXT,
                 head_bytes=bytes([0xFF, 0x05]) + (0x2D5EF0).to_bytes(4, "little"),
                 body_bytes=bytes([0xA1]) + (0x2D5D7C).to_bytes(4, "little"), body_var=0x2D5D7C,
                 head_kind="inc", head_var=0x2D5EF0, vecs=(0xFC, 0xFD)),
            dict(name="transparent perspective-correct polygons", fn=npl.poly3t_rows, vb=npl.VB3,
                 vsize=npl.VSIZE3, head=obj1 + npl.HEAD3T, body=obj1 + npl.BODY3T,
                 body_next=obj1 + npl.BODY3T_NEXT,
                 head_bytes=bytes([0xFF, 0x05]) + (0x2D5EF0).to_bytes(4, "little"),
                 body_bytes=bytes([0xA1]) + (0x2D5D7C).to_bytes(4, "little"), body_var=0x2D5D7C,
                 head_kind="inc", head_var=0x2D5EF0, vecs=(0xFE, 0xEF)),
        )
        for sp in specs:
            sp.update(calls=0, rows=0, pix=0, edge=0, fault=0, checked=0, mism=0, pending=None)
            vs = m.mem[sp["vb"]:sp["vb"] + sp["vsize"]].copy()
            sp["fn"](m.mem, vs, False, 0, self.p_addr.shape[0], self.p_addr, self.p_val, self.p_res)
            if mode == "shadow":
                m.mu.hook_add(UC_HOOK_CODE, self._poly_shadow, (sp, "head"), sp["head"], sp["head"])
                m.mu.hook_add(UC_HOOK_CODE, self._poly_shadow, (sp, "body"), sp["body"], sp["body"])
            else:
                if m.read(sp["head"], 6) != sp["head_bytes"] or m.read(sp["body"], 5) != sp["body_bytes"]:
                    raise RuntimeError(f"unexpected bytes in the {sp['name']} row loop")
                m.write_code_safe(sp["head"], bytes([0xCD, sp["vecs"][0], 0x90, 0x90, 0x90, 0x90]))
                m.write_code_safe(sp["body"], bytes([0xCD, sp["vecs"][1], 0x90, 0x90, 0x90]))
                m.int_handlers[sp["vecs"][0]] = lambda mm, sp=sp: self._poly_trap(mm, sp, False)
                m.int_handlers[sp["vecs"][1]] = lambda mm, sp=sp: self._poly_trap(mm, sp, True)
            self.polys.append(sp)
            self.log(f"[native] {sp['name']} row loop: {mode}")
        npl.commit_pixels(m.mem, self.p_addr, self.p_val, 0)

    def _poly_run(self, sp, first_body, max_rows):
        m = self.m
        vs = m.mem[sp["vb"]:sp["vb"] + sp["vsize"]].copy()
        sp["fn"](m.mem, vs, first_body, max_rows, self.p_addr.shape[0], self.p_addr, self.p_val, self.p_res)
        return vs

    def _poly_head_insn(self, sp, mu):
        """The patched head instruction (dec / inc dword [var]); continue after it."""
        m = self.m
        d = -1 if sp["head_kind"] == "dec" else 1
        v = (m.r32(sp["head_var"]) + d) & 0xFFFFFFFF
        m.w32(sp["head_var"], v)
        fl = mu.reg_read(X.UC_X86_REG_EFLAGS) & ~0xC0
        fl |= (0x40 if v == 0 else 0) | (0x80 if v & 0x80000000 else 0)
        mu.reg_write(X.UC_X86_REG_EFLAGS, fl)
        mu.reg_write(X.UC_X86_REG_EIP, sp["head"] + 6)

    def _poly_trap(self, m, sp, first_body):
        npl, mu = self.npl, m.mu
        vs = self._poly_run(sp, first_body, 1 << 30)
        res = self.p_res
        rows, npix, st = int(res[npl.Q_ROWS]), int(res[npl.Q_NPIX]), int(res[npl.Q_STATUS])
        sp["calls"] += 1
        if rows:
            m.mem[sp["vb"]:sp["vb"] + sp["vsize"]] = vs
            npl.commit_pixels(m.mem, self.p_addr, self.p_val, npix)
            sp["rows"] += rows
            sp["pix"] += npix
        if st == npl.ST_LIMIT:
            mu.reg_write(X.UC_X86_REG_EIP, sp["head"])            # more rows: trap again
            return
        sp["edge" if st == npl.ST_EDGE else "fault"] += 1
        if first_body and rows == 0:
            # the polygon's first row is the emulator's: do the patched mov, continue
            mu.reg_write(X.UC_X86_REG_EAX, m.r32(sp["body_var"]))
            mu.reg_write(X.UC_X86_REG_EIP, sp["body_next"])
            return
        self._poly_head_insn(sp, mu)

    def _poly_shadow(self, uc, addr, size, ud):
        sp, where = ud
        npl, m = self.npl, self.m
        p = sp["pending"]
        if p is not None:
            src, vs_pred, addrs, vals = p
            if src == "head" and where == "body":
                return                               # the same row, half way
            sp["pending"] = None
            bad = []
            cur = m.mem[sp["vb"]:sp["vb"] + sp["vsize"]]
            diff = np.nonzero(cur != vs_pred)[0]
            if len(diff):
                bad.append("vars differ at " + ",".join(f"{sp['vb'] + int(o):X}" for o in diff[:6]))
            if len(vals) and not np.array_equal(m.mem[addrs], vals):
                bad.append(f"pixels differ ({int((m.mem[addrs] != vals).sum())}/{len(vals)})")
            sp["checked"] += 1
            if bad:
                sp["mism"] += 1
                if sp["mism"] <= 8:
                    self.log(f"[native] {sp['name']} row MISMATCH: " + "; ".join(bad))
        vs = self._poly_run(sp, where == "body", 1)
        res = self.p_res
        if int(res[npl.Q_ROWS]) == 1:
            n = int(res[npl.Q_NPIX])
            sp["pending"] = (where, vs, self.p_addr[:n].copy(), self.p_val[:n].copy())
            sp["rows"] += 1
            sp["pix"] += n

    # ------------------------------------------------------------------ frame clear
    CLEARS = (0x65295, 0x652B0, 0x652CD)      # rep stosd of the 3D buffer (3 view modes)

    def _init_clear(self, mode):
        """The 3D buffer is cleared with rep stosd for [row table][view h] bytes. Done here
        with numpy, and for a scaled render (widescreen render scale S) all S*h rows: the
        game's count covers only h rows of the taller buffer."""
        m = self.m
        self.c_calls = 0
        if mode == "shadow":
            return
        obj1 = m.obj_load[1]
        for off in self.CLEARS:
            if m.read(obj1 + off, 2) != bytes([0xF3, 0xAB]):
                raise RuntimeError(f"unexpected bytes at buffer clear obj1+0x{off:X}")
            m.write_code_safe(obj1 + off, bytes([0xCD, 0xF9]))
        m.int_handlers[0xF9] = self._clear_trap
        self.log("[native] 3D buffer clear: on")

    def _clear_trap(self, m):
        mu = m.mu
        edi = mu.reg_read(X.UC_X86_REG_EDI)
        n = mu.reg_read(X.UC_X86_REG_ECX) * 4
        ws = getattr(m, "widescreen", None)
        if ws is not None and ws.active and ws.S > 1 and edi == ws.buf:
            n *= ws.S
        end = min(edi + n, m.mem.shape[0])
        if edi < end:
            eax = mu.reg_read(X.UC_X86_REG_EAX)
            if eax == 0:
                m.mem[edi:end] = 0
            else:
                pat = np.frombuffer(eax.to_bytes(4, "little") * ((end - edi + 3) // 4), dtype=np.uint8)
                m.mem[edi:end] = pat[:end - edi]
        mu.reg_write(X.UC_X86_REG_EDI, (edi + n) & 0xFFFFFFFF)
        mu.reg_write(X.UC_X86_REG_ECX, 0)
        self.c_calls += 1

    def summary(self):
        s = f"native wall columns: {self.calls} calls, {self.pixels} pixels, handler time {self.trap_time:.2f}s ({1e6 * self.trap_time / max(self.calls, 1):.1f} us/call)"
        if self.mode == "shadow":
            s += f"; shadow-checked {self.checked}, mismatches {self.mismatches}"
        s += (f"\nnative floor/ceiling: {self.r_rows} rows in {self.r_calls} calls, {self.f_pixels} pixels; "
              f"edge setups left to emulator {self.r_edge}, faults avoided {self.r_fault}")
        if self.mode == "shadow":
            s += f"; shadow-checked {self.r_checked} rows, mismatches {self.r_mism}"
        s += f"\nnative wall segments: {self.w_cols} columns in {self.w_calls} calls, faults left to emulator {self.w_fault}"
        if self.mode == "shadow":
            s += f"; shadow-checked {self.w_checked} columns, mismatches {self.w_mism}"
        for sp in self.polys:
            s += (f"\nnative {sp['name']}: {sp['rows']} rows in {sp['calls']} calls, {sp['pix']} pixels; "
                  f"edge setups left to emulator {sp['edge']}, faults {sp['fault']}")
            if self.mode == "shadow":
                s += f"; shadow-checked {sp['checked']} rows, mismatches {sp['mism']}"
        return s
