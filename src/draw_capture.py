"""Capture the game's per-frame 3D draw list (for the GPU renderer).

Every visible face goes through one indirect call, `call dword ptr [eax*4 + table]`
(7 bytes), with eax = the face's material type, edi = the face record and esi = a
16-byte polygon struct: +0 vertex count, +4 screen vertex array (20-byte vertices),
+8 ?, +0xC texture header.
Sites: obj1+0x5A92B (tilted view, table 0x2D166D), obj1+0x5A9DC (level view, table
0x2D1625), obj1+0x66262 (re-dispatch of the pieces of a clipped polygon, table 0x2D166D).
Each site is replaced with INT Ex + 5 NOPs; the handler records the face, then does the
call itself (push the return address, jump to the table entry) - or, with skip_soft,
leaves the face to the GPU and continues after the call.
The end of the draw loop (`xor ecx, ecx` at obj1+0x5A941 / 0x5A9F2) is trapped too: the
finished list goes to the sink (the GPU renderer) and, in capture mode, to a file.

Material types (level table 0x2D1625 / tilted table 0x2D166D):
  0 affine textured polygons (face flag 0x10 = texel 0 transparent)      obj1+0x680A8
  1, 2 sprite lists (level) / clip wrapper that re-dispatches (tilted)    0x6626C / 0x66214
  3 walls (column renderer; texture column-major)                         0x67990
  5, 6, 9, 10, 13, 14 perspective polygons (one divide per row)           0x690EC
  7 perspective-correct polygons, 8 the same with texel 0 transparent     0x66AA4 / 0x6705F
  16 floors / ceilings, 17 the same with texel 0 transparent (column-major) 0x69BAC / 0x6A167
  4, 11, 12, 15: other fillers (not seen in the rooms tested)
"""
import os
import pickle
import struct

import numpy as np
from unicorn import x86_const as X

SITES = (  # (obj1 offset, table, int vector, name)
    (0x5A92B, 0x2D166D, 0xE0, "tilted"),
    (0x5A9DC, 0x2D1625, 0xE1, "level"),
    (0x66262, 0x2D166D, 0xE2, "clip"),
)
LOOP_ENDS = ((0x5A941, 0xE3), (0x5A9F2, 0xE4))   # xor ecx,ecx after the draw loop
VB_PTR, PITCH, VIEW_W, VIEW_H, VIEW_Y, VIEW_X = 0x2D17C4, 0x2D3A74, 0x2D3A78, 0x2D3A7C, 0x2D3A80, 0x2D3A84
TILTED = 0x2D1605
_U4 = struct.Struct("<4I").unpack_from
_U1 = struct.Struct("<I").unpack_from


def texture_header(mem, tex):
    """Texture header at tex: +0 row length, +4 row count, +0xC row offset table, pixels.
    -> (w, h, pixel address) or None."""
    if tex <= 0 or tex + 12 > mem.shape[0]:
        return None
    w = int(mem[tex:tex + 4].view(np.uint32)[0])
    h = int(mem[tex + 4:tex + 8].view(np.uint32)[0])
    px = tex + 0xC + 4 * h
    if not (0 < w <= 4096 and 0 < h <= 4096) or px + w * h > mem.shape[0]:
        return None
    return w, h, px


