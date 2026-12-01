"""Scripted input steps run after a replay, for testing what controls do.

Script JSON: a list of steps, each lasting `dur` game seconds:
  {"dur": 2, "pos": [dx, dy]}       hold the cursor at centre + (dx, dy) every frame
  {"dur": 2, "motion": [dx, dy]}    move the mouse by (dx, dy) every frame (mickeys + position)
  {"dur": 2, "buttons": 1}          hold mouse buttons (1 left, 2 right, 4 middle) for the step
  {"dur": 0.2, "keys": [0x48]}      press these scancodes at the start, release at the end
  {"shot": "name"}                  save a screenshot (instant step)
Frames are 1/60 game second.
"""
import json
import os


class ProbeScript:
    def __init__(self, path, m, scan_queue, shots_dir, tag):
        with open(path, encoding="utf-8") as f:
            self.steps = json.load(f)
        self.m, self.scan_queue, self.shots_dir, self.tag = m, scan_queue, shots_dir, tag
        self.active = False
        self.i = -1
        self.step_end = 0.0
        self.next_frame = 0.0

    def start(self, slice_index, now):
        self.active = True
        self.m.log("[probe] script start")
        self._begin_next(now)

    def _begin_next(self, now):
        self._end_current()
        self.i += 1
        while self.i < len(self.steps) and "shot" in self.steps[self.i]:
            name = f"{self.tag}_{self.steps[self.i]['shot']}.png"
            self.m.video.save_png(os.path.join(self.shots_dir, name))
            self.i += 1
        if self.i >= len(self.steps):
            return
        st = self.steps[self.i]
        self.step_end = now + st.get("dur", 0)
        self.next_frame = now
        if "pgkey" in st:                # post a real window key event: ["w", "down"|"up"]
            import pygame
            name, how = st["pgkey"]
            key = pygame.key.key_code(name)
            pygame.event.post(pygame.event.Event(pygame.KEYDOWN if how == "down" else pygame.KEYUP,
                                                 key=key, mod=0, unicode="", scancode=0))
            self.m.log(f"[probe] pgkey {name} {how} t={self.m.clock():.2f}")
        if "canvascur" in st:            # put the window's widescreen cursor at canvas (x, y)
            self.m.window.cur = [float(v) for v in st["canvascur"]]
        if "pgmouse" in st:              # post window mouse events: ["down"|"up", button] or ["move", dx, dy]
            import pygame
            k = st["pgmouse"]
            if k[0] == "move":
                pygame.event.post(pygame.event.Event(pygame.MOUSEMOTION, rel=(k[1], k[2]), pos=(0, 0), buttons=(0, 0, 0)))
            else:
                pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN if k[0] == "down" else pygame.MOUSEBUTTONUP,
                                                     button=k[1], pos=(0, 0)))
        if "dump" in st:                 # write [lo, hi) of memory to a file (memory diffing)
            lo, hi = (int(a, 16) for a in st["dump"][:2])
            with open(st["dump"][2], "wb") as f:
                f.write(self.m.read(lo, hi - lo))
        if "peek32" in st:               # log 32-bit values (label=addr strings or addrs)
            out = []
            for a in st["peek32"]:
                lab, _, ad = a.partition("=") if isinstance(a, str) and "=" in a else (a, None, a)
                addr = int(ad, 16) if isinstance(ad, str) else ad
                out.append(f"{lab}={self.m.r32(addr)}")
            self.m.log(f"[peek32] {st.get('note', '')} " + " ".join(out))
        if "drawlist" in st:             # log the sorted draw list of each frame: path
            from unicorn import UC_HOOK_CODE
            m = self.m
            frames = self.dl_frames = []

            def dcb(uc, addr, size, ud):
                from unicorn.x86_const import UC_X86_REG_EDI
                ent = m.r32(0x2D170D)
                poly = uc.reg_read(UC_X86_REG_EDI)
                key = m.r32(ent + 4)
                typ = m.r32(poly + 0x10)
                n = m.r32(poly + 0x14)
                vp = m.r32(poly + 0x18)
                xs = [m.r32(vp + 20 * i) for i in range(min(n, 16))] if vp else []
                xs = [x - (1 << 32) if x & 0x80000000 else x for x in xs]
                if not frames or m.r32(0x2D16C5) == m.r32(0x2F630C):
                    frames.append([])
                frames[-1].append((poly, typ, key - (1 << 32) if key & 0x80000000 else key,
                                   (min(xs) >> 12) if xs else None, (max(xs) >> 12) if xs else None, n))
            for at in (m.obj_load[1] + 0x5A8F3, m.obj_load[1] + 0x5A9A4):
                m.mu.hook_add(UC_HOOK_CODE, dcb, None, at, at)
                m.mu.ctl_remove_cache(at & ~0xFFF, (at + 0x1000) & ~0xFFF)

            def dumpd(path=st["drawlist"], frames=frames):
                with open(path, "w") as f:
                    for k, fr in enumerate(frames):
                        f.write(f"frame {k}\n")
                        for e in fr:
                            f.write("  poly=%08X type=%d key=%d x=%s..%s n=%d\n" % e)
            import atexit
            atexit.register(dumpd)
        if "watchseq" in st:             # ordered writers into [lo, hi): eip ranges in sequence
            from unicorn import UC_HOOK_MEM_WRITE
            lo, hi = (int(a, 16) for a in st["watchseq"][:2])
            out = st["watchseq"][2]
            seq = []

            def scb(uc, acc, addr, size, value, ud):
                from unicorn.x86_const import UC_X86_REG_EIP
                if len(seq) < 200000:
                    seq.append((uc.reg_read(UC_X86_REG_EIP), addr, value))
            h = self.m.mu.hook_add(UC_HOOK_MEM_WRITE, scb, None, lo, hi - 1)

            def dumps(path=out, seq=seq):
                with open(path, "w") as f:
                    prev = None
                    for e, a, v in seq:
                        grp = e >> 8
                        if grp != prev:
                            f.write(f"\n{e:08X}:")
                            prev = grp
                        f.write(f" {a - lo}={v}")
            import atexit
            atexit.register(dumps)
        if "watchw" in st:               # log writers into [lo, hi): {eip: [addrs]}
            from unicorn import UC_HOOK_MEM_WRITE
            lo, hi = (int(a, 16) for a in st["watchw"][:2])
            out = st["watchw"][2]
            m = self.m
            import collections
            hits = self.watch_hits = collections.defaultdict(set)

            def wcb(uc, acc, addr, size, value, ud):
                from unicorn.x86_const import UC_X86_REG_EIP
                hits[uc.reg_read(UC_X86_REG_EIP)].add((addr, size, value))
            self.m.mu.hook_add(UC_HOOK_MEM_WRITE, wcb, None, lo, hi - 1)

            def dumpw(path=out, hits=hits):
                with open(path, "w") as f:
                    for e, v in sorted(hits.items()):
                        f.write(f"{e:08X} {len(v)} " + " ".join(f"{a:X}:{s}={x}" for a, s, x in sorted(v)[:12]) + chr(10))
            import atexit
            atexit.register(dumpw)
        if "trace" in st:                # record executed addresses in [lo, hi) for this step
            from unicorn import UC_HOOK_CODE
            lo, hi = (int(a, 16) for a in st["trace"][:2])
            self.trace_hits = {}
            hits = self.trace_hits

            def cb(uc, a, s, ud):
                hits[a] = hits.get(a, 0) + 1
            self.trace_handle = self.m.mu.hook_add(UC_HOOK_CODE, cb, None, lo, hi)
            self.m.mu.ctl_remove_cache(lo & ~0xFFF, (hi + 0xFFF) & ~0xFFF)   # recompile with the hook
            self.trace_out = st["trace"][2]
        if "frames" in st:               # log completed-frame counters (rate = delta / time)
            v = self.m.video
            self.m.log(f"[frames] {st['frames']} t={self.m.clock():.2f} svga={getattr(v, 'svga_frames', 0)} "
                       f"vga={getattr(v, 'frames_3d', 0)} wide={getattr(getattr(self.m, 'widescreen', None), 'copies', 0)}")
        if "saveimg" in st:              # [addr_hex, w, h, path]: 8-bit pixels with the VGA palette
            import pygame
            a, w, h, path = st["saveimg"]
            a = int(a, 16) if isinstance(a, str) else a
            surf = pygame.image.frombuffer(bytes(self.m.read(a, w * h)), (w, h), "P")
            pal = self.m.video.palette
            surf.set_palette([(min(255, pal[i] * 4), min(255, pal[i + 1] * 4), min(255, pal[i + 2] * 4))
                              for i in range(0, 768, 3)])
            pygame.image.save(surf, path)
        if "saveimg_at_blit" in st:      # [addr_hex, w, h, path]: save when the next frame is complete
            from unicorn import UC_HOOK_CODE
            import pygame
            a, w, h, path = st["saveimg_at_blit"][:4]
            skip = st["saveimg_at_blit"][4] if len(st["saveimg_at_blit"]) > 4 else 0
            a = int(a, 16) if isinstance(a, str) else a
            blit = self.m.obj_load[1] + 0x65391          # SVGA blit entry (called per strip)
            m = self.m
            box = {"n": 0}

            def cb(uc, addr, size, ud):
                if "done" in box:
                    return
                box["n"] += 1
                if box["n"] <= skip:
                    return
                box["done"] = True
                surf = pygame.image.frombuffer(bytes(m.read(a, w * h)), (w, h), "P")
                pal = m.video.palette
                surf.set_palette([(min(255, pal[i] * 4), min(255, pal[i + 1] * 4), min(255, pal[i + 2] * 4))
                                  for i in range(0, 768, 3)])
                pygame.image.save(surf, path)
            m.mu.hook_add(UC_HOOK_CODE, cb, None, blit, blit)
            m.mu.ctl_remove_cache(blit & ~0xFFF, (blit + 0x1000) & ~0xFFF)
        if "rowtable" in st:             # rebuild the renderer's y*pitch table: [pitch, rows]
            pitch, rows = st["rowtable"]
            for y in range(rows):
                self.m.w32(0x2D3A8C + 4 * y, y * pitch)
        if "poke32" in st:               # write 32-bit values: {"addr": value}
            for a, v in st["poke32"].items():
                self.m.w32(int(a, 16), v)
        if "orbyte" in st:               # {"addr": mask}: set bits in a byte
            for a, v in st["orbyte"].items():
                self.m.w8(int(a, 16), self.m.r8(int(a, 16)) | v)
        if "peek" in st:                 # log 16-bit values at these addresses
            addrs = [int(a, 16) if isinstance(a, str) else a for a in st["peek"]]
            self.m.log("[peek] " + " ".join(f"{a:X}={self.m.r16(a)}" for a in addrs))
        if "winattr" in st:              # set window attributes: {"dynamic_move": true}
            for k, v in st["winattr"].items():
                setattr(self.m.window, k, v)
        if "mouselog" in st:             # log the driver's mouse state and the window's mode
            mo, win = self.m.mouse, self.m.window
            self.m.log(f"[mouse] {st['mouselog']} x={mo['x']} y={mo['y']} buttons={mo['buttons']} "
                       f"presses={mo['presses']} cursor={self.m.r16(0x2C0167)},{self.m.r16(0x2C0169)} "
                       f"interactive={self.m.r8(0x2C0160)} look={getattr(win, 'look_held', None)} "
                       f"auto={getattr(win, 'auto_moving', None)}/{getattr(win, 'auto_in', None)}")
        if "setcur" in st:               # write the game's own cursor position (pixels)
            self.m.w16(0x2C0167, st["setcur"][0]); self.m.w16(0x2C0169, st["setcur"][1])
        if "setpos" in st:               # absolute cursor position in the driver's range
            mo = self.m.mouse
            mo["x"], mo["y"] = st["setpos"]
            mo["fx"], mo["fy"] = st["setpos"]
        if "buttons" in st:
            self.m.mouse["buttons"] = st["buttons"]
            for bit, idx in ((1, 0), (2, 1), (4, 2)):
                if st["buttons"] & bit:
                    self.m.mouse["presses"][idx] += 1
        for k in st.get("keys", []):
            self.scan_queue.append(k)
        for k in st.get("raw", []):      # sent as-is, no automatic release
            self.scan_queue.append(k)
        if "vips" in st:                 # change the virtual CPU speed from here on
            self.set_vips(st["vips"])
        if st.get("realtime"):           # wall clock + time-based slices from here on
            self.go_realtime()
        if st.get("fast"):               # wall clock + synchronous stop points from here on
            self.go_fast()
        if st.get("wallcount"):          # wall clock + instruction-count slices from here on
            self.go_wallcount()
        if "widescreen" in st:           # switch the widescreen mod on/off from here on
            self.m.widescreen.set_enabled(bool(st["widescreen"]))
        if "wsbig" in st:                # save the full-resolution 3D frame (render scale > 1)
            import pygame
            b = getattr(self.m.widescreen, "big", None)
            if b is not None:
                surf = pygame.image.frombuffer(b.tobytes(), (b.shape[1], b.shape[0]), "P")
                pal = self.m.video.palette
                surf.set_palette([(min(255, pal[i] * 4), min(255, pal[i + 1] * 4), min(255, pal[i + 2] * 4))
                                  for i in range(0, 768, 3)])
                pygame.image.save(surf, st["wsbig"])
        if "wsframe" in st:              # save the last wide frame (8-bit, VGA palette)
            import pygame
            ws = self.m.widescreen
            if ws.frame is not None:
                h, w = ws.frame.shape
                surf = pygame.image.frombuffer(ws.frame.tobytes(), (w, h), "P")
                pal = self.m.video.palette
                surf.set_palette([(min(255, pal[i] * 4), min(255, pal[i + 1] * 4), min(255, pal[i + 2] * 4))
                                  for i in range(0, 768, 3)])
                pygame.image.save(surf, st["wsframe"])
            self.m.log(f"[widescreen] calls={getattr(ws, 'calls', 0)} code={self.m.read(ws.trap_at, 6).hex()} copies={ws.copies} active={ws.active} geom={ws.geom}")
        if "vramdump" in st:             # save the 640x480 screen as palette indices (.npy)
            import numpy as np
            v = self.m.video
            off = v.bank * 0x10000
            v.vram[off:off + 0x10000] = self.m.read(0xA0000, 0x10000)
            np.save(st["vramdump"], np.frombuffer(bytes(v.vram[:640 * 480]), dtype=np.uint8).reshape(480, 640))
        if "winshot" in st:              # save what the window shows (after the next present)
            import pygame
            win = self.m.window
            win.present()
            pygame.image.save(win.snapshot(), st["winshot"])
            if getattr(win, "_story_surf", None) is not None:      # the story overlay layer too
                pygame.image.save(win._story_surf, st["winshot"].replace(".png", "_story.png"))
        if "wscanvas" in st:             # save the composed widescreen canvas
            import pygame, numpy as np
            v = self.m.video
            off = v.bank * 0x10000
            v.vram[off:off + 0x10000] = self.m.read(0xA0000, 0x10000)
            scr = np.frombuffer(bytes(v.vram[:640 * 480]), dtype=np.uint8).reshape(480, 640)
            self.m.log(f"[wscanvas] cursor_canvas={self.m.widescreen.cursor_canvas} game=({self.m.r16(0x2C0167)},{self.m.r16(0x2C0169)}) frame={None if self.m.widescreen.frame is None else self.m.widescreen.frame.shape}")
            c = self.m.widescreen.compose_hi(scr)
            surf = pygame.image.frombuffer(c.tobytes(), (c.shape[1], c.shape[0]), "P")
            pal = v.palette
            surf.set_palette([(min(255, pal[i] * 4), min(255, pal[i + 1] * 4), min(255, pal[i + 2] * 4))
                              for i in range(0, 768, 3)])
            pygame.image.save(surf, st["wscanvas"])
        if "unpatch" in st:              # undo a named binary patch
            import patches
            for obj, off, orig, new in patches.PATCHES[st["unpatch"]]["edits"]:
                addr = self.m.obj_load[obj] + off
                self.m.write_code_safe(addr, orig)
        if "patch" in st:                # apply a named binary patch now
            import patches
            patches.apply(self.m, [st["patch"]], self.m.log)

    def _end_current(self):
        if 0 <= self.i < len(self.steps):
            st = self.steps[self.i]
            if "trace" in st and getattr(self, "trace_handle", None) is not None:
                self.m.mu.hook_del(self.trace_handle)
                self.trace_handle = None
                from capstone import Cs, CS_ARCH_X86, CS_MODE_32
                cs = Cs(CS_ARCH_X86, CS_MODE_32)
                with open(self.trace_out, "w", encoding="utf-8") as f:
                    for a in sorted(self.trace_hits):
                        ins = next(cs.disasm(self.m.read(a, 15), a, 1), None)
                        txt = f"{ins.mnemonic} {ins.op_str}" if ins else "?"
                        f.write(f"{a:08X}  {self.trace_hits[a]:9d}  {txt}\n")
            if "buttons" in st:
                self.m.mouse["buttons"] = 0
            for k in st.get("keys", []):
                self.scan_queue.append(k | 0x80)
            if "pos" in st:
                mo = self.m.mouse
                mo["x"] = mo["fx"] = (mo["minx"] + mo["maxx"]) // 2
                mo["y"] = mo["fy"] = (mo["miny"] + mo["maxy"]) // 2

    def step(self, slice_index, now) -> bool:
        """Advance the script; returns True when finished."""
        if self.i >= len(self.steps):
            return True
        st = self.steps[self.i]
        if now >= self.next_frame:
            self.next_frame += 1 / 60
            mo = self.m.mouse
            if "pos" in st:
                cx = (mo["minx"] + mo["maxx"]) // 2
                cy = (mo["miny"] + mo["maxy"]) // 2
                mo["x"] = mo["fx"] = cx + st["pos"][0]
                mo["y"] = mo["fy"] = cy + st["pos"][1]
            if "motion" in st:
                mo["move"](*st["motion"])
            if "pgmove" in st:           # window mouse motion every frame
                import pygame
                pygame.event.post(pygame.event.Event(pygame.MOUSEMOTION, rel=tuple(st["pgmove"]), pos=(0, 0),
                                                     buttons=(0, 0, 0)))
            if "moveto" in st:
                # steer the game's own cursor (it integrates mickeys) to a screen position
                cx, cy = self.m.r16(0x2C0167), self.m.r16(0x2C0169)   # game cursor x, y
                tx, ty = st["moveto"]
                dx = max(-8, min(8, tx - cx))
                dy = max(-40, min(40, (ty - cy) * 8))   # vertical needs far more mickeys per pixel
                if dx or dy:
                    mo["move"](dx, dy)
        if now >= self.step_end:
            self._begin_next(now)
            return self.i >= len(self.steps)
        return False
