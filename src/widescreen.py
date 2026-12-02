"""Widescreen mod: a wider 3D pane with the original UI arranged around it.

The game keeps its normal 428x324 view rectangle (size 4) for its UI logic, hit-testing
and screen copy. Only the renderer is widened: pitch, horizontal centre, right edge, the
y*pitch row table and a bigger frame buffer, while the projection scale constants stay
at their 4:3 values, so the field of view grows (Hor+). The game's screen copy is
replaced by a native one that copies the game's own 428 columns at the new pitch into
video memory (so its cursor and overlays work as usual) and keeps a snapshot of the
whole wide frame for the window's compositor.
"""
import numpy as np

import os as _os
EXTRA = int(_os.environ.get("WS_EXTRA", "214"))   # 640 -> 854 (16:9 at 480 lines)
V_W, V_H, V_Y, V_X = 0x2D3A78, 0x2D3A7C, 0x2D3A80, 0x2D3A84
V_PITCH, V_CENTRE, V_RIGHT, V_BUF = 0x2D3A74, 0x2D3A54, 0x2D3A68, 0x2D17C4
V_ROWTAB = 0x2D3A8C                # the game's row table (room for 480 rows)
V_CY, V_SX, V_SY = 0x2D3A58, 0x2D3A5C, 0x2D3A60   # centre y, projection scale x / y (20.12)
V_LEFT, V_BOTTOM, V_TOP = 0x2D3A64, 0x2D3A6C, 0x2D3A70
V_BANKTAB = 0x2E9DBC               # per screen row: bank << 16 | offset
BLIT_TRAP = 0x6535D                # mov ebx,[0x2D3A80] (6 bytes), after the cursor hide
BLIT_NEXT = 0x65363
BLIT_DONE = 0x65401                # call 0x243154 (cursor redraw); ret

