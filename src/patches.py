"""Binary patches applied to the loaded game image (never to the file on disk).

Each patch lists (object, offset within object, original bytes, new bytes). The
original bytes are checked first, so a patch refuses to apply to a different build.
"""

PATCHES = {
    # The 120 Hz timer handler polls the mouse from its 30 Hz branch. NOP the 60->30 Hz
    # gate (jne at 0x22D9B1 in our load layout) so the mouse block runs at 60 Hz.
    "mouse60": {
        "desc": "poll the mouse at 60 Hz instead of 30 Hz",
        "edits": [(1, 0x2D9B1, bytes([0x75, 0x38]), bytes([0x90, 0x90]))],
    },
    # Object culling with a tilted view (obj1+0x6E222, used when [0x2D1605] != 0) keeps an
    # object if a bounding-box corner has 1.75*|x| <= z: a hard-coded 30 degree half-angle,
    # the 4:3 view. Widescreen shows more, so objects (doors) in the side strips vanished.
    # Use 0.75*|x| (about 53 degrees): mov edx,ebx; sar edx,2; neg edx; add edx,ebx; nop.
    "widecull": {
        "desc": "tilted-view object culling widened for widescreen (30 -> 53 degrees)",
        "edits": [(1, 0x6E253, bytes.fromhex("8bd3d1fa03d3d1fa03d3"),
                   bytes.fromhex("8bd3c1fa02f7da03d390"))],
    },
    # Animated things in the 3D world (characters such as Milo are short RLE videos
    # decoded into a texture; others are scripted texture swaps) are objects in a list at
    # 0x2D28FC. The display update (obj1+0x5A6A8) calls each one's step routine
    # ([obj+0x18]) once per drawn frame; a step shows the next frame only when the
    # object's delay [obj+0x24] has been counted down to 0 by a 40 Hz timer routine
    # (obj1+0x6325C). Most animations use delay 1, so on the PCs of the time the 3D frame
    # rate (10-15 fps) was what paced them; drawing 30-60 frames a second played them two
    # to four times too fast. Trap that call and let each animation step at most
    # ANIM_FPS times a second of game time.
    "animpace": {
        "desc": "3D world animations step at most 12 times a second (frame-rate independent)",
        "edits": [(1, 0x5A757, bytes.fromhex("ff5618"), bytes.fromhex("cde690"))],
        "install": lambda m, log: AnimPace(m),
    },
    # Before drawing, the game hides the mouse cursor through obj1+0x42B10: it raises the
    # hide counter [0x2C015F], then spins until the mouse interrupt (60 Hz) has taken the
    # cursor off the screen and cleared [0x2C0160] - up to 16 ms of busy-waiting, many
    # times a second in interactive mode. Do the interrupt's hide on the spot instead:
    # refresh the saved background if the interrupt would (0x242D0E / 0x242C5F), restore
    # the screen under the cursor and clear the flag (0x23FE15), and put the SVGA bank
    # back, as the game's own immediate hide (obj1+0x42B2F) does.
    "cursorhide": {
        "desc": "hide the mouse cursor at once instead of waiting for the mouse interrupt",
        "edits": [],
        "install": lambda m, log: install_cursor_hide(m),
    },
    # The per-frame vertex transform (obj1+0x6BDE0 level view, 0x6BE9F tilted), ~14% of
    # the emulated instructions in a room, done natively (bit-exact; see native_xform.py).
    "nativexform": {
        "desc": "vertex transform runs natively (bit-exact)",
        "edits": [],
        "install": lambda m, log: __import__("native_xform").NativeTransform(m, log),
    },
    # The face stage (obj1+0x6C008: projection, screen polygons, backface test), the next
    # ~36%, done natively except faces that need near-plane clipping and sprites, which
    # stay with the game's code (bit-exact; see native_faces.py).
    "nativefaces": {
        "desc": "face projection and backface test run natively (bit-exact)",
        "edits": [],
        "install": lambda m, log: __import__("native_faces").NativeFaces(m, log),
    },
    # The per-frame draw-list build (obj1+0x6DDCC: BSP walk, depth-sorted leaves), ~16%
    # of the emulated instructions in a room (bit-exact; see native_drawlist.py).
    "nativedrawlist": {
        "desc": "draw-list build (BSP walk) runs natively (bit-exact)",
        "edits": [],
        "install": lambda m, log: __import__("native_drawlist").NativeDrawList(m, log),
    },
    # The clip stage's screen-edge outcodes (obj1+0x6D4C0), ~20%: faces wholly inside or
    # outside the view natively; clipping and sprites stay with the game's code.
    "nativeclip": {
        "desc": "clip-stage outcode test runs natively (bit-exact)",
        "edits": [],
        "install": lambda m, log: __import__("native_clip").NativeClip(m, log),
    },
    # The face test of the "what is under the cursor" search (obj1+0x5A45D), ~16%:
    # every frame, every face of the draw list against the cursor point.
    "nativepick": {
        "desc": "cursor hotspot face test runs natively (bit-exact)",
        "edits": [],
        "install": lambda m, log: __import__("native_pick").NativePick(m, log),
    },
}

CURSOR_HIDE_STUB = 0x440          # offset in machine.STUB_BASE (widescreen uses 0x400..0x42F)


