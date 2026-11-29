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
}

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