class DrawCapture:
    def __init__(self, m, log, frames=0, out_dir=None, sink=None, skip_soft=False, every=4):
        """frames > 0: capture mode (write that many frames to out_dir, every 4th frame).
        sink: callable(frame records, view dict) at the end of every draw loop."""
        self.m, self.log = m, log
        self.frames_left = frames
        self.every = max(1, every)
        self.out_dir = out_dir
        self.sink = sink
        self.skip_soft = skip_soft
        self.frame = []
        self.nframes = 0
        self.textures = {}
        obj1 = m.obj_load[1]
        for off, table, vec, name in SITES:
            a = obj1 + off
            want = bytes([0xFF, 0x14, 0x85]) + table.to_bytes(4, "little")
            if m.read(a, 7) != want:
                raise RuntimeError(f"unexpected bytes at the {name} draw call 0x{a:08X}")
            m.write_code_safe(a, bytes([0xCD, vec, 0x90, 0x90, 0x90, 0x90, 0x90]))
            m.int_handlers[vec] = lambda mm, a=a, table=table, name=name: self._on_call(mm, a, table, name)
        for off, vec in LOOP_ENDS:
            a = obj1 + off
            if m.read(a, 2) != bytes([0x33, 0xC9]):
                raise RuntimeError(f"unexpected bytes at the draw loop end 0x{a:08X}")
            m.write_code_safe(a, bytes([0xCD, vec]))
            m.int_handlers[vec] = self._on_loop_end
        log(f"[draws] draw-list capture installed (frames={frames}, gpu={sink is not None}, "
            f"skip software={skip_soft})")

    def _on_call(self, m, site, table, name):
        mu = m.mu
        mem = m.mem
        rr = mu.reg_read                    # (reg_read_batch is slower for three registers)
        eax, esi, edi = rr(X.UC_X86_REG_EAX), rr(X.UC_X86_REG_ESI), rr(X.UC_X86_REG_EDI)
        n, verts, extra, tex = _U4(m._mv, esi)
        rec = dict(site=name, type=eax, face=edi, flags=_U1(m._mv, edi + 8)[0],
                   n=n, extra=extra, tex=tex,
                   verts=m._mv[verts:verts + 20 * n].tobytes() if 0 < n <= 64 else b"")
        wrapper = name == "tilted" and eax in (1, 2)       # clips, then re-dispatches pieces
        if eax in (1, 2) and name == "level":
            # sprite list (obj1+0x6626C): cam = scale x/y, offset x/y (16.16), anchor A (x,
            # u at +0x10), anchor B (y at +4, v at +0x14), rect list (face+0x38 rects of
            # 0x20 bytes: x, y, ?, flags, u0, v0, u1, v1)
            cam = mem[verts:verts + 0x1C].tobytes()
            pa, pb, pr = struct.unpack_from("<III", cam, 0x10)
            cnt = int(mem[edi + 0x38:edi + 0x3C].view(np.uint32)[0])
            rec["sprite"] = dict(cam=cam, a=mem[pa:pa + 0x20].tobytes(), b=mem[pb:pb + 0x20].tobytes(),
                                 rects=mem[pr:pr + 0x20 * min(cnt, 4096)].tobytes() if 0 < cnt else b"")
        if not wrapper:
            self.frame.append(rec)
        if self.skip_soft and not wrapper:
            return              # the GPU draws it: the NOPs after the INT lead to site + 7
                                # (no EIP write: that makes Unicorn leave its translated block)
        # do the call: push the return address, jump to the target
        target = m.r32(table + 4 * eax)
        esp = (mu.reg_read(X.UC_X86_REG_ESP) - 4) & 0xFFFFFFFF
        m.w32(esp, site + 7)
        mu.reg_write(X.UC_X86_REG_ESP, esp)
        mu.reg_write(X.UC_X86_REG_EIP, target)

    def view(self):
        m = self.m
        return dict(buf=m.r32(VB_PTR), pitch=m.r32(PITCH), w=m.r32(VIEW_W), h=m.r32(VIEW_H),
                    x=m.r32(VIEW_X), y=m.r32(VIEW_Y))

    def frame_textures(self, frame):
        """ptr -> (w, h, pixels as a numpy view of guest memory) for this frame's textures."""
        mem = self.m.mem
        out = {}
        for rec in frame:
            t = rec["tex"]
            if t not in out:
                th = texture_header(mem, t)
                if th:
                    w, h, px = th
                    out[t] = (w, h, mem[px:px + w * h])
        return out

    def _on_loop_end(self, m):
        m.mu.reg_write(X.UC_X86_REG_ECX, 0)             # the patched xor ecx, ecx
        frame, self.frame = self.frame, []
        self.nframes += 1
        if self.sink is not None:
            try:
                self.sink(frame, self.view())
                self.sink_errors = 0
            except Exception as e:                       # never take the game down
                # skip this frame; only a run of failures in a row switches the GPU path off
                # (one bad frame used to stop it for good, leaving the last picture up)
                self.sink_errors = getattr(self, "sink_errors", 0) + 1
                self.errors_logged = getattr(self, "errors_logged", 0) + 1
                if self.errors_logged <= 5:
                    import traceback
                    self.log(f"[gpu] render error: {e!r}\n{traceback.format_exc()}")
                if self.sink_errors >= 120:
                    self.log("[gpu] too many render errors in a row: GPU renderer off")
                    self.sink = None
        if self.frames_left <= 0 or self.nframes % self.every:
            return
        self.frames_left -= 1
        v = self.view()
        scale = getattr(getattr(m, "widescreen", None), "S", 1) or 1
        pixels = m.read(v["buf"], v["pitch"] * v["h"] * scale)
        texs = {t: (w, h, px.tobytes()) for t, (w, h, px) in self.frame_textures(frame).items()}
        out = dict(view=v, scale=scale, pixels=pixels, palette=bytes(m.video.palette), draws=frame,
                   textures=texs, tilted=m.r32(TILTED))
        os.makedirs(self.out_dir, exist_ok=True)
        p = os.path.join(self.out_dir, f"frame_{self.nframes:05d}.pkl")
        with open(p, "wb") as f:
            pickle.dump(out, f)
        self.log(f"[draws] wrote {p}: {len(frame)} draws, {len(texs)} textures")
