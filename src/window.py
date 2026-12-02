"""Live game window: shows the emulated framebuffer and feeds mouse/keyboard input."""
import os
import time
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame

# pygame key -> PC scancode set 1 (make code; extended keys get an 0xE0 prefix)
SCANCODES = {
    pygame.K_ESCAPE: 0x01, pygame.K_1: 0x02, pygame.K_2: 0x03, pygame.K_3: 0x04, pygame.K_4: 0x05,
    pygame.K_5: 0x06, pygame.K_6: 0x07, pygame.K_7: 0x08, pygame.K_8: 0x09, pygame.K_9: 0x0A,
    pygame.K_0: 0x0B, pygame.K_MINUS: 0x0C, pygame.K_EQUALS: 0x0D, pygame.K_BACKSPACE: 0x0E,
    pygame.K_TAB: 0x0F, pygame.K_q: 0x10, pygame.K_w: 0x11, pygame.K_e: 0x12, pygame.K_r: 0x13,
    pygame.K_t: 0x14, pygame.K_y: 0x15, pygame.K_u: 0x16, pygame.K_i: 0x17, pygame.K_o: 0x18,
    pygame.K_p: 0x19, pygame.K_LEFTBRACKET: 0x1A, pygame.K_RIGHTBRACKET: 0x1B, pygame.K_RETURN: 0x1C,
    pygame.K_LCTRL: 0x1D, pygame.K_a: 0x1E, pygame.K_s: 0x1F, pygame.K_d: 0x20, pygame.K_f: 0x21,
    pygame.K_g: 0x22, pygame.K_h: 0x23, pygame.K_j: 0x24, pygame.K_k: 0x25, pygame.K_l: 0x26,
    pygame.K_SEMICOLON: 0x27, pygame.K_QUOTE: 0x28, pygame.K_BACKQUOTE: 0x29, pygame.K_LSHIFT: 0x2A,
    pygame.K_BACKSLASH: 0x2B, pygame.K_z: 0x2C, pygame.K_x: 0x2D, pygame.K_c: 0x2E, pygame.K_v: 0x2F,
    pygame.K_b: 0x30, pygame.K_n: 0x31, pygame.K_m: 0x32, pygame.K_COMMA: 0x33, pygame.K_PERIOD: 0x34,
    pygame.K_SLASH: 0x35, pygame.K_RSHIFT: 0x36, pygame.K_LALT: 0x38, pygame.K_SPACE: 0x39,
    pygame.K_F1: 0x3B, pygame.K_F2: 0x3C, pygame.K_F3: 0x3D, pygame.K_F4: 0x3E, pygame.K_F5: 0x3F,
    pygame.K_F6: 0x40, pygame.K_F7: 0x41, pygame.K_F8: 0x42, pygame.K_F9: 0x43, pygame.K_F10: 0x44,
    pygame.K_F11: 0x57, pygame.K_F12: 0x58,
    pygame.K_UP: 0x48, pygame.K_DOWN: 0x50, pygame.K_LEFT: 0x4B, pygame.K_RIGHT: 0x4D,
    pygame.K_HOME: 0x47, pygame.K_END: 0x4F, pygame.K_PAGEUP: 0x49, pygame.K_PAGEDOWN: 0x51,
    pygame.K_INSERT: 0x52, pygame.K_DELETE: 0x53,
}
EXTENDED = {pygame.K_UP, pygame.K_DOWN, pygame.K_LEFT, pygame.K_RIGHT, pygame.K_HOME, pygame.K_END,
            pygame.K_PAGEUP, pygame.K_PAGEDOWN, pygame.K_INSERT, pygame.K_DELETE, pygame.K_RCTRL}


