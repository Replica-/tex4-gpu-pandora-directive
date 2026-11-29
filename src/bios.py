"""BIOS, video, mouse, timer and port stubs.

Enough to get the program through hardware detection. Video output is tracked
(mode, palette, banked VESA window) but not displayed yet.
"""
import struct
import time
from machine import Machine, StopEmulation

VRAM_SIZE = 0x200000  # 2 MiB of emulated video memory
VESA_MODES = {
    0x100: (640, 400),
    0x101: (640, 480),
    0x103: (800, 600),
}


class Video:
    def __init__(self, m: Machine, log):
        self.m, self.log = m, log
        self.mode = 0x03
        self.vesa_mode = None
        self.width, self.height = 80, 25
        self.vram = bytearray(VRAM_SIZE)
        self.bank = 0
        self.palette = bytearray(768)
        self.dac_write = 0
        self.dac_read = 0
        self.retrace_toggle = 0
        self.frames = 0
        self.bank_switches = 0
        self.svga_snapshot = None
        self.svga_frames = 0

    # banked window at 0xA0000 for VESA modes
    def switch_bank(self, bank):
        if bank == self.bank:
            return
        self.bank_switches += 1
        m = self.m
        off = self.bank * 0x10000
        self.vram[off:off + 0x10000] = m.read(0xA0000, 0x10000)
        if bank < self.bank and self.vesa_mode is not None:
            # The 3D blit walks the banks upwards; going back down means the previous
            # frame is complete. Keep a copy so the window never shows half a frame.
            self.svga_snapshot = bytes(self.vram[:self.width * self.height])
            self.svga_frames += 1
            self.svga_snap_time = m.clock()
        self.bank = bank
        off = bank * 0x10000
        m.write(0xA0000, self.vram[off:off + 0x10000])

    def frame_rgb(self) -> tuple[int, int, bytes]:
        """Current screen as packed RGB (8-bit indexed modes only)."""
        off = self.bank * 0x10000
        self.vram[off:off + 0x10000] = self.m.read(0xA0000, 0x10000)
        if self.vesa_mode is not None:
            w, h = self.width, self.height
            pixels = self.vram[:w * h]
        elif self.mode == 0x13:
            w, h = 320, 200
            pixels = self.m.read(0xA0000, w * h)
        else:
            return 0, 0, b""
        pal = bytes(min(255, c * 4 + (c >> 4)) for c in self.palette)
        lut = [pal[i * 3:i * 3 + 3] for i in range(256)]
        return w, h, b"".join(lut[p] for p in pixels)

    def save_png(self, path) -> bool:
        w, h, rgb = self.frame_rgb()
        if not w:
            return False
        import zlib
        raw = b"".join(b"\0" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
        def chunk(t, d):
            c = struct.pack(">I", len(d)) + t + d
            return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        png += chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
        with open(path, "wb") as f:
            f.write(png)
        return True

    def set_mode(self, mode, vesa=False):
        self.log(f"[video] set {'VESA ' if vesa else ''}mode 0x{mode:X}")
        self.frames += 1
        if vesa:
            self.vesa_mode = mode & 0x1FF
            self.width, self.height = VESA_MODES.get(self.vesa_mode, (640, 480))
        else:
            self.vesa_mode = None
            self.mode = mode & 0x7F
            self.width, self.height = (320, 200) if self.mode == 0x13 else (80, 25)
        self.bank = 0
        self.frame_snapshot = None     # stale 3D frame must not outlive a mode change
        self.svga_snapshot = None
        if not (mode & 0x8000):
            self.m.write(0xA0000, bytes(0x10000))
        # A real mouse driver resets its range on a mode change: 640x200 virtual
        # coordinates in mode 13h, the mode's pixel size in VESA modes.
        mouse = getattr(self.m, "mouse", None)
        if mouse is not None:
            mx, my = (self.width, self.height) if vesa else ((640, 200) if self.mode == 0x13 else (640, 200))
            mouse.update(minx=0, maxx=mx - 1, miny=0, maxy=my - 1)
            mouse["move"](0, 0)


def install(m: Machine, dpmi, log):
    v = Video(m, log)
    m.video = v
    t0 = time.time()

    # BIOS data area
    m.w16(0x410, 0x0021)     # equipment: FPU-less colour, 80x25
    m.w16(0x413, 640)
    m.w8(0x449, 0x03)
    m.w16(0x44A, 80)
    m.w16(0x463, 0x3D4)
    m.w8(0x484, 24)

    def ticks():
        return int(m.clock() * 18.2065)

    # ------------------------------------------------------------ INT 10h video
    def int10(m, regs=None):
        r = regs
        ax = (r["eax"] if r else m.reg("eax")) & 0xFFFF
        ah = ax >> 8
        def get(n): return (r[n] if r else m.reg(n))
        def put(n, val):
            if r is not None:
                r[n] = (r[n] & 0xFFFF0000) | (val & 0xFFFF)
            else:
                m.set16(n[1:], val)
        if ah == 0x00:
            v.set_mode(ax & 0xFF)
        elif ah == 0x0F:
            put("eax", (80 << 8) | v.mode); put("ebx", get("ebx") & 0x00FF)
        elif ah == 0x10 and (ax & 0xFF) in (0x12, 0x17):
            first, count = get("ebx") & 0xFFFF, get("ecx") & 0xFFFF
            if r is not None:
                table = (r["es"] << 4) + (r["edx"] & 0xFFFF)
            else:
                table = m.lin(m.reg("es"), m.reg("edx"))
            n = min(count, 256 - first) * 3
            if (ax & 0xFF) == 0x12:
                v.palette[first * 3:first * 3 + n] = bytes(b & 0x3F for b in m.read(table, n))
            else:
                m.write(table, v.palette[first * 3:first * 3 + n])
        elif ah == 0x10 and (ax & 0xFF) == 0x10:
            i = get("ebx") & 0xFF
            v.palette[i * 3:i * 3 + 3] = bytes([(get("edx") >> 8) & 0x3F, (get("ecx") >> 8) & 0x3F, get("ecx") & 0x3F])
        elif ah == 0x10:
            pass  # attribute-controller functions: ignore
        elif ah == 0x1A:
            put("eax", 0x001A); put("ebx", 0x0008)   # VGA colour
        elif ah == 0x12:
            put("ebx", 0x0003); put("ecx", 0x0009)   # EGA/VGA info
        elif ah == 0x11 or ah == 0x01 or ah == 0x02 or ah == 0x03 or ah == 0x06 or ah == 0x09 or ah == 0x0E:
            pass  # text/cursor functions: ignore
        elif ah == 0x4F:
            vesa(m, ax & 0xFF, r, get, put)
        else:
            raise StopEmulation(f"INT 10h AX=0x{ax:04X} not implemented")

    def vesa(m, fn, r, get, put):
        if r is None:
            # Protected-mode INT 10h (DOS/4GW passes it through): use live registers,
            # with ES:EDI as a protected-mode pointer.
            pm = {k: m.reg(k) for k in ("eax", "ebx", "ecx", "edx", "edi")}
            pm["es"] = 0
            buf_lin = m.lin(m.reg("es"), m.reg("edi"))
            vesa_impl(m, fn, pm, buf_lin)
            for k in ("eax", "ebx", "ecx", "edx"):
                m.set(**{k: pm[k]})
            return
        vesa_impl(m, fn, r, (r["es"] << 4) + (r["edi"] & 0xFFFF))

    def vesa_impl(m, fn, r, buf):
        def put(n, val):
            r[n] = (r[n] & 0xFFFF0000) | (val & 0xFFFF)
        if fn == 0x00:  # controller info
            info = bytearray(256)
            info[0:4] = b"VESA"
            struct.pack_into("<HIIHH", info, 4, 0x0102, 0, 0, 0, VRAM_SIZE // 0x10000)
            # OEM string and mode list in the reserved area of the same buffer
            oem_off, list_off = 0x100 - 0x40, 0x100 - 0x20
            info[oem_off:oem_off + 8] = b"PANDORA\0"
            struct.pack_into("<I", info, 6, (r["es"] << 16) | ((r["edi"] + oem_off) & 0xFFFF))
            modes = list(VESA_MODES) + [0xFFFF]
            struct.pack_into(f"<{len(modes)}H", info, list_off, *modes)
            struct.pack_into("<I", info, 14, (r["es"] << 16) | ((r["edi"] + list_off) & 0xFFFF))
            m.write(buf, info)
            put("eax", 0x004F)
        elif fn == 0x01:  # mode info
            mode = r["ecx"] & 0x1FF
            if mode not in VESA_MODES:
                put("eax", 0x014F); return
            w, h = VESA_MODES[mode]
            mi = bytearray(256)
            struct.pack_into("<HBBHHHHIH", mi, 0, 0x009B, 0x07, 0x00, 64, 64, 0xA000, 0, 0, w)
            struct.pack_into("<HHBBBBBBB", mi, 0x12, w, h, 8, 16, 1, 8, 1, 4, 0)
            m.write(buf, mi)
            log(f"[video] VESA mode info 0x{mode:X} {w}x{h}")
            put("eax", 0x004F)
        elif fn == 0x02:
            v.set_mode(r["ebx"] & 0xFFFF, vesa=True); put("eax", 0x004F)
        elif fn == 0x03:
            put("ebx", v.vesa_mode or v.mode); put("eax", 0x004F)
        elif fn == 0x05:
            if (r["ebx"] & 0xFF00) == 0:
                v.switch_bank(r["edx"] & 0xFFFF)
            else:
                put("edx", v.bank)
            put("eax", 0x004F)
        elif fn == 0x06:  # scan line length
            put("ebx", v.width); put("ecx", v.width); put("edx", VRAM_SIZE // v.width); put("eax", 0x004F)
        elif fn == 0x07:
            put("eax", 0x004F)
        else:
            raise StopEmulation(f"VESA function 4F{fn:02X} not implemented")

    m.int_handlers[0x10] = lambda m: int10(m)
    dpmi.realmode_int[0x10] = int10

    # ------------------------------------------------------------ INT 16h keyboard
    def int16(m):
        ah = (m.reg("eax") >> 8) & 0xFF
        if ah in (0x01, 0x11):
            m.set(eflags=m.reg("eflags") | 0x40)   # ZF=1: no key
        elif ah in (0x00, 0x10):
            raise StopEmulation("program is waiting for a key (INT 16h) - no input yet")
        elif ah in (0x02, 0x12):
            m.set8l("a", 0)
        else:
            raise StopEmulation(f"INT 16h AH=0x{ah:02X} not implemented")
    m.int_handlers[0x16] = int16

    # ------------------------------------------------------------ INT 1Ah time
    def int1a(m, regs=None):
        t = ticks()
        if regs is not None:
            regs["ecx"] = t >> 16; regs["edx"] = t & 0xFFFF; regs["eax"] &= 0xFFFFFF00
            return
        m.set16("cx", t >> 16); m.set16("dx", t); m.set8l("a", 0)
    m.int_handlers[0x1A] = lambda m: int1a(m)
    dpmi.realmode_int[0x1A] = int1a

    # ------------------------------------------------------------ INT 33h mouse
    mouse = {"x": 320, "y": 240, "buttons": 0, "shown": False, "mx": 0, "my": 0,
             "minx": 0, "maxx": 639, "miny": 0, "maxy": 479, "presses": [0, 0, 0], "calls": {}}

    def move_mouse(dx, dy):
        """Relative motion in game pixels, as a real mouse driver would see it."""
        mouse["mx"] += dx
        mouse["my"] += dy * 2          # default 16 mickeys per 8 pixels vertically
        mouse["fx"] = min(max(mouse.get("fx", mouse["x"]) + dx, mouse["minx"]), mouse["maxx"])
        mouse["fy"] = min(max(mouse.get("fy", mouse["y"]) + dy, mouse["miny"]), mouse["maxy"])
        mouse["x"], mouse["y"] = int(mouse["fx"]), int(mouse["fy"])
    mouse["move"] = move_mouse
    m.mouse = mouse

    def int33(m, regs=None):
        ax = (regs["eax"] if regs else m.reg("eax")) & 0xFFFF
        def put(n, val):
            if regs is not None:
                regs[n] = (regs[n] & 0xFFFF0000) | (val & 0xFFFF)
            else:
                m.set16(n[1:], val)
        def get_reg(n):
            v = (regs[n] if regs else m.reg(n)) & 0xFFFF
            return v - 0x10000 if v & 0x8000 else v
        mouse["calls"][ax] = mouse["calls"].get(ax, 0) + 1
        if ax == 0x0000:
            put("eax", 0xFFFF); put("ebx", 3)
        elif ax == 0x0004:   # set position
            mouse["x"] = mouse["fx"] = get_reg("ecx"); mouse["y"] = mouse["fy"] = get_reg("edx")
        elif ax == 0x0007:   # horizontal range
            a, b = sorted((get_reg("ecx"), get_reg("edx"))); mouse["minx"], mouse["maxx"] = a, b
            move_mouse(0, 0)
        elif ax == 0x0008:   # vertical range
            a, b = sorted((get_reg("ecx"), get_reg("edx"))); mouse["miny"], mouse["maxy"] = a, b
            move_mouse(0, 0)
        elif ax in (0x0001, 0x0002, 0x000F, 0x001A, 0x001D, 0x0010, 0x0013):
            pass
        elif ax == 0x0003:
            put("ebx", mouse["buttons"]); put("ecx", mouse["x"]); put("edx", mouse["y"])
        elif ax == 0x000B:   # motion counters since last call (mickeys), smoothed
            # Window input and the game's 60 Hz polls are not in step, so raw counts
            # arrive lumpy (2x, then 0). Hand out half of what is pending each poll
            # (everything once it is small) so turning advances in even steps.
            out = []
            for k in ("mx", "my"):
                pend = mouse.get(k, 0)
                give = pend if abs(pend) <= 2 or not mouse.get("smooth", True) else pend * 0.5
                give = int(round(give))
                mouse[k] = pend - give
                out.append(give)
            put("ecx", out[0]); put("edx", out[1])
        elif ax == 0x0005:   # button press info: BX = button
            b = (regs["ebx"] if regs else m.reg("ebx")) & 0xFFFF
            presses = mouse.setdefault("presses", [0, 0, 0])
            n = presses[b] if b < 3 else 0
            if b < 3:
                presses[b] = 0
            put("eax", mouse["buttons"]); put("ebx", n); put("ecx", mouse["x"]); put("edx", mouse["y"])
        elif ax == 0x0006:   # button release info
            put("eax", mouse["buttons"]); put("ebx", 0); put("ecx", mouse["x"]); put("edx", mouse["y"])
        elif ax == 0x0015:   # state buffer size
            put("ebx", 0x100)
        elif ax in (0x0016, 0x0017):   # save / restore driver state: nothing to save
            pass
        elif ax == 0x000C or ax == 0x0014:
            log(f"[mouse] event handler set (AX=0x{ax:04X}), not called yet")
        elif ax == 0x0021:
            put("eax", 0xFFFF); put("ebx", 3)
        elif ax == 0x0024:
            put("ebx", 0x0626); put("ecx", 0x0400)
        else:
            raise StopEmulation(f"INT 33h AX=0x{ax:04X} not implemented")
    m.int_handlers[0x33] = lambda m: int33(m)
    dpmi.realmode_int[0x33] = int33

    # ------------------------------------------------------------ INT 2Fh multiplex
    def int2f(m, regs=None):
        ax = (regs["eax"] if regs else m.reg("eax")) & 0xFFFF
        log(f"[int2f] AX=0x{ax:04X}")
        def put(n, val):
            if regs is not None:
                regs[n] = (regs[n] & 0xFFFF0000) | (val & 0xFFFF)
            else:
                m.set16(n[1:], val)
        if ax == 0x1500:   # MSCDEX install check: report one CD drive, D:
            put("ebx", 1); put("ecx", 3)
        elif ax == 0x150B:  # drive check: CX = drive
            cx = (regs["ecx"] if regs else m.reg("ecx")) & 0xFFFF
            put("eax", 0x5AD8 if cx == 3 else 0); put("ebx", 0xADAD)
        elif ax == 0x150C:  # MSCDEX version 2.21
            put("ebx", 0x0215)
        elif ax == 0x150D:  # drive letters into ES:BX
            if regs is None:
                raise StopEmulation("protected-mode MSCDEX 150Dh not implemented")
            m.w8((regs["es"] << 4) + (regs["ebx"] & 0xFFFF), 3)
        elif ax in (0x1687, 0x1600, 0x4300, 0x1686, 0x4680):
            pass   # AX unchanged: no DPMI host / Windows / XMS / Windows shell
        else:
            raise StopEmulation(f"INT 2Fh AX=0x{ax:04X} not implemented")
    m.int_handlers[0x2F] = lambda m: int2f(m)
    dpmi.realmode_int[0x2F] = int2f

    # ------------------------------------------------------------ ports
    def p3da(m, size):
        v.retrace_toggle ^= 0x09
        return v.retrace_toggle
    m.port_in[0x3DA] = p3da

    def p3c8(m, size, val): v.dac_write = (val & 0xFF) * 3
    def p3c7(m, size, val): v.dac_read = (val & 0xFF) * 3
    def p3c9_out(m, size, val):
        v.palette[v.dac_write % 768] = val & 0x3F; v.dac_write += 1
    def p3c9_in(m, size):
        val = v.palette[v.dac_read % 768]; v.dac_read += 1; return val
    m.port_out[0x3C8] = p3c8
    m.port_out[0x3C7] = p3c7
    m.port_out[0x3C9] = p3c9_out
    m.port_in[0x3C9] = p3c9_in

    pic = {"20": 0, "21": 0xB8, "a0": 0, "a1": 0xFF}
    m.port_out[0x20] = lambda m, s, val: None
    m.port_out[0xA0] = lambda m, s, val: None
    m.port_in[0x21] = lambda m, s: pic["21"]
    m.port_out[0x21] = lambda m, s, val: pic.__setitem__("21", val & 0xFF)
    m.port_in[0xA1] = lambda m, s: pic["a1"]
    m.port_out[0xA1] = lambda m, s, val: pic.__setitem__("a1", val & 0xFF)

    pit = {"reload": 0x10000, "latch": None, "lowbyte": True, "ctrl": 0}
    m.pit = pit
    def pit_ctrl(m, s, val):
        pit["ctrl"] = val
        if (val & 0x30) == 0:  # latch
            elapsed = m.clock() * 1193182
            pit["latch"] = int(pit["reload"] - (elapsed % pit["reload"])) & 0xFFFF
        pit["lowbyte"] = True
    def pit0_out(m, s, val):
        if pit["lowbyte"]:
            pit["pending"] = val & 0xFF; pit["lowbyte"] = False
        else:
            r = pit["pending"] | ((val & 0xFF) << 8)
            pit["reload"] = r or 0x10000; pit["lowbyte"] = True
            log(f"[pit] channel 0 reload {pit['reload']} ({1193182 / pit['reload']:.1f} Hz)")
    def pit0_in(m, s):
        cnt = pit["latch"]
        if cnt is None:
            cnt = int(pit["reload"] - ((m.clock() * 1193182) % pit["reload"])) & 0xFFFF
        if pit["lowbyte"]:
            pit["lowbyte"] = False; pit["readhi"] = cnt >> 8; return cnt & 0xFF
        pit["lowbyte"] = True; pit["latch"] = None; return pit.get("readhi", 0)
    m.port_out[0x43] = pit_ctrl
    m.port_out[0x40] = pit0_out
    m.port_in[0x40] = pit0_in
    m.port_in[0x61] = lambda m, s: 0x20
    m.port_out[0x61] = lambda m, s, val: None

    # keyboard controller: the window loads a scancode here, then IRQ1 is injected
    kbd = {"data": 0, "full": False}
    m.kbd = kbd
    def p60(m, s):
        if kbd["full"]:
            log(f"[kbd] scancode 0x{kbd['data']:02X} read at EIP 0x{m.reg('eip'):08X} t={m.clock():.2f}")
        kbd["full"] = False
        return kbd["data"]
    m.port_in[0x64] = lambda m, s: 0x14 | (1 if kbd["full"] else 0)
    m.port_in[0x60] = p60

    # Sound Blaster at 0x220: report "no card" (reset never returns 0xAA)
    for p in range(0x220, 0x230):
        m.port_in.setdefault(p, lambda m, s: 0xFF)
        m.port_out.setdefault(p, lambda m, s, val: None)
    for p in (0x388, 0x389, 0x330, 0x331):
        m.port_in.setdefault(p, lambda m, s: 0xFF)
        m.port_out.setdefault(p, lambda m, s, val: None)

    m.ticks = ticks
    return v