def install_cursor_hide(m):
    import struct
    from machine import STUB_BASE
    obj1 = m.obj_load[1]
    site = obj1 + 0x42B10
    orig = bytes.fromhex("9cfafe055f012c00")             # pushfd; cli; inc byte [0x2C015F]
    cur = m.read(site, 8)
    stub = STUB_BASE + CURSOR_HIDE_STUB
    jmp = bytes([0xE9]) + struct.pack("<i", stub - (site + 5))
    if cur[:5] == jmp:
        return                                           # already installed
    if cur != orig:
        raise SystemExit(f"patch cursorhide: bytes at obj1+0x42B10 are {cur.hex()} not {orig.hex()}")
    code = bytearray()

    def call(target):
        code.extend(b"\xE8" + struct.pack("<i", target - (stub + len(code) + 5)))
    code += bytes.fromhex("9c fa")                       # pushfd; cli
    code += bytes.fromhex("fe05 5f012c00")               # inc byte [0x2C015F]
    code += bytes.fromhex("803d 60012c00 00")            # cmp byte [0x2C0160], 0
    je_done = len(code)
    code += bytes.fromhex("74 00")                       # je done (patched below)
    code += bytes.fromhex("60")                          # pushad
    code += bytes.fromhex("660fb605 286d2c00")           # movzx ax, byte [0x2C6D28]  (current bank)
    code += bytes.fromhex("66a3 6e7b2e00")               # mov [0x2E7B6E], ax
    call(obj1 + 0x42D0E)                                 # background under the cursor stale?
    code += bytes.fromhex("85c0")                        # test eax, eax
    je_skip = len(code)
    code += bytes.fromhex("74 00")
    code += bytes.fromhex("b8 8c632e00")                 # mov eax, 0x2E638C
    call(obj1 + 0x42C5F)                                 # refresh it from the back buffer
    code[je_skip + 1] = len(code) - (je_skip + 2)
    call(obj1 + 0x3FE15)                                 # restore the screen; [0x2C0160] = 0
    code += bytes.fromhex("0fb61d 286d2c00")             # movzx ebx, byte [0x2C6D28]
    code += bytes.fromhex("663b1d 6e7b2e00")             # cmp bx, [0x2E7B6E]
    code += bytes.fromhex("74 05")                       # je +5
    call(obj1 + 0x42CF7)                                 # bank back
    code += bytes.fromhex("61")                          # popad
    code[je_done + 1] = len(code) - (je_done + 2)
    code += bytes.fromhex("9d c3")                       # popfd; ret
    m.write_code_safe(stub, bytes(code))
    m.write_code_safe(site, jmp)

ANIM_FPS = 12.0


class AnimPace:
    """INT E6 handler at the display update's `call [esi+0x18]` (obj1+0x5A757)."""
    VEC = 0xE6
    # obj1 offsets of the step routines that wait for [obj+0x24] (all begin with
    # cmp dword ptr [esi+0x24], 0): RLE video player, and the scripted texture animators
    STEPS = (0x65D20, 0x657E7, 0x65888, 0x6592E, 0x659BC)

    def __init__(self, m):
        obj1 = m.obj_load[1]
        self.steps = {obj1 + s for s in self.STEPS}
        self.ret = obj1 + 0x5A75A
        self.interval = 1.0 / ANIM_FPS
        self.next_ok = {}            # object address -> game time its next step may show
        self.held = 0
        m.int_handlers[self.VEC] = self.on_call

    def on_call(self, m):
        from unicorn import x86_const as X
        mu = m.mu
        esi = mu.reg_read(X.UC_X86_REG_ESI)
        target = m.r32(esi + 0x18)
        if target in self.steps and m.r32(esi + 0x24) == 0:
            now = m.clock()
            due = self.next_ok.get(esi)
            if due is not None and now < due and due - now <= self.interval:
                self.held += 1
                mu.reg_write(X.UC_X86_REG_EIP, self.ret)    # not yet: as if still waiting
                return
            # keep the average rate exact when frames arrive at an uneven pace
            self.next_ok[esi] = now + self.interval if due is None or now - due > self.interval \
                else due + self.interval
        esp = (mu.reg_read(X.UC_X86_REG_ESP) - 4) & 0xFFFFFFFF
        m.w32(esp, self.ret)
        mu.reg_write(X.UC_X86_REG_ESP, esp)
        mu.reg_write(X.UC_X86_REG_EIP, target)


def apply(m, names, log=print):
    for name in names:
        p = PATCHES.get(name)
        if p is None:
            raise SystemExit(f"unknown patch {name!r}; known: {', '.join(PATCHES)}")
        for obj, off, orig, new in p["edits"]:
            addr = m.obj_load[obj] + off
            cur = m.read(addr, len(orig))
            if cur == new:
                continue                  # already applied
            if cur != orig:
                raise SystemExit(f"patch {name}: bytes at obj{obj}+0x{off:X} are {cur.hex()} not {orig.hex()}")
            m.write(addr, new)
            # Unicorn keeps compiled blocks; drop any that cover the patched bytes
            m.mu.ctl_remove_cache(addr & ~0xFFF, (addr + len(new) + 0xFFF) & ~0xFFF)
        if "install" in p:
            p["install"](m, log)
        log(f"[patch] {name}: {p['desc']}")
