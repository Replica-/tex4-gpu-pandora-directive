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
}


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
        log(f"[patch] {name}: {p['desc']}")
