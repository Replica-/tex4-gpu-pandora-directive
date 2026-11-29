"""GPU renderer for the game's 3D view (OpenGL via moderngl).

Input: the per-frame draw list captured by draw_capture.py (every visible face, in the
game's painter's order, as screen-space clipped polygons) and the game's textures.
Output: a palette-index image of the view at any scale (render scale S = S*w x S*h).

Vertices (20 bytes): x, y (20.12 screen pixels), z (depth, larger = farther),
u, v (16.16 texels). Texture header: +0 row length, +4 row count, +0xC row offsets,
then the pixels. Texel = row v, column u - except for the types in SWAP_UV (walls and
other column-rendered surfaces), where u selects the row and v the column.
The texture is sampled with nearest filtering like the game, but every pixel is
perspective-correct (the game is affine across spans, or per 16-pixel blocks).
"""
import struct
import zlib

import moderngl
import numpy as np

# material types whose texture is stored column-major (u = row, v = column)
SWAP_UV = {3, 4, 7, 8, 16, 17}
# material types drawn with texel 0 transparent (others: by face flag 0x10, see below)
TRANSPARENT_TYPES = {4, 8}
# material types without perspective (the game interpolates them linearly)
AFFINE_TYPES = {0}

VS = """
#version 330
uniform vec2 view;           // view size in game pixels
in vec2 pos;                 // game pixels
in float z;
in vec2 uv;
out vec2 v_uv;
void main() {
    float w = max(z, 1e-4);
    vec2 ndc = vec2(pos.x / view.x * 2.0 - 1.0, 1.0 - pos.y / view.y * 2.0);
    gl_Position = vec4(ndc * w, 0.0, w);
    v_uv = uv;
}
"""
FS = """
#version 330
uniform usampler2D tex;
uniform ivec2 tsize;         // texture columns, rows
uniform bool swap_uv;
uniform bool transparent;
uniform bool solid;          // fill with texel (0, 0)
uniform bool remap;          // colour remap of the frame so far (sprite shadows): out = tex[screen]
uniform usampler2D screen;
in vec2 v_uv;
out uint idx;
void main() {
    if (remap) {
        uint s = texelFetch(screen, ivec2(gl_FragCoord.xy), 0).r;
        idx = texelFetch(tex, ivec2(int(s) % tsize.x, int(s) / tsize.x), 0).r;
        return;
    }
    if (solid) { idx = texelFetch(tex, ivec2(0), 0).r; return; }
    vec2 t = swap_uv ? v_uv.yx : v_uv;
    ivec2 c = clamp(ivec2(floor(t)), ivec2(0), tsize - 1);
    uint p = texelFetch(tex, c, 0).r;
    if (transparent && p == 0u) discard;
    idx = p;
}
"""


def decode_vertices(rec):
    n = rec["n"]
    a = np.frombuffer(rec["verts"], dtype="<i4", count=5 * n).reshape(n, 5).astype(np.float64)
    out = np.empty((n, 5), dtype=np.float32)
    out[:, 0] = a[:, 0] / 4096.0
    out[:, 1] = a[:, 1] / 4096.0
    out[:, 2] = a[:, 2] / 65536.0
    out[:, 3] = a[:, 3] / 65536.0
    out[:, 4] = a[:, 4] / 65536.0
    return out