class GameWindow:
    def __init__(self, machine, scale=2):
        self.m = machine
        self.scale = scale
        self.ws = getattr(machine, "widescreen", None)     # widescreen mod (854x480 canvas)
        self.ws_toggle_ok = True    # F9 (off while recording: the setting is part of the recording)
        self.cw = 854 if (self.ws and self.ws.enabled) else 640
        self.rs = self.ws.OS if (self.ws and self.cw != 640) else 1   # render scale of the canvas
        self.cur = None             # widescreen: our cursor on the canvas (interactive mode)
        import story
        self.story = story.Story(machine)
        self.story_on = True        # F3: path / good guy points overlay
        self.size = (self.cw * scale, 480 * scale)
        self.smooth_filter = True   # F5: smooth (linear) or sharp (nearest) GPU scaling
        self.gpu = True
        self.gl = None              # gl_present.GLPresenter when an OpenGL window is open
        self.gl_failed = os.environ.get("PANDORA_GL", "1") == "0"
        pygame.init()
        self._open_display()
        import splash
        splash.close()                 # the EXE's splash screen: the window is here now
        self.closed = False
        self.scan_queue = []
        self.new_scans = []
        self.shot_requested = False
        self.grabbed = False
        self.wasd = True            # F11 toggles: when on, W/A/S/D/Q/E drive the mouse
        self.wasd_speed = 6         # game pixels per frame ("motion" method)
        self.wasd_method = "position"   # F9 toggles "position" (joystick-like) / "motion"
        self.wasd_reach = 0.6       # fraction of the half-range the cursor is pushed off-centre
        self.sens = 1.25            # cursor sensitivity (F7 / F8)
        self.look_sens = 2.5        # mouse-look sensitivity in movement mode (Shift+F7 / Shift+F8)
        self.auto_move = True       # W/A/S/D switch to movement mode and back (F6 toggles)
        self.move_down = set()
        self.move_released_at = None
        self.auto_moving = False    # automatic switching: movement mode wanted
        self.auto_in = False        # ... and where our Space taps have put the game
        self.space_stage = None     # "down" / "up" while a tap is under way
        self.space_mark = None      # time of its last step
        self.last_move_scan = None  # time a movement key change was last sent
        self.held_scans = []        # movement keys waiting for the switch
        self.space_verify = None    # (time, movement expected) a tap's result is checked at
        self.space_fails = 0        # taps in a row that did not switch
        self.space_last = -99.0     # time of our last tap
        self.auto_suppressed = False  # gave up switching until the movement keys are released
        # Dynamic movement mode (option): the game stays in interactive mode; W/A/S/D walk
        # (auto switching, as F6), a right button HELD switches to movement mode and the
        # mouse looks around until it is released, a short right click stays the game's own
        # right click (next verb). In movement mode (walking too) the mouse looks as always.
        self.dynamic_move = True    # Preferences option, saved in run/settings.json
        self.rmb_down_at = None     # right button down, not yet decided: click or hold
        self.rmb_motion = [0, 0]    # motion while undecided (window pixels)
        self.rmb_up_at = None       # a short click went out: release it at this time
        self.look_held = False      # right button held: looking around
        self.look_restore = None    # (driver x, y, canvas cursor, deadline): the cursor before
                                    # our switch to movement mode, put back on the return
        self.last_input = time.perf_counter()   # last key, button or mouse motion
        self.held = set()
        self.frac = [0.0, 0.0]
        self.slide_button = False
        self.status = ""
        self._caption()

    def _caption(self):
        if getattr(self, "dynamic_move", False):
            mode = "dynamic movement: WASD walks, hold right button to look"
        else:
            mode = ("WASD walks (auto movement mode, F6)" if getattr(self, "auto_move", True) else "WASD (auto mode off, F6)")
        mode += ", Q/E turn" if self.wasd else ""
        grab = "Ctrl+F10 releases mouse" if self.grabbed else "click to capture mouse"
        filt = "smooth" if getattr(self, "smooth_filter", True) else "sharp"
        pygame.display.set_caption(f"Pandora Directive  |  {mode}  |  cursor x{self.sens:.2f} (F7/F8) look x{getattr(self, 'look_sens', 2.5):.2f} (Shift+F7/F8)  |  "
                                   f"Alt+Enter fullscreen, F5 {filt}  |  {grab}  |  {self.status}")

    def set_status(self, text):
        self.status = text
        self._caption()

    def _grab(self, on):
        # Hide first, then grab: only then does SDL switch to relative mouse mode, where the
        # (hidden) system pointer never stops at or leaves the window edges while turning.
        # Grabbing first left it free to wander out of the window.
        self.grabbed = on
        if on:
            pygame.mouse.set_visible(False)
            pygame.event.set_grab(True)
        else:
            pygame.event.set_grab(False)
            pygame.mouse.set_visible(True)
        self._caption()

    def _owns_cursor(self):
        """Widescreen: the window moves its own cursor over the 854-wide canvas in
        interactive mode; the game's cursor follows (see Widescreen.set_cursor)."""
        return self.cw != 640 and self.ws.cursor_mode() and not self.in_movement_mode()

    def _sync_cursor(self):
        """Keep the canvas cursor on the game's cursor while the game moves it."""
        if self.cw == 640:
            return
        if self._owns_cursor():
            if self.cur is not None:        # taken over by the first mouse motion
                self.ws.set_cursor(*self.cur)
        else:
            self.cur = None
            self.ws.release_cursor()

    def _move(self, dx, dy):
        """Relative motion in window pixels -> game pixels, keeping fractional remainders."""
        if self.dynamic_move and self.look_held:
            self._look(dx, dy)
            return
        if self._owns_cursor():
            if self.cur is None:
                self.cur = list(map(float, self.ws.game_to_canvas(self.m.r16(0x2C0167), self.m.r16(0x2C0169))))
            r = self._view_rect(self.cw, 480)
            cx = self.cur[0] + dx * self.cw / max(r.w, 1) * self.sens
            cy = self.cur[1] + dy * 480 / max(r.h, 1) * self.sens
            cx = max(0.0, min(self.cw - 1.0, cx)); cy = max(0.0, min(479.0, cy))
            if int(cx) != int(self.cur[0]) or int(cy) != int(self.cur[1]):
                cx = float(self.ws.skip_gaps(int(cx), int(cy), dx))
            self.cur = [cx, cy]
            self.ws.set_cursor(cx, cy)
            return
        mouse = self.m.mouse
        sw, sh = self._view_rect(640, 480).size     # motion relative to the visible picture
        sw = sw * 640 // self.cw                    # the game's 640 columns, not the wide canvas
        w = mouse["maxx"] - mouse["minx"] + 1     # map the window onto the driver's range
        h = mouse["maxy"] - mouse["miny"] + 1
        k = self.look_sens if self.in_movement_mode() else self.sens
        self.frac[0] += dx * w / max(sw, 1) * k
        self.frac[1] += dy * h / max(sh, 1) * k
        ix, iy = int(self.frac[0]), int(self.frac[1])
        self.frac[0] -= ix; self.frac[1] -= iy
        if ix or iy:
            self.m.mouse["move"](ix, iy)

    # ------------------------------------------------------------ dynamic movement mode
    LOOK_HOLD = 0.2          # s the right button must stay down to look (shorter: a click)
    LOOK_DRAG = 6            # window pixels of motion with it down that start a look at once
    CLICK_LEN = 0.06         # s a short right click is held down for the game

    def _look(self, dx, dy):
        """Mouse-look while the right button is held: motion counters only (movement mode
        turns and tilts by them), the driver's cursor position stays where it was."""
        if not self.in_movement_mode():
            return                  # not switched (yet, or this screen has no movement mode)
        mouse = self.m.mouse
        sw, sh = self._view_rect(640, 480).size
        sw = sw * 640 // self.cw
        w = mouse["maxx"] - mouse["minx"] + 1
        h = mouse["maxy"] - mouse["miny"] + 1
        self.frac[0] += dx * w / max(sw, 1) * self.look_sens
        self.frac[1] += dy * h / max(sh, 1) * self.look_sens
        ix, iy = int(self.frac[0]), int(self.frac[1])
        self.frac[0] -= ix; self.frac[1] -= iy
        mouse["mx"] += ix
        mouse["my"] += iy * 2       # as the driver: 16 mickeys per 8 pixels vertically

    def _rmb(self, down):
        """Dynamic movement mode: the right button. Decided on release or after LOOK_HOLD."""
        now = time.perf_counter()
        if down:
            if self.rmb_up_at is not None:       # the last click is still going out
                self._button(2, False); self.rmb_up_at = None
            self.rmb_down_at, self.rmb_motion = now, [0, 0]
            return
        if self.rmb_down_at is not None:         # released before it became a hold: a click
            self.rmb_down_at = None
            self._button(2, True)
            self.rmb_up_at = now + self.CLICK_LEN
        elif self.look_held:
            self._look_end()

    def _look_start(self):
        self.rmb_down_at = None
        self.look_held = True
        self.frac = [0.0, 0.0]
        self.move_released_at = None
        if (not self.auto_suppressed and self._look_allowed() and (
                self.auto_moving or self.auto_in or self.space_stage or not self._game_moving())):
            self._save_cursor()
            self.auto_moving = True              # movement mode while the button is held

    def _save_cursor(self):
        """Our switch to movement mode (W/A/S/D or a held right button) is starting: note
        where the interactive cursor is, to put it back when the game returns. A switch
        that comes while the last return is still under way keeps the first position."""
        if self.look_restore is not None:
            x, y, cur, _ = self.look_restore
            self.look_restore = (x, y, cur, None)
            return
        if self.auto_moving or self.auto_in:
            return                               # already in (or on the way to) movement
        mouse = self.m.mouse
        self.look_restore = (mouse["x"], mouse["y"], list(self.cur) if self.cur else None, None)

    def _look_allowed(self):
        """Widescreen knows when a 3D view is up: no switching on other screens."""
        return self.ws is None or not self.ws.enabled or self.ws.layout() is not None

    def _look_end(self):
        self.look_held = False
        if not self.move_down:
            self.move_released_at = time.perf_counter()
            self.auto_suppressed = False

    # Standing still (dynamic movement mode): the game in its own movement mode (entered
    # with Space, or left there) with no key, button or mouse motion for STILL seconds goes
    # back to interactive mode, with the same Space tap as our own switching. Only with the
    # game's movement-mode bit set and a 3D view up: a video or a conversation also hides
    # the cursor, and a Space there would skip it.
    STILL = float(os.environ.get("PANDORA_STILL", 0.8))
    MOVE_BIT = 0x2E08B4                  # bit 0: the game's movement handler is on

    def _still_check(self, now):
        if (not self.dynamic_move or self.auto_moving or self.auto_in or self.space_stage is not None
                or self.move_down or self.look_held or self.rmb_down_at is not None or self.held
                or self.held_scans or self.auto_suppressed):
            return
        if now - getattr(self, "last_input", 0.0) < self.STILL or now - self.space_last < self.RESYNC:
            return
        if not (self.m.r8(self.MOVE_BIT) & 1 and self._game_moving() and self._look_allowed()):
            return
        self.auto_in = True       # count it as our movement mode: _mode_tick taps Space back

    def _dynamic_tick(self):
        now = time.perf_counter()
        if self.rmb_up_at is not None and now >= self.rmb_up_at:
            self._button(2, False)
            self.rmb_up_at = None
        if self.rmb_down_at is not None and now - self.rmb_down_at >= self.LOOK_HOLD:
            self._look_start()
        self._still_check(now)
        if self.ws is not None:                  # no cursor in the view while we switch
            self.ws.hide_cursor = bool(self.auto_moving or self.auto_in or self.space_stage is not None
                                       or self.look_restore is not None)
        r = self.look_restore
        if r is None:
            return
        if self.auto_moving or self.look_held:   # still in movement mode: wait
            if r[3] is not None:
                self.look_restore = (*r[:3], None)
            return
        if r[3] is None:                         # the way back starts: give it 2 s
            r = self.look_restore = (*r[:3], now + 2.0)
        if now > r[3]:                           # the game did not come back: forget it
            self.look_restore = None
            return
        # back in interactive mode (the cursor drawn again after our last Space): put the
        # cursor back where it was before movement mode
        if (self.auto_moving or self.auto_in or self.space_stage is not None
                or getattr(self, "_cursor_seen", 0.0) <= self.space_last):
            return
        x, y, cur, _ = r
        mouse = self.m.mouse
        mouse["x"] = mouse["fx"] = x
        mouse["y"] = mouse["fy"] = y
        mouse["mx"] = mouse["my"] = 0
        if cur is not None and self._owns_cursor():
            self.cur = list(cur)
            self.ws.set_cursor(*self.cur)
        self.look_restore = None

    def _dynamic_cancel(self):
        """Focus lost / option turned off: no button left down, no look left on."""
        if self.rmb_up_at is not None or self.rmb_down_at is not None:
            if self.rmb_up_at is not None:
                self._button(2, False)
            self.rmb_up_at = self.rmb_down_at = None
        if self.look_held:
            self._look_end()

    VIEW_KEYS = {pygame.K_F2, pygame.K_F3, pygame.K_F4}     # rendering quality hotkeys
    SIZE_KEYS = {getattr(pygame, f"K_{i}") for i in range(10)}   # movement-mode window size

    def _view_key(self, e, down):
        """Keys that change the (forced) view settings: F2-F4 always, 1-0 in movement mode.
        A key swallowed on the way down is swallowed on the way up too."""
        held = self.__dict__.setdefault("_swallowed", set())
        if not down:
            if e.key in held:
                held.discard(e.key)
                return True
            return False
        if e.key in self.VIEW_KEYS or (e.key in self.SIZE_KEYS and self.in_movement_mode()):
            held.add(e.key)
            return True
        return False

    def _cursor_game_pos(self):
        if self.ws is not None and self.cur is not None and self._owns_cursor():
            gx, gy, _ = self.ws.canvas_to_game(*self.cur)
            return gx, gy
        return self.m.r16(0x2C0167), self.m.r16(0x2C0169)

    def _button(self, bit, down):
        mouse = self.m.mouse
        if down and self.ws is not None and self.ws.force_view and self.ws.in_prefs_blank(*self._cursor_game_pos()):
            self._option_click(*self._cursor_game_pos())   # our options replace the forced ones
            return
        if down:
            mouse["buttons"] |= bit
            mouse["presses"][{1: 0, 2: 1, 4: 2}[bit]] += 1
        else:
            mouse["buttons"] &= ~bit

    # The game handles W/A/S/D itself in movement mode (verified by replay probes), so
    # only Q/E are intercepted: they turn by synthesizing horizontal mouse motion.
    WASD_KEYS = {pygame.K_q, pygame.K_e}

    def _wasd_tick(self):
        """Synthesize mouse motion for held movement keys (called once per frame).

        Assumption to verify in play: in VR movement mode, moving the mouse up/down
        walks forward/back, left/right turns, and moving with the left button held slides.
        """
        dx = self.wasd_speed * ((pygame.K_e in self.held) - (pygame.K_q in self.held))
        if dx:
            self.m.mouse["move"](dx, 0)

    def _wasd_position(self):
        """Joystick-style: hold the cursor off-centre while movement keys are held.

        W/S put the cursor above/below centre, Q/E left/right of centre (turn),
        A/D left/right of centre with the left button held (strafe). No motion
        counters are touched, so the game's mouse-look does not react.
        """
        mouse = self.m.mouse
        h = self.held
        fwd = (pygame.K_w in h) - (pygame.K_s in h)
        turn = (pygame.K_e in h) - (pygame.K_q in h)
        strafe = (pygame.K_d in h) - (pygame.K_a in h)
        active = bool(fwd or turn or strafe)
        want_button = strafe != 0
        if want_button != self.slide_button:
            self._button(1, want_button)
            self.slide_button = want_button
        cx = (mouse["minx"] + mouse["maxx"]) // 2
        cy = (mouse["miny"] + mouse["maxy"]) // 2
        if active:
            ox = int((turn or strafe) * (mouse["maxx"] - mouse["minx"]) * self.wasd_reach / 2)
            oy = int(-fwd * (mouse["maxy"] - mouse["miny"]) * self.wasd_reach / 2)
            mouse["x"] = mouse["fx"] = cx + ox
            mouse["y"] = mouse["fy"] = cy + oy
            self._was_active = True
        elif getattr(self, "_was_active", False):
            mouse["x"] = mouse["fx"] = cx       # key released: back to centre = stop
            mouse["y"] = mouse["fy"] = cy
            self._was_active = False

    def _open_gl(self, fullscreen=False):
        """OpenGL window, presented by gl_present (the whole picture built on the GPU)."""
        if self.gl_failed or os.environ.get("SDL_VIDEODRIVER") == "dummy":
            return False
        try:
            import gl_present
            flags = pygame.OPENGL | pygame.DOUBLEBUF
            flags |= pygame.FULLSCREEN if fullscreen else pygame.RESIZABLE
            if os.environ.get("PANDORA_HIDDEN"):
                flags |= pygame.HIDDEN
            pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MAJOR_VERSION, 3)
            pygame.display.gl_set_attribute(pygame.GL_CONTEXT_MINOR_VERSION, 3)
            pygame.display.gl_set_attribute(pygame.GL_CONTEXT_PROFILE_MASK, pygame.GL_CONTEXT_PROFILE_CORE)
            if fullscreen:
                sizes = pygame.display.get_desktop_sizes() if hasattr(pygame.display, "get_desktop_sizes") else []
                size = sizes[0] if sizes else (0, 0)
            else:
                k = max(self.rs, self.scale)
                size = (self.cw * k, 480 * k)
                info = pygame.display.Info()
                if info.current_w > 0 and (size[0] > info.current_w * 0.95 or size[1] > info.current_h * 0.9):
                    f = min(info.current_w * 0.95 / size[0], info.current_h * 0.9 / size[1])
                    size = (int(size[0] * f), int(size[1] * f))
            if os.environ.get("PANDORA_HIDDEN"):     # test runs: a real GL window, never shown
                flags |= pygame.HIDDEN
            self.screen = pygame.display.set_mode(size, flags)
            pygame.display.set_gl_swap_interval(0) if hasattr(pygame.display, "set_gl_swap_interval") else None
            self.gl = gl_present.GLPresenter()
            return True
        except Exception as e:
            print(f"[window] OpenGL presentation unavailable ({e!r}); using the SDL renderer")
            self.gl, self.gl_failed = None, True
            return False

    def _open_display(self, fullscreen=False):
        """640x480 logical surface scaled by the GPU (SDL renderer), letterboxed to 4:3."""
        self._open_display_mode(fullscreen)
        if getattr(self, "grabbed", False):
            self._grab(True)                 # a new window: capture the mouse again

    def _open_display_mode(self, fullscreen=False):
        if self._open_gl(fullscreen):
            return
        os.environ["SDL_RENDER_SCALE_QUALITY"] = "1" if self.smooth_filter else "0"
        if self.gpu:
            try:
                flags = pygame.SCALED | (pygame.FULLSCREEN if fullscreen else pygame.RESIZABLE)
                self.screen = pygame.display.set_mode((self.cw * self.rs, 480 * self.rs), flags)
                return
            except pygame.error:
                self.gpu = False             # e.g. headless dummy driver
        self.screen = pygame.display.set_mode((0, 0) if fullscreen else self.size,
                                              pygame.FULLSCREEN if fullscreen else pygame.RESIZABLE)

    def toggle_fullscreen(self):
        self.fullscreen = not getattr(self, "fullscreen", False)
        if self.gl is not None:
            self.gl = None
            self._open_display(self.fullscreen)
            self._last_key = None
        elif self.gpu:
            try:
                pygame.display.toggle_fullscreen()
            except pygame.error:
                self._open_display(self.fullscreen)
        else:
            self._open_display(self.fullscreen)
        if self.fullscreen:
            self._grab(True)
        if self.gl is None:
            self.screen.fill((0, 0, 0))

    def toggle_filter(self):
        self.smooth_filter = not self.smooth_filter
        self._last_key = None
        if self.gl is None:
            self._open_display(getattr(self, "fullscreen", False))
        self._caption()

    def window_size(self):
        """The real window size. With an OpenGL display pygame keeps reporting the size the
        surface was first created with (e.g. after switching to fullscreen)."""
        if self.gl is not None:
            return pygame.display.get_window_size()
        return self.screen.get_size()

    def _view_rect(self, w, h):
        """Largest rectangle with the canvas aspect ratio (4:3, or 16:9 widescreen) centred in the window."""
        sw, sh = self.window_size()
        aspect = self.cw / 480
        if sw / max(sh, 1) > aspect:
            vh = sh
            vw = int(sh * aspect)
        else:
            vw = sw
            vh = int(sw / aspect)
        return pygame.Rect((sw - vw) // 2, (sh - vh) // 2, vw, vh)

    def _release_all(self):
        """Send key-up for every key the game may think is held (focus loss, Alt+F4)."""
        for code in (0x38, 0x1D, 0x2A, 0x36):     # Alt, Ctrl, Shifts
            self._scan(code | 0x80)
        if self.CROUCH_KEYS & self.move_down:     # Ctrl held: stand up again
            self.move_down -= self.CROUCH_KEYS
            self._scan(self.CROUCH_SCAN | 0x80)
            if not self.move_down and not self.look_held:
                self.move_released_at = time.perf_counter()
        self.held.clear()

    def _scan(self, code):
        self.scan_queue.append(code)
        self.new_scans.append(code)   # read and cleared by the recorder
        if os.environ.get("PANDORA_MODE_LOG"):
            self.m.log(f"[mode] t={time.perf_counter():.3f} scancode 0x{code:02X} queued")

    def _mode_log(self):
        """Debug (PANDORA_MODE_LOG=1): timeline of the cursor flag and camera motion."""
        m = self.m
        st = (m.r8(self.INTERACTIVE_FLAG), m.r32(0x2D16C9), m.r32(0x2D16CD), m.r32(0x2D1705))
        last = getattr(self, "_ml_last", None)
        now = time.perf_counter()
        mv = bool(m.r8(0x2E08B4) & 1)      # the game's movement-mode bit (lags, never blinks)
        if mv != getattr(self, "_ml_mv", None):
            m.log(f"[mode] t={now:.3f} movement handler {'set' if mv else 'clear'}")
            self._ml_mv = mv
        if last is not None:
            moving = st[1:] != last[1:]
            if st[0] != last[0]:
                m.log(f"[mode] t={now:.3f} cursor flag {st[0]}")
            if moving != getattr(self, "_ml_moving", False):
                m.log(f"[mode] t={now:.3f} camera {'moving' if moving else 'still'}")
                self._ml_moving = moving
        self._ml_last = st

    def pump(self):
        """Handle window events; update the mouse state the INT 33h handler reports."""
        self._mode_sample()
        if os.environ.get("PANDORA_MODE_LOG"):
            self._mode_log()
        for e in pygame.event.get():
            if e.type in (pygame.KEYDOWN, pygame.KEYUP, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP) or (
                    e.type == pygame.MOUSEMOTION and e.rel != (0, 0)):
                self.last_input = time.perf_counter()     # for "standing still"
            if e.type == pygame.QUIT:
                self.closed = True
            elif e.type == pygame.WINDOWFOCUSLOST:
                self._release_all()
                self._dynamic_cancel()
                if self.grabbed:
                    self._grab(False)
            elif e.type == pygame.MOUSEMOTION:
                if not self.grabbed:
                    continue
                if self.rmb_down_at is not None:     # right button down: click or look?
                    self.rmb_motion[0] += e.rel[0]; self.rmb_motion[1] += e.rel[1]
                    if max(map(abs, self.rmb_motion)) >= self.LOOK_DRAG:
                        self._look_start()
                        self._move(*self.rmb_motion)
                    continue
                self._move(*e.rel)
            elif e.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP):
                if not self.grabbed:
                    if e.type == pygame.MOUSEBUTTONDOWN:
                        self._grab(True)   # first click only captures the mouse
                    continue
                if e.button == 3 and (self.dynamic_move or self.rmb_down_at is not None or self.look_held):
                    self._rmb(e.type == pygame.MOUSEBUTTONDOWN)
                    continue
                bit = {1: 1, 3: 2, 2: 4}.get(e.button, 0)
                if bit:
                    self._button(bit, e.type == pygame.MOUSEBUTTONDOWN)
            elif e.type in (pygame.KEYDOWN, pygame.KEYUP):
                down = e.type == pygame.KEYDOWN
                if down and e.key == pygame.K_RETURN and (e.mod & pygame.KMOD_ALT):
                    self._scan(0xB8)              # the game already saw Alt go down: release it
                    self.toggle_fullscreen()
                    continue
                if e.key == pygame.K_F4 and (e.mod & pygame.KMOD_ALT):
                    self._release_all()      # Alt+F4 closes the window, not a game key
                    self.closed = True
                    continue
                if self.ws is not None and self.ws.force_view and self._view_key(e, down):
                    continue
                if down and e.key == pygame.K_F12:
                    self.shot_requested = True; continue
                if down and e.key == pygame.K_F5:
                    self.toggle_filter(); continue
                if down and e.key == pygame.K_F3:
                    self.story_on = not self.story_on; continue
                if down and e.key == pygame.K_F9:
                    if self.ws and self.ws_toggle_ok:
                        self.ws.set_enabled(not self.ws.enabled)
                        self.set_status("widescreen " + ("on" if self.ws.enabled else "off"))
                    continue
                if down and e.key == pygame.K_F6:
                    self.auto_move = not self.auto_move
                    self._caption(); continue
                if down and e.key in (pygame.K_F7, pygame.K_F8):
                    f = 1.25 if e.key == pygame.K_F8 else 1 / 1.25
                    if e.mod & pygame.KMOD_SHIFT:
                        self.look_sens = max(0.25, min(12.0, self.look_sens * f))
                    else:
                        self.sens = max(0.25, min(8.0, self.sens * f))
                    self._caption(); continue
                if down and e.key == pygame.K_F11:
                    self.wasd = not self.wasd; self.held.clear(); self._caption(); continue
                if down and e.key == pygame.K_F10 and (e.mod & pygame.KMOD_CTRL):
                    self._grab(False); continue
                if self.wasd and e.key in self.WASD_KEYS:
                    (self.held.add if down else self.held.discard)(e.key)
                    continue
                code = SCANCODES.get(e.key)
                crouch = e.key in self.CROUCH_KEYS
                if crouch:
                    code = self.CROUCH_SCAN                     # Ctrl: the game's crouch key
                    if down == (e.key in self.move_down):
                        continue                                # repeat, or up without down
                    if any(k in self.move_down for k in self.CROUCH_KEYS if k != e.key):
                        (self.move_down.add if down else self.move_down.discard)(e.key)
                        continue                                # the other Ctrl holds the crouch
                    if down:
                        self.rise = None
                        self._stand_h = self.m.r32(self.EYE_HEIGHT)
                    else:                                       # stand up before leaving
                        self.rise = (time.perf_counter() + self.RISE_MAX,
                                     getattr(self, "_stand_h", 0))
                if code is None:
                    continue
                if e.key in self.MOVE_KEYS:
                    if os.environ.get("PANDORA_MODE_LOG"):
                        self.m.log(f"[mode] t={time.perf_counter():.3f} key {pygame.key.name(e.key)} "
                                   f"{'down' if down else 'up'}")
                    if down:
                        self.move_down.add(e.key)
                        if (self.auto_move or self.dynamic_move) and not self.auto_suppressed and (
                                self.auto_moving or self.auto_in or self.space_stage or not self._game_moving()):
                            self._save_cursor()
                            self.auto_moving = True             # movement mode for this key
                    else:
                        self.move_down.discard(e.key)
                        if not self.move_down and not self.look_held:
                            self.move_released_at = time.perf_counter()
                            self.auto_suppressed = False
                    if self._mode_busy():                       # behind the mode switch
                        self.held_scans.append(code | (0 if down else 0x80))
                        continue
                if e.key in EXTENDED and not crouch:
                    self._scan(0xE0)
                self._scan(code | (0 if down else 0x80))
                if e.key in self.MOVE_KEYS:
                    self.last_move_scan = self._mark()
        self._sync_cursor()
        if self.wasd:
            self._wasd_tick()
        self._dynamic_tick()
        # back to interactive mode once the last movement key (and a looking right button)
        # is released
        if (self.auto_moving and not self.move_down and not self.look_held and self.move_released_at
                and time.perf_counter() - self.move_released_at >= self.BACK_DELAY
                and not self._rising()):
            self.move_released_at = None
            self.auto_moving = False
        self._mode_tick()

    # Automatic movement mode (F6): a movement key in interactive mode switches the game to
    # movement mode with a Space tap; releasing the last one switches back. The switching
    # does not read the game's mode while it works (every sign of it - the cursor flag, the
    # hide counter - blinks at some point of a switch or a redraw): it counts its own taps.
    # One tap at a time, each step STEP seconds (the game switches ~17 ms after the press;
    # its main loop is not a usable clock: interactive mode polls the mouse many times a pass):
    #   (STEP after the last movement-key change: with a movement key just released, a Space
    #   can be undone) -> Space down -> STEP -> Space up -> STEP (a movement key coming with
    #   the release is not seen as a move) -> the held movement keys go out.
    # The game's mode (from its cursor: seen drawn within the last 0.3 s = interactive) is
    # read to decide whether a key press needs the switch, and to check each tap: VERIFY s
    # after it the cursor must show the new mode, else the count follows the game (Space
    # does nothing on that screen; two such taps in a row stop the switching until the keys
    # are released); for RESYNC s after a tap the count follows the game whenever they
    # differ (a busy game - a voice line, a close-up - can take a Space a second late).
    STEP = float(os.environ.get("PANDORA_SWITCH_STEP", 0.03))
    BACK_DELAY = float(os.environ.get("PANDORA_BACK_DELAY", 0.0))

    def _mode_sample(self):
        """Once a pump: when the game's cursor was last seen drawn."""
        if self.m.r8(self.INTERACTIVE_FLAG):
            self._cursor_seen = time.perf_counter()

    def _game_moving(self):
        """The game's own mode as it shows: movement mode never draws the cursor."""
        return time.perf_counter() - getattr(self, "_cursor_seen", 0.0) > 0.3

    def _waited(self, mark):
        return time.perf_counter() - mark >= self.STEP

    def _mark(self):
        return time.perf_counter()

    def _mode_busy(self):
        """True while movement keys must wait for a switch."""
        return self.space_stage is not None or self.auto_moving != self.auto_in

    VERIFY = 0.45            # s after a tap: the cursor must show the new mode by then
    RESYNC = 1.5             # s after a tap: follow the game's mode if it differs from ours

    def _mode_tick(self):
        now = time.perf_counter()
        if self.space_verify is not None and now >= self.space_verify[0]:
            expect = self.space_verify[1]
            self.space_verify = None
            if self._game_moving() != expect:     # the tap did not switch (Space does
                self.auto_in = not expect         # nothing on this screen): resynchronise
                self.space_fails += 1
                if self.space_fails >= 2 and self.auto_moving:
                    self.auto_moving = False      # give up until the keys are released
                    self.auto_suppressed = True
            else:
                self.space_fails = 0
        if self.space_stage == "down":
            if self._waited(self.space_mark):
                self._scan(0xB9)                         # Space up
                self.space_stage, self.space_mark = "up", self._mark()
            return
        if self.space_stage == "up":
            if not self._waited(self.space_mark):
                return
            self.space_stage = None
        if (self.space_verify is None and now - self.space_last < self.RESYNC
                and self._game_moving() != self.auto_in):
            self.auto_in = self._game_moving()    # a busy game took one of our taps late
        if self.auto_moving != self.auto_in:
            if self.last_move_scan is not None and not self._waited(self.last_move_scan):
                return                                   # the last key change first
            self._scan(0x39)                             # Space down
            self.space_stage, self.space_mark = "down", self._mark()
            self.auto_in = not self.auto_in
            self.space_verify = (now + self.VERIFY, self.auto_in)
            self.space_last = now
            return
        if self.held_scans:
            held, self.held_scans = self.held_scans, []
            for code in held:
                self._scan(code)
            self.last_move_scan = self._mark()

    # Ctrl crouches: the game crouches while C is held in movement mode (eye height 360 ->
    # 90 at 0x2D16D5, back on release; R raises it to 480). Sent as C, and like W/A/S/D it
    # switches to movement mode from interactive mode and back on release.
    CROUCH_KEYS = {pygame.K_LCTRL, pygame.K_RCTRL}
    CROUCH_SCAN = 0x2E
    EYE_HEIGHT = 0x2D16D5        # the camera's eye height (360 << 10 standing)
    RISE_MAX = 1.5               # s at most to wait for standing up before leaving movement

    def _rising(self):
        """Ctrl just released: the game raises the view over a moment, and leaving movement
        mode before it is up again would leave the view low. True while it is still rising."""
        r = getattr(self, "rise", None)
        if r is None:
            return False
        until, height = r
        if time.perf_counter() > until or self.m.r32(self.EYE_HEIGHT) >= height:
            self.rise = None
            return False
        return True
    MOVE_KEYS = {pygame.K_w, pygame.K_a, pygame.K_s, pygame.K_d} | CROUCH_KEYS
    # 0x2C015F (used before) is the cursor-hide counter: it is also 1 for a moment whenever
    # the game hides the cursor to draw. 0x2C0160 is 1 in interactive mode, 0 in movement.
    INTERACTIVE_FLAG = 0x2C0160
    HIDE_COUNT = 0x2C015F

    def in_movement_mode(self):
        """Movement mode: switched there by us (or on the way), else the game's own mode."""
        return self.auto_moving or self.auto_in or self._game_moving()

    def present(self):
        v = self.m.video
        if v.vesa_mode is None and v.mode != 0x13:
            return
        g = getattr(self.ws, "gpu", None) if self.ws is not None else None
        if g is not None and g.flush():          # a draw list held back by the 60 fps cap
            from widescreen import V_PITCH, V_H
            if g.image_view == (self.m.r32(V_PITCH), self.m.r32(V_H)) and self.ws.big is not None:
                self.ws.big = g.image
        off = v.bank * 0x10000
        v.vram[off:off + 0x10000] = self.m.read(0xA0000, 0x10000)
        if v.vesa_mode is not None:
            w, h = v.width, v.height
            # last completed 3D frame while frames are coming in, else live video memory
            snap = v.svga_snapshot
            if snap is not None and self.m.clock() - getattr(v, "svga_snap_time", -1) < 0.1:
                pixels = snap
            else:
                pixels = bytes(v.vram[:w * h])
        else:
            w, h = 320, 200
            # last completed 3D frame if the renderer is running, else live memory
            snap = getattr(v, "frame_snapshot", None)
            pixels = snap if snap is not None else self.m.read(0xA0000, w * h)
        if self.cw != 640:
            import numpy as np
            # nothing changed since the last present: keep the picture (composing is costly)
            key = (pixels if v.vesa_mode is None else bytes(v.vram[:640 * 480]), self.ws.copies,
                   g.frames if g is not None else 0,
                   self.ws.cursor_canvas, self.ws.hide_cursor, self.ws.active, self.story_on,
                   self.story.state()["points"] if self.story_on else 0, len(self.story.menu()) if self.story_on else 0,
                   bytes(v.palette), self.window_size())
            if key == getattr(self, "_last_key", None):
                return
            self._last_key = key
            if v.vesa_mode is not None:
                if self.ws.active:
                    pixels = bytes(v.vram[:640 * 480])      # the wide frame is already complete
                scr = np.frombuffer(pixels, dtype=np.uint8)[:640 * 480].reshape(h, w)
                if (w, h) != (640, 480):
                    scr = scr[np.arange(480) * h // 480][:, np.arange(640) * w // 640]
            else:
                scr = np.frombuffer(pixels, dtype=np.uint8).reshape(200, 320)
                scr = scr[np.arange(480) * 200 // 480][:, np.arange(640) // 2]
            canvas = self.ws.compose(np.ascontiguousarray(scr))
            pixels, (w, h) = canvas.tobytes(), (canvas.shape[1], canvas.shape[0])
        if self.gl is not None:
            import numpy as np
            if self.cw == 640:                       # 4:3: the screen itself is the canvas
                canvas = np.frombuffer(pixels, dtype=np.uint8)[:w * h].reshape(h, w)
            self._present_gl(canvas, v)
            return
        surf = pygame.image.frombuffer(pixels, (w, h), "P")
        pal = bytes(v.palette)
        if pal != getattr(self, "_pal_key", None):
            self._pal_key = pal
            self._pal = [(min(255, pal[i] * 4 + (pal[i] >> 4)), min(255, pal[i + 1] * 4 + (pal[i + 1] >> 4)),
                          min(255, pal[i + 2] * 4 + (pal[i + 2] >> 4))) for i in range(0, 768, 3)]
        surf.set_palette(self._pal)
        if self.rs > 1 and self.cw != 640 and v.vesa_mode is not None:
            surf = self._hi_canvas(surf, canvas)
        if self._overlay_wanted(v):
            surf = surf.convert()
            self._draw_story(surf)
        r = self._view_rect(w, h)
        w, h = surf.get_size()
        if (w, h) == r.size:
            self.screen.blit(surf, r.topleft)       # GPU mode: 640x480 straight through
        else:
            self.screen.blit(pygame.transform.scale(surf, r.size), r.topleft)
        pygame.display.flip()

    # ------------------------------------------------------------ our options (config screen)
    # Drawn in the Preferences tab's grey area (the game's window size / rendering quality
    # options are forced and blanked there), clicked like the game's own buttons, saved in
    # run/settings.json. Resolution, textures and scaling apply at once; widescreen at the
    # next start (it decides the window and the renderer setup).
    OPTIONS = (("gpu_scale", "Resolution", ((2, "2x"), (3, "3x"), (4, "4x"))),
               ("gpu_filter", "Textures", ((True, "Filtered"), (False, "Sharp"))),
               ("smooth", "Scaling", ((True, "Smooth"), (False, "Sharp"))),
               ("widescreen", "Widescreen", ((True, "On"), (False, "Off"))),
               ("dynamic_move", "Dynamic movement mode", ((True, "On"), (False, "Off"))))
    OPT_Y0, OPT_DY = 198, 29           # first row, row spacing (game pixels)

    def _settings_dir(self):
        return os.environ.get("PANDORA_RUN") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run")

    def _option_value(self, key):
        g = getattr(self.ws, "gpu", None) if self.ws is not None else None
        if key == "gpu_scale":
            return g.S if g is not None else None
        if key == "gpu_filter":
            return g.r.filtered if g is not None else None
        if key == "smooth":
            return self.smooth_filter
        if key == "dynamic_move":
            return self.dynamic_move
        if key == "widescreen":
            import gamepath
            return gamepath.load_settings(self._settings_dir()).get(
                "widescreen", bool(self.ws is not None and self.ws.enabled))
        return None

    def _option_rects(self):
        """[(key, value, label, (x0, y0, x1, y1) in game screen pixels)] for the buttons."""
        out = []
        for i, (key, _title, choices) in enumerate(self.OPTIONS):
            y = self.OPT_Y0 + self.OPT_DY * i
            for j, (val, lab) in enumerate(choices):
                x = (450 if key == "dynamic_move" else 392) + 58 * j   # a longer title
                out.append((key, val, lab, (x, y, x + 52, y + 22)))
        return out

    def _options_key(self):
        if self.ws is None or not (self.ws.prefs_shown or self.ws.video_tab_shown):
            return None
        return (self.ws.prefs_shown, self.ws.video_tab_shown,
                tuple(self._option_value(k) for k, _, _ in self.OPTIONS),
                self.ws.enabled, getattr(self, "_options_note", ""))

    def _overlay_wanted(self, v):
        if v.vesa_mode is None:
            return False
        return self.story_on or self._options_key() is not None

    def _option_click(self, gx, gy):
        import gamepath
        from widescreen import REDRAW
        for key, val, _lab, (x0, y0, x1, y1) in self._option_rects():
            if not (x0 <= gx < x1 and y0 <= gy < y1):
                continue
            g = getattr(self.ws, "gpu", None)
            if key in ("gpu_scale", "gpu_filter") and g is None:
                self._options_note = "The GPU renderer is off (started with --gpu 0)."
                return
            if key == "gpu_scale":
                g.S = val
                self.ws.big = None                 # until the next frame at the new scale
            elif key == "gpu_filter":
                g.r.filtered = val
            elif key == "smooth":
                self.smooth_filter = val
            elif key == "dynamic_move":
                self.dynamic_move = val
                if not val:
                    self._dynamic_cancel()
                self._caption()
            elif key == "widescreen":
                self._options_note = ("Widescreen changes at the next start."
                                      if val != self.ws.enabled else "")
            st = gamepath.load_settings(self._settings_dir())
            st[key] = val
            gamepath.save_settings(self._settings_dir(), st)
            if key in ("gpu_scale", "gpu_filter"):
                g.last_render = 0.0
                self.m.w8(REDRAW, self.m.r8(REDRAW) | 8)     # the game draws its view again
            self._last_key = None
            return

    def _draw_options(self, surf, k):
        """Our options in the Preferences grey area, or a note on the VIDEO tab."""
        ws = self.ws
        to_canvas = lambda gx, gy: ws.game_to_canvas(gx, gy)
        if getattr(self, "_opt_font_k", None) != k:
            self._opt_title = pygame.font.SysFont("arial", 11 * k, bold=True)
            self._opt_font = pygame.font.SysFont("arial", 10 * k, bold=True)
            self._opt_font_k = k
        ft, fo = self._opt_title, self._opt_font
        grey, light, hi = (150, 150, 150), (210, 210, 210), (250, 215, 90)
        if ws.video_tab_shown:
            cx, cy = to_canvas(121, 250)
            for i, t in enumerate(("Resolution, textures,", "scaling and widescreen:", "PREFERENCES tab")):
                img = fo.render(t, True, light if i < 2 else hi)
                surf.blit(img, (cx * k - img.get_width() // 2, (cy + 16 * i) * k))
            return
        cx, cy = to_canvas(434, 176)
        img = ft.render("DISPLAY (this wrapper)", True, light)
        surf.blit(img, (cx * k - img.get_width() // 2, cy * k))
        for i, (key, title, _choices) in enumerate(self.OPTIONS):
            tx, ty = to_canvas(312, self.OPT_Y0 + 4 + self.OPT_DY * i)
            surf.blit(fo.render(title + ":", True, light), (tx * k, ty * k))
        for key, val, lab, (x0, y0, x1, y1) in self._option_rects():
            sel = self._option_value(key) == val
            (cx0, cy0), (cx1, cy1) = to_canvas(x0, y0), to_canvas(x1, y1)
            box = pygame.Rect(cx0 * k, cy0 * k, (cx1 - cx0) * k, (cy1 - cy0) * k)
            bg = pygame.Surface(box.size, pygame.SRCALPHA)
            bg.fill((60, 60, 60, 230) if sel else (25, 25, 25, 200))
            surf.blit(bg, box.topleft)
            pygame.draw.rect(surf, hi if sel else grey, box, max(1, k))
            img = fo.render(lab, True, hi if sel else grey)
            surf.blit(img, (box.centerx - img.get_width() // 2, box.centery - img.get_height() // 2))
        note = getattr(self, "_options_note", "")
        if note:
            nx, ny = to_canvas(312, 340)
            surf.blit(fo.render(note, True, hi), (nx * k, ny * k))

    def _present_gl(self, canvas, v):
        if self.ws is not None and self.cw != 640:
            self.rs = self.ws.OS                    # the options can change the GPU scale
        S = self.rs if (self.rs > 1 and self.cw != 640 and v.vesa_mode is not None) else 1
        pane = None
        if S > 1:
            info = self.ws.hi_pane(canvas)
            if info is not None:
                px, py, pw, ph, _over = info
                pane = dict(rect=(px, py, pw, ph), frame1x=self.ws.pane_reference(canvas),
                            big=self.ws.big, S=S)
                if os.environ.get("PANDORA_CURSOR_WATCH"):
                    self._cursor_watch(canvas, pane)
        H, W = canvas.shape
        out = (W * S, H * S)
        story = key = None
        if self._overlay_wanted(v):
            key = (repr(self.story.state()) if self.story_on else None,
                   repr(self.story.menu()) if self.story_on else None, out, self.cw,
                   self.ws.layout() if self.ws is not None else None, self._options_key())
            if key != getattr(self, "_story_key", None) or getattr(self, "_story_surf", None) is None:
                surf = pygame.Surface(out, pygame.SRCALPHA)
                surf.fill((0, 0, 0, 0))
                self._draw_story(surf)
                self._story_surf, self._story_key = surf, key
            story = self._story_surf
        aspect = self.cw / 480                        # 4:3 or 16:9, also for 320x200 screens
        with self.gl.ctx:
            self.gl.present(self.window_size(), canvas, bytes(v.palette), pane=pane, story=story,
                            story_key=key, out_scale=S, aspect=aspect, smooth=self.smooth_filter)
        pygame.display.flip()
        if getattr(self, "_cw_pending", None):
            pygame.image.save(self.snapshot(), self._cw_pending)
            self._cw_pending = None

    def _cursor_watch(self, canvas, pane):
        """Debug (PANDORA_CURSOR_WATCH=1): log and save a window shot when the overlay taken
        from the game's screen is large or striped (every other row) - the 'broken cursor'."""
        import numpy as np
        px, py, pw, ph = pane["rect"]
        over = canvas[py:py + ph, px:px + pw] != pane["frame1x"]
        n = int(over.sum())
        st = self.__dict__.setdefault("_cw", {"shots": 0, "frames": 0, "last": 0.0, "max": 0})
        st["frames"] += 1
        st["max"] = max(st["max"], n)
        spr = self.ws.cursor_sprite()
        st["spr"] = st.get("spr", 0) + (spr is not None)
        if spr is not None and not spr[2].any() and self.m.r8(self.INTERACTIVE_FLAG):
            st["empty"] = st.get("empty", 0) + 1
            if st["empty"] <= 10:
                self.m.log(f"[cursorwatch] interactive but no sprite pixels: rect "
                           f"{self.m.r16(0x2E7B4E)}x{self.m.r16(0x2E7B64)} at {self.m.r16(0x2E7B6A)},{self.m.r16(0x2E7B68)} "
                           f"cursor {self.m.r16(0x2C0167)},{self.m.r16(0x2C0169)} hide {self.m.r8(0x2C015F)}")
        if spr is None and n and self.m.r8(self.INTERACTIVE_FLAG):
            st["fb"] = st.get("fb", 0) + 1
            if st["fb"] <= 5:
                self.m.log(f"[cursorwatch] fallback with overlay {n} px in interactive mode: "
                           f"w={self.m.r16(0x2E7B4E)} h={self.m.r16(0x2E7B64)}")
        now0 = time.perf_counter()
        if now0 - st.get("sum_t", 0.0) > 5.0:
            st["sum_t"] = now0
            self.m.log(f"[cursorwatch] {st['frames']} frames, sprite from game buffers in {st['spr']}, "
                       f"max overlay {st['max']} px, sprite now "
                       f"{None if spr is None else (spr[0], spr[1].shape, int(spr[2].sum()))}")
            st.update(frames=0, spr=0, max=0)
        if n < 200:
            return
        rows = over.sum(axis=1)
        ys = np.nonzero(rows)[0]
        y0, y1 = ys.min(), ys.max() + 1
        r = rows[y0:y1]
        even, odd = int(r[0::2].sum()), int(r[1::2].sum())
        striped = min(even, odd) < 0.35 * max(even, odd) and (y1 - y0) >= 8
        xs = np.nonzero(over.sum(axis=0))[0]
        now = time.perf_counter()
        if (striped or n > 1500) and now - st["last"] > 2.0 and st["shots"] < 40:
            st["last"] = now
            st["shots"] += 1
            name = os.path.join(os.environ.get("PANDORA_CURSOR_WATCH_DIR", "."), f"cw_{st['shots']:02d}.png")
            self.m.log(f"[cursorwatch] {'STRIPED' if striped else 'LARGE'} overlay {n} px, box x {xs.min()}-{xs.max()} "
                       f"y {y0}-{y1 - 1}, even/odd rows {even}/{odd}, cursor_canvas={self.ws.cursor_canvas}, "
                       f"interactive={self.m.r8(self.INTERACTIVE_FLAG)} -> {name}")
            self._cw_pending = name

    def snapshot(self):
        """What the window shows (composed frame, before letterboxing) as a pygame surface."""
        if self.gl is not None:
            with self.gl.ctx:
                return self.gl.snapshot()
        return pygame.display.get_surface()

    def _hi_canvas(self, surf, canvas):
        """Render scale > 1: the UI canvas scaled up, the full-resolution 3D frame in the
        pane, and the game's overlays (cursor, text) on top with their own pixels."""
        import numpy as np
        S = self.rs
        hi = pygame.transform.scale(surf, (surf.get_width() * S, surf.get_height() * S)).convert()
        info = self.ws.hi_pane(canvas)
        if info is None:
            return hi
        px, py, pw, ph, over = info
        big = self.ws.big
        if big.ndim == 3:                    # the GPU renderer's filtered colour image
            bs = pygame.image.frombuffer(big.tobytes(), (big.shape[1], big.shape[0]), "RGB")
        else:
            bs = pygame.image.frombuffer(big.tobytes(), (big.shape[1], big.shape[0]), "P")
            bs.set_palette(self._pal)
        hi.blit(bs, (px * S, py * S))
        ys, xs = np.nonzero(over)
        if len(ys):
            y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
            reg = canvas[py + y0:py + y1, px + x0:px + x1]
            if not hasattr(self, "_pal_np") or self._pal_np_key is not self._pal:
                self._pal_np = np.array(self._pal, dtype=np.uint8)
                self._pal_np_key = self._pal
            rgb = self._pal_np[reg]
            a = over[y0:y1, x0:x1].astype(np.uint8) * 255
            o = pygame.Surface((x1 - x0, y1 - y0), pygame.SRCALPHA)
            pygame.surfarray.pixels3d(o)[:] = rgb.transpose(1, 0, 2)
            pygame.surfarray.pixels_alpha(o)[:] = a.T
            hi.blit(pygame.transform.scale(o, ((x1 - x0) * S, (y1 - y0) * S)), ((px + x0) * S, (py + y0) * S))
        return hi

    def _draw_story(self, surf):
        """Good guy points / path tally top right; path and points badges on dialogue options."""
        k = surf.get_width() // (self.cw if self.cw else 640) or 1   # canvas scale
        if getattr(self, "_font_k", None) != k:
            pygame.font.init()
            self._font = pygame.font.SysFont("arial", 12 * k, bold=True)        # dialogue badges
            self._font_small = pygame.font.SysFont("arial", 9 * k, bold=True)   # path tally
            self._font_k = k
        if self._options_key() is not None:
            self._draw_options(surf, k)
        if not self.story_on:
            return
        f = self._font
        fs = self._font_small
        st = self.story.state()
        lines = [(f"Good guy points: {st['points']}", (120, 230, 120)),
                 (f"Path A:{st['A']}, C:{st['C']} (Current {st['path']})", (255, 210, 90))]
        wmax = max(fs.size(t)[0] for t, _ in lines)
        lh = 11 * k
        # top right corner of the 3D view (the right column has the game's own text)
        right, top = surf.get_width() - 4 * k, 2 * k
        geom = self.ws.layout() if (self.ws is not None and self.cw != 640) else None
        if geom is not None:
            w, h, x, y = geom
            px = 12 if geom == (428, 324, 12, 12) else x
            right, top = (px + w + (self.cw - 640)) * k - 4 * k, y * k + 3 * k
        x0 = right - wmax - 4 * k
        box = pygame.Surface((wmax + 8 * k, lh * len(lines) + 4 * k), pygame.SRCALPHA)
        box.fill((0, 0, 0, 150))
        surf.blit(box, (x0 - 4 * k, top))
        for i, (t, col) in enumerate(lines):
            surf.blit(fs.render(t, True, col), (x0, top + 2 * k + lh * i))
        colors = {"a": (90, 200, 255), "b": (230, 230, 230), "c": (255, 110, 110)}
        for slot, gx, gy, letters, pts, summary, later, hint in self.story.menu():
            parts = []
            for ch in letters:
                if ch in colors:
                    parts.append((ch.upper(), colors[ch]))
                elif ch == "*" and not hint:
                    parts.append(("?", (200, 200, 120)))
            if pts:
                parts.append((f"+{pts}", (120, 230, 120)))
            if hint:                            # what the conditional effect depends on
                parts.append((f"if: {hint}", (200, 200, 120)))
            bf, dy = f, 0                       # badge font (direct effects: the normal one)
            if not parts:
                bf, dy = fs, 2 * k              # compact: the answer text may run long
                if later:      # this answer does nothing itself; answers further down its branch can
                    parts.append(("→", (170, 170, 170)))
                    for ch in later.split("+")[0]:
                        if ch in colors:
                            parts.append((ch.upper(), tuple(int(v * 0.8) for v in colors[ch])))
                    if "+" in later:
                        parts.append(("+" + later.split("+")[1], (100, 190, 100)))
                else:
                    parts.append(("—", (190, 190, 190)))     # nothing down this branch
            x, y = (630, gy) if self.cw == 640 else self.ws.game_to_canvas(630, gy)
            x, y = x * k, y * k
            width = sum(bf.size(t)[0] + 3 * k for t, _ in parts) + 4 * k
            bg = pygame.Surface((width, 15 * k), pygame.SRCALPHA)
            bg.fill((0, 0, 0, 200))
            surf.blit(bg, (x - width, y - k))
            cx = x - width + 3 * k
            for t, col in parts:
                surf.blit(bf.render(t, True, col), (cx, y - k + dy))
                cx += bf.size(t)[0] + 3 * k

    def close(self):
        pygame.quit()