CUR_TRAP = 0x40079                 # mouse poll: mov ax,[0x2C0167] after adding the motion
PICK_TRAP = 0x5A45D                # hotspot test: sub eax,[0x2D3A84] (point -> view coords)
CUR_X, CUR_Y = 0x2C0167, 0x2C0169  # the game's cursor (screen pixels)
# layout A gaps (non-interactive, the cursor skips them): rows -> canvas x range
# message box (rows 365..480): its interior, game columns MSG_L..MSG_R, is shown centred in
# the widened box (shifted right by EXTRA // 2); plain box background on both sides
MSG_L, MSG_R = 4, 360
GAPS = (((338, 365), (440, 440 + EXTRA)), ((365, 480), (MSG_L, MSG_L + EXTRA // 2)),
        ((365, 480), (MSG_R + EXTRA // 2, MSG_R + EXTRA)))
SPRITE = (-20, 28)                 # box around the cursor position holding its sprite

REDRAW = 0x2B218B                  # bit 3: the game re-renders its view (set after its debug screen)

PANEL = (428, 324, 12, 12)          # size 4 with the inventory panel: layout A
# every other SVGA view (sizes 1-7 without the panel) is widened in place, pillarboxed


CANVAS_W, CANVAS_H = 640 + EXTRA, 480


def _fill_cols(dst, src_col):
    """Fill dst (rows x n) by repeating one source column (rows,)."""
    dst[:, :] = src_col[:, None]


class Widescreen:
    def __init__(self, m, dpmi, log, enabled=True, scale=1):
        self.m, self.log = m, log
        self.S = max(1, int(scale))    # render scale of the 3D view (1 = the game's own)
        self.gpu = None                # gpu_live.GpuView: renders the pane at its own scale
        self.rowtab = V_ROWTAB
        self.enabled = enabled
        self.active = False            # renderer currently widened
        self.wide = 0
        self.geom = None
        self.frame = None              # last complete wide frame (h x wide uint8)
        self.frame_time = -1.0
        self.copies = 0
        from machine import HOST_BASE
        self.buf = HOST_BASE               # outside the guest heap: allocation order unchanged
        self.orig_buf = None               # the game's own 3D buffer (shared with other code)
        self.seen = None                   # view geometry of the last 3D frame the game blitted
        obj1 = m.obj_load[1]
        self.trap_at = obj1 + BLIT_TRAP
        self.next_at = obj1 + BLIT_NEXT
        self.done_at = obj1 + BLIT_DONE
        self.cur_at = obj1 + CUR_TRAP
        self.pick_at = obj1 + PICK_TRAP
        self.cursor_target = None          # (x, y) the next mouse poll puts the cursor at
        self.pick_x = None                 # hotspot x in wide view coords for the cursor
        self.cursor_canvas = None          # where the window shows the cursor (canvas px)
        self.trapped = False
        self.saved = None                  # the game's view values while we change them
        if self.S > 1 or _os.environ.get("WS_MOVE_ROWS"):
            self._move_rowtable()
        if enabled:
            self._install()
        log(f"[widescreen] {'on' if enabled else 'off'}, render scale {self.S} (buffer at 0x{self.buf:08X})")

    @property
    def OS(self):
        """Scale of the full-resolution pane the window shows (GPU scale or render scale)."""
        return self.gpu.S if self.gpu is not None else self.S

    # The game sets its view up (centre, edges, pitch, row table) through a per-mode driver
    # table (0x2D1757 / 0x2D175B / 0x2D175F, copied into the active slot 0x2D1753 when the
    # mode changes). Widening only at the next loop pass left a window in which the game
    # projected objects with its own 4:3 centre and walls with the wide one: objects stood
    # ~107 px off and stayed there while the camera did not move (interactive mode).
    # Each entry now points at a stub: call the routine, INT E5 (widen at once), ret.
    SETUP_SLOTS = (0x2D1757, 0x2D175B, 0x2D175F)
    SETUP_ACTIVE = 0x2D1753

    def install_sync(self):
        import struct
        from machine import STUB_BASE
        m = self.m
        stub_area = STUB_BASE + 0x400
        for i, slot in enumerate(self.SETUP_SLOTS):
            orig = m.r32(slot)
            if not orig:
                continue
            stub = stub_area + 16 * i
            code = bytes([0xE8]) + struct.pack("<i", orig - (stub + 5)) + bytes([0xCD, 0xE5, 0xC3])
            m.write_code_safe(stub, code)
            m.w32(slot, stub)
            if m.r32(self.SETUP_ACTIVE) == orig:
                m.w32(self.SETUP_ACTIVE, stub)
        m.int_handlers[0xE5] = lambda mm: self.update()
        self.log("[widescreen] view setup widened synchronously (driver table stubs)")

    def _move_rowtable(self):
        """The y*pitch row table has room for 480 rows; a scaled view needs more. Point the
        17 code references (and the native wall loop) at a table in the host region."""
        import struct
        from machine import HOST_BASE, HOST_SIZE
        m = self.m
        new = HOST_BASE + HOST_SIZE - 0x10000
        obj1 = m.obj_load[1]
        code = m.read(obj1, 0x80000)
        pat = struct.pack("<I", V_ROWTAB)
        i, n = code.find(pat), 0
        while i != -1:
            m.write_code_safe(obj1 + i, struct.pack("<I", new))
            n += 1
            i = code.find(pat, i + 1)
        if n != 17:
            raise RuntimeError(f"row table: expected 17 references, found {n}")
        pat1 = struct.pack("<I", V_ROWTAB + 4)      # mov eax,[table+4] (= the pitch): 8 places
        i, n1 = code.find(pat1), 0
        while i != -1:
            m.write_code_safe(obj1 + i, struct.pack("<I", new + 4))
            n1 += 1
            i = code.find(pat1, i + 1)
        if n1 != 8:
            raise RuntimeError(f"row table +4: expected 8 references, found {n1}")
        m.mem[new:new + 1920] = m.mem[V_ROWTAB:V_ROWTAB + 1920]
        self.rowtab = new


    def _install(self):
        # patched only when used: the trap changes instruction counts (replay determinism)
        m = self.m
        orig = m.read(self.trap_at, 6)
        if orig != bytes([0x8B, 0x1D]) + V_Y.to_bytes(4, "little"):
            raise RuntimeError(f"unexpected bytes at the SVGA blit: {orig.hex()}")
        m.write_code_safe(self.trap_at, bytes([0xCD, 0xF4, 0x90, 0x90, 0x90, 0x90]))
        m.int_handlers[0xF4] = self._blit
        for at, want, vec, fn in ((self.cur_at, "66a167012c00", 0xF6, self._cursor),
                                  (self.pick_at, "2b05843a2d00", 0xF5, self._pick)):
            if m.read(at, 6).hex() != want:
                raise RuntimeError(f"unexpected bytes at 0x{at:X}: {m.read(at, 6).hex()}")
            m.write_code_safe(at, bytes([0xCD, vec, 0x90, 0x90, 0x90, 0x90]))
            m.int_handlers[vec] = fn
        # with a tilted view the game culls objects outside a hard-coded 4:3 cone: objects
        # (doors, furniture) in the side strips vanished. Widen it (see patches.py).
        import patches
        patches.apply(m, ["widecull"], self.log)
        self.trapped = True

    # ------------------------------------------------------------ cursor
    def _cursor(self, m):
        """Mouse poll, after the motion was added: put the cursor where the window wants it
        (the game then sees a move as usual: hover highlights, cursor redraw)."""
        from unicorn import x86_const as X
        t = self.cursor_target
        if t is not None:
            m.w16(CUR_X, t[0]); m.w16(CUR_Y, t[1])
        eax = m.reg("eax")
        m.mu.reg_write(X.UC_X86_REG_EAX, (eax & 0xFFFF0000) | m.r16(CUR_X))

    def _pick(self, m):
        """Hotspot test of a screen point: give it wide-view coordinates (the objects were
        projected with the wide centre), from the window's cursor when it is the cursor."""
        from unicorn import x86_const as X
        eax = m.reg("eax")
        vx = eax - m.r32(V_X)
        if self.active:
            S = self.S
            if self.pick_x is not None and eax == m.r16(CUR_X):
                vx = self.pick_x
            else:
                vx += EXTRA // 2
            vx = vx * S + S // 2
            if S > 1:                      # y: the next instruction subtracts the view y
                vy0 = m.r32(V_Y)
                ebx = m.reg("ebx")
                m.mu.reg_write(X.UC_X86_REG_EBX, ((ebx - vy0) * S + S // 2 + vy0) & 0xFFFFFFFF)
        m.mu.reg_write(X.UC_X86_REG_EAX, vx & 0xFFFFFFFF)

    def cursor_mode(self):
        """True when the window should own the cursor (SVGA 640x480 screens)."""
        v = self.m.video
        return self.enabled and self.trapped and v.vesa_mode is not None and v.width == 640

    def game_to_canvas(self, gx, gy):
        geom = self.layout()
        if geom != PANEL:
            return gx + EXTRA // 2, gy
        if gy < 338:
            return (gx if gx < 12 else gx + EXTRA // 2 if gx < 440 else gx + EXTRA), gy
        if gy < 365:
            return (gx if gx < 440 else gx + EXTRA), gy
        return (gx if gx < MSG_L else gx + EXTRA // 2 if gx < MSG_R else gx + EXTRA), gy

    def canvas_to_game(self, cx, cy):
        """-> (game x, game y, hotspot x in wide view coords or None)."""
        cx, cy = int(cx), int(cy)
        geom = self.layout()
        lo, hi = SPRITE
        if geom is None:
            return max(0, min(639, cx - EXTRA // 2)), cy, None
        w, h, x, y = geom
        pane_x = 12 if geom == PANEL else x      # canvas column of the wide view's left edge
        if pane_x <= cx < pane_x + w + EXTRA and y <= cy < y + h:
            gx = cx - EXTRA // 2 if geom == PANEL else cx - EXTRA // 2
            if not (x <= gx < x + w):            # a side strip: park the game's cursor inside
                gx = max(x - lo, min(x + w - 1 - hi, gx))
            return gx, cy, cx - pane_x
        if geom != PANEL:
            return max(0, min(639, cx - EXTRA // 2)), cy, None
        if cy < 338:
            gx = cx if cx < 12 else (cx - EXTRA // 2 if cx < 654 else cx - EXTRA)
        elif cy < 365:
            gx = cx if cx < 440 else (439 if cx < 654 else cx - EXTRA)
        else:
            h = EXTRA // 2
            gx = (cx if cx < MSG_L else MSG_L if cx < MSG_L + h else cx - h if cx < MSG_R + h
                  else MSG_R - 1 if cx < MSG_R + EXTRA else cx - EXTRA)
        return max(0, min(639, gx)), cy, None

    def skip_gaps(self, cx, cy, dx):
        if self.layout() != PANEL:
            return cx
        for (r0, r1), (g0, g1) in GAPS:
            if r0 <= cy < r1 and g0 <= cx < g1:
                return g1 if dx > 0 or (dx == 0 and cx - g0 > g1 - cx) else g0 - 1
        return cx

    def set_cursor(self, cx, cy):
        gx, gy, pick = self.canvas_to_game(cx, cy)
        self.cursor_target = (gx, gy)
        self.pick_x = pick
        self.cursor_canvas = (int(cx), int(cy))

    def release_cursor(self):
        self.cursor_target = self.pick_x = self.cursor_canvas = None

    # ------------------------------------------------------------ renderer setup
    # ------------------------------------------------------------ forced view settings
    # The game's settings block (CONFIG.INI [PREF], found by diffing memory between configs):
    # 0x2B9F01 movement-mode window size (0..9 = sizes 1..0), 0x2B9F05 mouse speed,
    # 0x2B9F06 rendering quality (0 low, 1 med, 2 high). Low quality runs movement mode in
    # 320x200 VGA (no GPU frame there: black with the game's fillers off); sizes other
    # than 4 leave the panel layout. With force_view they stay at 428x324 / high.
    WINDOW_SIZE, RENDERING = 0x2B9F01, 0x2B9F06
    force_view = False
    prefs_shown = False
    PREFS_CRC = 0x22DEC394             # "MOVEMENT MODE / Window Size" title rows (indices)
    PREFS_BLANK = (302, 170, 566, 355)  # x0, y0, x1, y1: window size + rendering quality

    def _enforce_view(self):
        m = self.m
        if m.r8(self.WINDOW_SIZE) != 3:
            m.w8(self.WINDOW_SIZE, 3)
        if m.r8(self.RENDERING) != 2:
            m.w8(self.RENDERING, 2)

    VIDEO_CRC = 0xBBBE9556             # the VIDEO tab's "VIDEO SPEED" title rows (indices)
    VIDEO_BLANK = (40, 143, 202, 407)  # its video card speed test (meaningless here)
    video_tab_shown = False

    def _hide_prefs(self, screen):
        """The configuration screen: on the Preferences tab blank the window size and
        rendering quality options (they are forced; the window draws our own options there),
        on the VIDEO tab the video card speed test. Returns the screen to compose."""
        import zlib
        self.prefs_shown = zlib.crc32(np.ascontiguousarray(screen[172:196, 340:590]).tobytes()) == self.PREFS_CRC
        self.video_tab_shown = (not self.prefs_shown and
                                zlib.crc32(np.ascontiguousarray(screen[145:160, 75:165]).tobytes()) == self.VIDEO_CRC)
        if not (self.prefs_shown or self.video_tab_shown):
            return screen
        x0, y0, x1, y1 = self.PREFS_BLANK if self.prefs_shown else self.VIDEO_BLANK
        screen = screen.copy()
        screen[y0:y1, x0:x1] = np.bincount(screen[y0:y1, x0:x1].ravel()).argmax()
        return screen

    def in_prefs_blank(self, gx, gy):
        x0, y0, x1, y1 = self.PREFS_BLANK
        return self.prefs_shown and x0 <= gx < x1 and y0 <= gy < y1

    def update(self):
        """Called every loop pass: (re)widen the renderer when the game sets up a view."""
        m = self.m
        if self.force_view:
            self._enforce_view()
        cur_buf = m.r32(V_BUF)
        if cur_buf != self.buf:
            self.orig_buf = cur_buf
        w, h, x, y = m.r32(V_W), m.r32(V_H), m.r32(V_X), m.r32(V_Y)
        wide = w + EXTRA
        S = self.S
        rw, rh = S * wide, S * h           # the rendered size
        if (w, h, x, y) != self.seen:
            w = 0       # only widen a view the game is actually rendering 3D frames into
        if (not self.enabled or m.video.vesa_mode is None or
                not (16 <= w <= 640 and 16 <= h <= 480 and x + w <= 640 and y + h <= 480 and w % 2 == 0)):
            if self.active:
                self.log(f"[widescreen] inactive: mode={m.video.vesa_mode} view {w}x{h} at {x},{y} "
                         f"pitch={m.r32(V_PITCH)} t={m.clock():.2f}")
            self._deactivate()
            return
        # our own buffer: the game's is shared with other data (a wider frame overruns it)
        target = self.buf
        if m.r32(V_PITCH) == rw and cur_buf == target:
            self.active = True
            self.geom = (w, h, x, y)
            if self.frame is None and m.clock() - getattr(self, "redraw_t", -9) > 1.0:
                self.redraw_t = m.clock()          # still no wide frame: ask again
                m.w8(REDRAW, m.r8(REDRAW) | 8)
            return
        # the game (re)initialised this view: widen (and scale) it
        self.saved = {a: m.r32(a) for a in (V_CY, V_SX, V_SY, V_BOTTOM)}
        m.w32(V_PITCH, rw)
        m.w32(V_CENTRE, (rw // 2) << 12)
        m.w32(V_RIGHT, (rw - 1) << 12)
        if S > 1:
            m.w32(V_CY, (rh // 2) << 12)
            m.w32(V_SX, self.saved[V_SX] * S)
            m.w32(V_SY, self.saved[V_SY] * S)
            m.w32(V_BOTTOM, (rh - 1) << 12)
        rows = np.arange(rh, dtype=np.uint32) * rw
        m.mem[self.rowtab:self.rowtab + 4 * rh] = rows.view(np.uint8)
        m.w32(V_BUF, target)
        same_view = self.wide == rw and self.geom == (w, h, x, y)
        self.wide, self.geom, self.active = rw, (w, h, x, y), True
        if not same_view:
            self.frame = None              # no wide frame of this view yet
            self.big = None
        # else: the game set the same view up again (e.g. switching between interactive and
        # movement mode): keep showing the last frame until the next one, instead of the
        # (blank, with the GPU renderer) 3D view in video memory: no black blink
        m.w8(REDRAW, m.r8(REDRAW) | 8)     # interactive mode only redraws on changes: ask now
        self.log(f"[widescreen] view {w}x{h} at {x},{y} rendered {wide} wide")

    def set_enabled(self, on):
        if on and not self.trapped:
            self._install()
        self.enabled = on
        if not on:
            self._deactivate()

    def _deactivate(self):
        """Leave the renderer as the game set it up: undo our widening if it is still there
        (e.g. the game switched to low-res mode without setting up its view again)."""
        self.active = False
        m = self.m
        if self.geom is not None and self.wide and m.r32(V_PITCH) == self.wide:
            w, h = self.geom[0], self.geom[1]
            m.w32(V_PITCH, w)
            m.w32(V_CENTRE, (w // 2) << 12)
            m.w32(V_RIGHT, (w - 1) << 12)
            for a, val in (self.saved or {}).items():
                m.w32(a, val)
            m.mem[self.rowtab:self.rowtab + 4 * h] = (np.arange(h, dtype=np.uint32) * w).view(np.uint8)
            if m.video.vesa_mode is not None:
                m.w8(REDRAW, m.r8(REDRAW) | 8)
        self.wide = 0
        if self.orig_buf is not None and m.r32(V_BUF) == self.buf:
            m.w32(V_BUF, self.orig_buf)  # hand the game its own buffer back

    # ------------------------------------------------------------ screen copy
    def _blit(self, m):
        self.calls = getattr(self, "calls", 0) + 1
        mu = m.mu
        from unicorn import x86_const as X
        if not self.active or m.r32(V_PITCH) == m.r32(V_W):
            # not widened: note the view (widened from the next frame), run the original
            # instruction and continue normally
            self.seen = (m.r32(V_W), m.r32(V_H), m.r32(V_X), m.r32(V_Y))
            mu.reg_write(X.UC_X86_REG_EBX, m.r32(V_Y))
            mu.reg_write(X.UC_X86_REG_EIP, self.next_at)
            return
        v = m.video
        w, h, x, y = m.r32(V_W), m.r32(V_H), m.r32(V_X), m.r32(V_Y)
        pitch, buf = m.r32(V_PITCH), m.r32(V_BUF)
        vram = np.frombuffer(v.vram, dtype=np.uint8)
        cur = v.bank * 0x10000
        vram[cur:cur + 0x10000] = m.mem[0xA0000:0xB0000]          # flush the live window
        bank = m.mem[V_BANKTAB:V_BANKTAB + 4 * 600].view(np.uint32)
        S = self.S
        big = m.mem[buf:buf + pitch * h * S].reshape(h * S, pitch)
        frame = big[S // 2::S, S // 2::S] if S > 1 else big   # the game's resolution
        off = (frame.shape[1] - w) // 2    # the game's own view is the middle of the wide one
        for r in range(h):
            lin = int(bank[y + r]) + x
            vram[lin:lin + w] = frame[r, off:off + w]
        self.big = big.copy() if S > 1 else None
        g = self.gpu
        if g is not None:
            ok = g.image is not None and g.image_view == (pitch, h)
            self.big = g.image if ok else None
        m.mem[0xA0000:0xB0000] = vram[cur:cur + 0x10000]          # reload the window
        self.frame = np.array(frame)
        self.frame_time = m.clock()
        self.copies += 1
        mu.reg_write(X.UC_X86_REG_EIP, self.done_at)

    # ------------------------------------------------------------ compositor
    def layout(self):
        """The view geometry the canvas is laid out for, or None (the whole screen pillarboxed).
        A full-screen menu (configuration, credits, travel) shown while the 3D view is still
        set up has no panel frame: it is not cut up into the widescreen panel layout."""
        if not self.active:
            return None
        if self.geom == PANEL and not self.panel_ok:
            return None
        return self.geom

    panel_ok = True
    panel_sig = None

    def _panel_signature(self, V):
        """The panel's static metal frame: the left border and the strip between the 3D view
        and the right column (the auxiliary panel and dialogue do not draw there)."""
        return np.concatenate([V[14:334, 0:10].ravel(), V[14:334, 441:451].ravel()])

    def _check_panel(self, V):
        if not self.active or self.geom != PANEL:
            self.panel_ok = True
            return
        sig = self._panel_signature(V)
        f = self.frame
        if self.panel_sig is None:
            # learn it from a screen that shows our 3D frame in the view (so it is the panel)
            w, h, x, y = PANEL
            if f is not None and f.shape == (h, w + EXTRA) and                     (V[y:y + h, x:x + w] != f[:, EXTRA // 2:EXTRA // 2 + w]).mean() < 0.1:
                self.panel_sig = sig.copy()
            self.panel_ok = True
            return
        self.panel_ok = (sig != self.panel_sig).mean() < 0.2

    def compose(self, screen):
        """screen: 480x640 uint8 video memory. Returns the 480x854 canvas (layout A)."""
        c = np.zeros((CANVAS_H, CANVAS_W), dtype=np.uint8)
        if self.force_view:
            screen = self._hide_prefs(screen)
        whole = self.cursor_mode()               # 640x480 screens: the game's cursor buffers
        if whole:
            screen = self._lift_cursor(screen)
        self._check_panel(screen)
        c = self._compose(c, screen)
        if whole:
            self._drop_cursor(c)
        return c

    # The layout moves parts of the screen sideways by different amounts (the verb bar, the
    # message box, the right column): a cursor drawn by the game across one of those edges
    # came out in two pieces. So the cursor is taken off the screen first (the pixels the
    # game saved under it put back) and drawn whole on the canvas afterwards.
    def _lift_cursor(self, screen):
        m = self.m
        w, h = m.r16(self.CSR_W), m.r16(self.CSR_H)
        if not (0 < w <= 64 and 0 < h <= 64 and w * h <= self.CSR_MAX):
            return screen
        x0, y0 = m.r16(self.CSR_X), m.r16(self.CSR_Y)
        xa, ya = max(0, x0), max(0, y0)
        xb, yb = min(640, x0 + w), min(480, y0 + h)
        if xa >= xb or ya >= yb:
            return screen
        bg = m.mem[self.CSR_BG:self.CSR_BG + w * h].reshape(h, w)[ya - y0:yb - y0, xa - x0:xb - x0]
        fg = m.mem[self.CSR_FG:self.CSR_FG + w * h].reshape(h, w)[ya - y0:yb - y0, xa - x0:xb - x0]
        # only where the sprite is really on the screen now (the game may have drawn over it)
        on = (fg != bg) & (screen[ya:yb, xa:xb] == fg)
        if not on.any():
            return screen
        screen = screen.copy()
        screen[ya:yb, xa:xb][on] = bg[on]
        return screen

    def _drop_cursor(self, c):
        spr = self.cursor_sprite()
        if spr is None:
            return
        (ox, oy), fg, mask = spr
        if not mask.any():
            return
        if self.cursor_canvas is not None:
            cx, cy = self.cursor_canvas
        else:
            cx, cy = self.game_to_canvas(self.m.r16(CUR_X), self.m.r16(CUR_Y))
        x0, y0 = cx + ox, cy + oy
        xa, ya = max(0, x0), max(0, y0)
        xb, yb = min(c.shape[1], x0 + fg.shape[1]), min(c.shape[0], y0 + fg.shape[0])
        if xa < xb and ya < yb:
            sub = (slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))
            c[ya:yb, xa:xb][mask[sub]] = fg[sub][mask[sub]]

    def _compose(self, c, screen):
        geom = self.layout()
        if geom != PANEL:
            c[:, EXTRA // 2:EXTRA // 2 + 640] = screen          # pillarbox
            if geom is not None:                                 # wide view in place
                w, h, x, y = geom
                self._pane(c, screen, x, y, w, h, x)
            return c
        V = screen
        e = EXTRA
        pw = 428 + e                                              # pane width 642
        # metal frame around the pane: sides as is, top/bottom strips repeated sideways
        c[0:338, 0:12] = V[0:338, 0:12]
        c[0:338, 12 + pw:24 + pw] = V[0:338, 440:452]
        idx = 12 + (np.arange(pw) % 428)
        c[0:12, 12:12 + pw] = V[0:12][:, idx]
        c[336:338, 12:12 + pw] = V[336:338][:, idx]
        self._pane(c, V, 12, 12, 428, 324, 12)
        # right column (inventory, score, buttons, auxiliary panel bar)
        c[0:365, 452 + e:640 + e] = V[0:365, 452:640]
        # verb bar, lengthened by repeating a plain column before its right end
        c[338:365, 0:440] = V[338:365, 0:440]
        _fill_cols(c[338:365, 440:440 + e], V[338:365, 439])
        c[338:365, 440 + e:452 + e] = V[338:365, 440:452]
        # message box, widened the same way; the buttons move right
        c[365:480, 0:MSG_L] = V[365:480, 0:MSG_L]
        col = V[365:480, MSG_R - 1].copy()       # a plain box column: borders as they are,
        col[2:112] = np.bincount(V[367:477, MSG_L:MSG_R].ravel()).argmax()   # interior = background
        _fill_cols(c[365:480, MSG_L:MSG_R + e], col)
        c[365:480, MSG_L + e // 2:MSG_R + e // 2] = V[365:480, MSG_L:MSG_R]   # centred
        c[365:480, 360 + e:640 + e] = V[365:480, 360:640]
        return c

    def pane_reference(self, c):
        """What the 3D pane of canvas c is compared with to find the game's overlays (pixels
        that differ are shown from the game's screen, on top of the full-resolution frame).
        Normally the game's own 1x frame. With the GPU drawing everything (the game's fillers
        off) that frame is blank, so anything the game leaves in video memory would count:
        the cursor, but also stale patches its cursor code puts back (a piece of a menu
        screen saved under the cursor, restored after returning to the room). Then only a
        box around the cursor is taken from the game's screen."""
        f = self.frame
        g = self.gpu
        if g is None or not getattr(g.cap, "skip_soft", False):
            return f
        w, h, x, y = self.geom
        px = 12 if self.geom == PANEL else x
        region = c[y:y + h, px:px + w + EXTRA]
        ref = region.copy()                          # equal everywhere: no overlay ...
        if self.cursor_canvas is not None:
            cx, cy = self.cursor_canvas
        else:
            cx, cy = self.game_to_canvas(self.m.r16(CUR_X), self.m.r16(CUR_Y))
        lx, ly = cx - px, cy - y
        spr = self.cursor_sprite()
        if spr is not None:
            # the game's own record of the cursor: only the sprite's pixels are overlay,
            # whatever the screen under it holds (with the game's fillers off, the screen
            # around the cursor can be leftover pixels: a box of noise or stale stripes)
            (ox, oy), fg, mask = spr
            x0, y0 = lx + ox, ly + oy
            xa, ya = max(0, x0), max(0, y0)
            xb, yb = min(ref.shape[1], x0 + fg.shape[1]), min(ref.shape[0], y0 + fg.shape[0])
            if xa < xb and ya < yb:
                sub = (slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))
                mk, pix = mask[sub], fg[sub]
                dst = region[ya:yb, xa:xb]
                dst[mk] = pix[mk]                     # the sprite itself, from the game's buffer
                ref[ya:yb, xa:xb][mk] = pix[mk] ^ 1   # ... and marked as overlay
            return ref
        lo, hi = SPRITE
        x0, x1 = max(0, lx + lo), min(ref.shape[1], lx + hi)
        y0, y1 = max(0, ly + lo), min(ref.shape[0], ly + hi)
        if x0 < x1 and y0 < y1:
            ref[y0:y1, x0:x1] = f[y0:y1, x0:x1]       # ... except around the cursor
        return ref

    # The game's cursor (obj1+0x42B70 and around): the screen rectangle under it is saved to
    # CSR_BG (obj1+0x42BC3), copied to CSR_FG with the sprite drawn in, and CSR_FG is
    # written to the screen. Rectangle: CSR_W x CSR_H at screen (CSR_X, CSR_Y).
    CSR_BG, CSR_FG, CSR_MAX = 0x2E638C, 0x2E6C7C, 0x8F0
    CSR_W, CSR_H, CSR_Y, CSR_X = 0x2E7B4E, 0x2E7B64, 0x2E7B68, 0x2E7B6A
    CSR_SHOWN = 0x2C0160               # 1 in interactive mode (the cursor is drawn)
    # Set by the window while its own switch to movement mode and back is under way: the
    # game still draws its cursor for a few frames there, moving with the mouse (and on the
    # way back at the wrong spot until the window puts it back), which looks like a glitch.
    hide_cursor = False

    def cursor_sprite(self):
        """-> ((x, y) of the cursor rectangle relative to the cursor position, sprite pixels
        (h, w), mask of the sprite's own pixels) from the game's cursor buffers, or None."""
        m = self.m
        import time
        now = time.perf_counter()
        if m.r8(self.CSR_SHOWN):
            self._csr_seen = now
        hidden = now - getattr(self, "_csr_seen", -1.0) > 0.3   # the flag also blinks to 0 on redraws
        w, h = m.r16(self.CSR_W), m.r16(self.CSR_H)
        if not (0 < w <= 64 and 0 < h <= 64 and w * h <= self.CSR_MAX):
            return None
        bg = m.mem[self.CSR_BG:self.CSR_BG + w * h].reshape(h, w)
        fg = m.mem[self.CSR_FG:self.CSR_FG + w * h].reshape(h, w)
        mask = fg != bg                    # all False: drawn without visible pixels
        if hidden or self.hide_cursor:
            mask = np.zeros_like(mask)     # movement mode: no cursor on screen
        rx, ry = m.r16(self.CSR_X) - m.r16(CUR_X), m.r16(self.CSR_Y) - m.r16(CUR_Y)
        if -64 < rx <= 0 and -64 < ry <= 0:
            self._csr_off = (rx, ry)
        else:
            # the cursor has moved since the game drew it: keep the sprite's last offset
            # from the cursor position (the hotspot, and any clipping at the screen edge)
            rx, ry = getattr(self, "_csr_off", (0, 0))
        return (rx, ry), fg.copy(), mask

    def hi_pane(self, c):
        """For a composed base canvas c: (pane x, y, w, h in canvas px, overlay mask) when the
        full-resolution frame can be shown in the pane, else None."""
        S = self.OS
        geom = self.layout()
        big, f = getattr(self, "big", None), self.frame
        if S == 1 or geom is None or big is None or f is None:
            return None
        w, h, x, y = geom
        px = 12 if geom == PANEL else x
        pw = w + EXTRA
        if f.shape != (h, pw) or big.shape[:2] != (h * S, pw * S):    # indices or RGB
            return None
        region = c[y:y + h, px:px + pw]
        if (region != f).mean() > 0.4:           # a video or close-up fills the view
            return None
        over = region != self.pane_reference(c)
        return px, y, pw, h, over

    def compose_hi(self, screen):
        """Canvas at the render scale: the UI upscaled (nearest), the 3D pane at full
        resolution, with the game's overlays (cursor, text) on top."""
        c = self.compose(screen)
        S = self.OS
        if S == 1:
            return c
        C = np.repeat(np.repeat(c, S, axis=0), S, axis=1)
        geom = self.layout()
        big, f = getattr(self, "big", None), self.frame
        if geom is None or big is None or f is None:
            return C
        w, h, x, y = geom
        px = 12 if geom == PANEL else x
        pw = w + EXTRA
        if f.shape != (h, pw) or big.shape != (h * S, pw * S):    # (an RGB pane does not fit)
            return C
        region = c[y:y + h, px:px + pw]
        over = region != f                       # overlays, or something else in the view
        if over.mean() > 0.4:
            return C
        o = np.repeat(np.repeat(over, S, axis=0), S, axis=1)
        dst = C[y * S:(y + h) * S, px * S:(px + pw) * S]
        np.copyto(dst, big, where=~o)
        return C

    def _pane(self, c, V, x, y, w, h, cx):
        """Draw the wide 3D frame (game view at x, y) at canvas column cx, with the game's
        overlays (cursor, text) on top."""
        mid = V[y:y + h, x:x + w]
        vview_x = x
        x = cx
        f = self.frame
        if f is None or f.shape != (h, w + EXTRA):
            c[y:y + h, x + EXTRA // 2:x + EXTRA // 2 + w] = mid  # no wide frame yet
            return c
        ref = f[:, EXTRA // 2:EXTRA // 2 + w]
        diff = mid != ref
        if diff.mean() > 0.4:
            # something else fills the view (a video, a close-up): show it, sides dark
            c[y:y + h, x + EXTRA // 2:x + EXTRA // 2 + w] = mid
            return c
        c[y:y + h, x:x + w + EXTRA] = f
        vx0 = x + EXTRA // 2                     # canvas column of the game view's left edge
        cc = self.cursor_canvas
        if cc is not None:
            # the game's cursor is parked inside its view while ours is in a side strip:
            # move its sprite (the pixels that differ from the frame) to our position
            gx, gy = self.m.r16(CUR_X) - vview_x, self.m.r16(CUR_Y) - y
            tx, ty = cc[0] - vx0, cc[1] - y        # where it should be, in view coords
            if (gx, gy) != (tx, ty) and 0 <= gx < w and 0 <= gy < h:
                lo, hi = SPRITE
                x0, x1, y0, y1 = max(0, gx + lo), min(w, gx + hi), max(0, gy + lo), min(h, gy + hi)
                box = diff[y0:y1, x0:x1].copy()
                spr = mid[y0:y1, x0:x1]
                diff[y0:y1, x0:x1] = False
                c[y:y + h, vx0:vx0 + w][diff] = mid[diff]
                ys, xs = np.nonzero(box)
                px, py = vx0 + x0 + xs + (tx - gx), y + y0 + ys + (ty - gy)
                ok = (px >= x) & (px < x + w + EXTRA) & (py >= y) & (py < y + h)
                c[py[ok], px[ok]] = spr[ys[ok], xs[ok]]
                return c
        c[y:y + h, vx0:vx0 + w][diff] = mid[diff]
        return c