class GpuRenderer:
    def __init__(self, ctx=None):
        self.ctx = ctx or moderngl.create_standalone_context(require=330)
        self.prog = self.ctx.program(vertex_shader=VS, fragment_shader=FS)
        self.textures = {}           # (ptr, w, h, crc) -> moderngl texture, LRU order
        self.max_textures = 768
        self.fbo = None
        self.size = None
        self.vbo = self.ctx.buffer(reserve=1 << 20, dynamic=True)
        self.vao = self.ctx.vertex_array(self.prog, [(self.vbo, "2f 1f 2f", "pos", "z", "uv")])
        self.stats = dict(frames=0, draws=0, uploads=0)
        self.screen = None

    def _target(self, w, h):
        if self.size != (w, h):
            if self.fbo:
                self.fbo.release()
                self.rb.release()
            self.rb = self.ctx.renderbuffer((w, h), components=1, dtype="u1")
            self.fbo = self.ctx.framebuffer(color_attachments=[self.rb])
            self.size = (w, h)
        return self.fbo

    def texture(self, ptr, w, h, pixels):
        """GPU texture for a game texture; pixels: bytes or a numpy view of guest memory.
        Cached by (address, size, checksum of a sample), so reloaded rooms re-upload."""
        a = np.frombuffer(pixels, dtype=np.uint8) if isinstance(pixels, (bytes, bytearray)) else pixels
        step = max(1, a.shape[0] // 2048)
        key = (ptr, w, h, zlib.crc32(np.ascontiguousarray(a[::step]).tobytes()))
        t = self.textures.pop(key, None)
        if t is None:
            t = self.ctx.texture((w, h), 1, np.ascontiguousarray(a[:w * h]).tobytes(), dtype="u1")
            t.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self.stats["uploads"] += 1
            while len(self.textures) >= self.max_textures:      # least recently used out
                old = next(iter(self.textures))
                self.textures.pop(old).release()
        self.textures[key] = t                                   # most recently used last
        return t

    def primitives(self, draws, textures, offset=0.5):
        """Yield (rec, triangles [k,5] float32, swap_uv, transparent, remap) in draw order."""
        for rec in draws:
            t = rec["type"]
            if rec["tex"] not in textures:
                continue
            if rec["site"] == "tilted" and t in (1, 2):
                continue                  # clip wrapper: its pieces come through the "clip" site
            if "sprite" in rec:
                yield from self._sprites(rec, offset)
                continue
            n = rec["n"]
            if n < 3 or not rec["verts"]:
                continue
            v = decode_vertices(rec)
            v[:, 0:2] += offset
            if t in AFFINE_TYPES:
                v[:, 2] = 1.0
            idx = np.array([[0, i, i + 1] for i in range(1, n - 1)], dtype=np.int32).ravel()
            if t == 12:                   # the game draws nothing (the table entry is a ret)
                continue
            transp = t in TRANSPARENT_TYPES or (t == 0 and rec["flags"] & 0x10)
            # 11: colour remap of what is behind (table = the texture's first 256 bytes),
            # 15: flat fill with the texture's first pixel (both screen-space, no uv)
            mode = "remap" if t == 11 else "flat" if t == 15 else bool(transp)
            yield rec, v[idx], t in SWAP_UV, mode, t == 11

    def _sprites(self, rec, offset):
        sp = rec["sprite"]
        sx, sy, ox, oy = struct.unpack_from("<iiii", sp["cam"], 0)
        if sx == 0 or sy == 0:
            return
        ax, au = struct.unpack_from("<i", sp["a"], 0)[0], struct.unpack_from("<i", sp["a"], 0x10)[0]
        by, bv = struct.unpack_from("<i", sp["b"], 4)[0], struct.unpack_from("<i", sp["b"], 0x14)[0]
        XA = ax * sx / 65536.0 + ox          # 16.16 pixels
        YB = by * sy / 65536.0 + oy
        remap_face = bool(rec["flags"] & 1)
        rects = sp["rects"]
        tris = []
        mode = None
        for i in range(len(rects) // 0x20):
            x, y, _, fl, u0, v0, u1, v1 = struct.unpack_from("<iiiIiiii", rects, i * 0x20)
            L = x * sx / 65536.0 + ox
            T = y * sy / 65536.0 + oy
            R = L + (u1 - u0 + 0x10000) * sx / 65536.0
            B = T + (v1 - v0 + 0x10000) * sy / 65536.0
            uL = (au + (L - XA) * 65536.0 / sx) / 65536.0
            uR = (au + (R - XA) * 65536.0 / sx) / 65536.0
            vT = (bv + (T - YB) * 65536.0 / sy) / 65536.0
            vB = (bv + (B - YB) * 65536.0 / sy) / 65536.0
            L, R, T, B = (L / 65536.0 + offset, R / 65536.0 + offset, T / 65536.0 + offset, B / 65536.0 + offset)
            m = "remap" if remap_face else ("transp" if (fl >> 4) & 1 else "opaque")
            q = np.array([[L, T, 1, uL, vT], [R, T, 1, uR, vT], [R, B, 1, uR, vB],
                          [L, T, 1, uL, vT], [R, B, 1, uR, vB], [L, B, 1, uL, vB]], dtype=np.float32)
            if mode is not None and m != mode:
                yield rec, np.concatenate(tris), False, mode == "transp", mode == "remap"
                tris = []
            mode = m
            tris.append(q)
        if tris:
            yield rec, np.concatenate(tris), False, mode == "transp", mode == "remap"

    def render(self, draws, textures, view_w, view_h, scale=1, clear=0, offset=0.5):
        """draws: records from draw_capture; textures: ptr -> (w, h, bytes).
        Returns a (view_h*scale, view_w*scale) uint8 array of palette indices."""
        W, H = int(view_w * scale), int(view_h * scale)
        fbo = self._target(W, H)
        fbo.use()
        fbo.clear(clear / 255.0, 0, 0, 0)
        ctx = self.ctx
        ctx.disable(moderngl.DEPTH_TEST | moderngl.CULL_FACE | moderngl.BLEND)
        self.prog["view"].value = (float(view_w), float(view_h))
        prims = list(self.primitives(draws, textures, offset))
        if not prims:
            return self.read(fbo, W, H)
        data = np.concatenate([p[1] for p in prims]).astype(np.float32).tobytes()
        if len(data) > self.vbo.size:
            self.vbo.orphan(len(data) * 2)
        self.vbo.write(data)
        first = 0
        for rec, tri, swap, transp, remap in prims:
            cnt = len(tri)
            tw, th, px = textures[rec["tex"]]
            t = self.texture(rec["tex"], tw, th, px)
            t.use(0)
            self.prog["tex"].value = 0
            self.prog["tsize"].value = (tw, th)
            self.prog["swap_uv"].value = swap
            self.prog["transparent"].value = transp is True
            self.prog["solid"].value = transp == "flat"
            self.prog["remap"].value = remap
            if remap:
                if self.screen is None or self.screen.size != (W, H):
                    self.screen = ctx.texture((W, H), 1, dtype="u1")
                    self.screen.filter = (moderngl.NEAREST, moderngl.NEAREST)
                    self.screen_fbo = ctx.framebuffer(color_attachments=[self.screen])
                ctx.copy_framebuffer(self.screen_fbo, fbo)     # integer formats: fbo -> fbo blit
                self.screen.use(1)
                self.prog["screen"].value = 1
                fbo.use()
            self.vao.render(moderngl.TRIANGLES, vertices=cnt, first=first)
            first += cnt
        self.stats["frames"] += 1
        self.stats["draws"] += len(prims)
        return self.read(fbo, W, H)

    def read(self, fbo, W, H):
        raw = fbo.read(components=1, dtype="u1")
        return np.frombuffer(raw, dtype=np.uint8).reshape(H, W)[::-1].copy()
