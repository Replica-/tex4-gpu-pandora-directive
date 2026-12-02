"""GPU renderer for the game's 3D view (OpenGL via moderngl).

Input: the per-frame draw list captured by draw_capture.py (every visible face, in the
game's painter's order, as screen-space clipped polygons) and the game's textures.
Output: a palette-index image of the view at any scale (render scale S = S*w x S*h).

Vertices (20 bytes): x, y (20.12 screen pixels), z (depth, larger = farther),
u, v (16.16 texels). Texture header: +0 row length, +4 row count, +0xC row offsets,
then the pixels. Texel = row v, column u - except for the types in SWAP_UV (walls and
other column-rendered surfaces), where u selects the row and v the column.
Every pixel is perspective-correct (the game is affine across spans, or per 16-pixel
blocks). Two outputs: palette indices (nearest texels, like the game; needed for the
colour-remap effects) and, when a palette is given, a filtered colour image: textures
converted through the palette, mipmapped, trilinear + anisotropic filtering. The game's
textures have more texels than the screen has pixels, so nearest sampling shimmers
("wobbling" textures) as the view moves; the filtered image does not.
"""
import struct
import zlib

import moderngl
import numpy as np

# material types whose texture is stored column-major (u = row, v = column)
SWAP_UV = {3, 4, 7, 8, 16, 17}
# material types drawn with texel 0 transparent (others: by face flag 0x10, see below).
# Each is the transparent twin of an opaque filler: 4 of the walls (3), 8 of the
# perspective-correct polygons (7), 17 of the floors / ceilings (16) - e.g. the rubbish
# lying on the alley floor (room 11), drawn on the floor with its texel-0 background.
# Faces of these types carry flag 0x10 too; 3 and 16 never do, even with texel 0 used.
TRANSPARENT_TYPES = {4, 8, 17}
# material types drawn without perspective (the game interpolates type 0 linearly; drawing
# it perspective-correct is better and changes ~2% of pixels, so none are affine here)
AFFINE_TYPES = set()

VS = """
#version 330
uniform vec2 view;           // view size in game pixels
in vec2 pos;                 // game pixels
in float z;
in vec2 uv;
out vec2 v_uv;
void main() {
    float w = max(z, 1e-4);
    // y down in the framebuffer too: row 0 of what is read back is the top row (no flip)
    vec2 ndc = vec2(pos.x / view.x * 2.0 - 1.0, pos.y / view.y * 2.0 - 1.0);
    gl_Position = vec4(ndc * w, 0.0, w);
    v_uv = uv;
}
"""
FS = """
#version 330
uniform usampler2D tex;      // the game texture (palette indices)
uniform sampler2D ctex;      // the same through the palette: premultiplied alpha, mipmapped
uniform sampler2D pal;       // 256 x 1 palette (RGB)
uniform bool filtered;       // colour output from ctex (else from the nearest index)
uniform ivec2 tsize;         // texture columns, rows
uniform bool swap_uv;
uniform bool transparent;
uniform bool solid;          // fill with texel (0, 0)
uniform bool remap;          // colour remap of the frame so far (sprite shadows): out = tex[screen]
uniform usampler2D screen;
in vec2 v_uv;
layout(location = 0) out uint idx;
layout(location = 1) out vec4 col;
vec4 palc(uint i) { return vec4(texelFetch(pal, ivec2(int(i), 0), 0).rgb, 1.0); }
void main() {
    if (remap) {
        uint s = texelFetch(screen, ivec2(gl_FragCoord.xy), 0).r;
        idx = texelFetch(tex, ivec2(int(s) % tsize.x, int(s) / tsize.x), 0).r;
        col = palc(idx);
        return;
    }
    if (solid) { idx = texelFetch(tex, ivec2(0), 0).r; col = palc(idx); return; }
    vec2 t = swap_uv ? v_uv.yx : v_uv;
    ivec2 c = clamp(ivec2(floor(t)), ivec2(0), tsize - 1);
    uint p = texelFetch(tex, c, 0).r;
    if (transparent && filtered) {
        // Coverage from the filtered, mipmapped texture (premultiplied alpha), blended:
        // the outline of a cut-out moves smoothly with the view. Deciding by the nearest
        // texel alone (as the game does) made the edges of detailed cut-outs shimmer.
        vec4 f = texture(ctex, t / vec2(tsize));
        if (f.a < 0.004) discard;
        idx = p;                 // (integer image: never blended)
        col = f;
        return;
    }
    if (transparent && p == 0u) discard;
    idx = p;
    if (filtered) {
        vec4 f = texture(ctex, t / vec2(tsize));
        col = vec4(f.rgb, 1.0);
    } else {
        col = palc(p);
    }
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
    def __init__(self, ctx=None, filtered=True):
        self.ctx = ctx or moderngl.create_standalone_context(require=330)
        self.filtered = filtered
        self.ctextures = {}          # (texture key, palette crc) -> filtered colour texture, LRU
        self.pal_tex = None
        self.pal_key = None
        self.last_rgb = None         # colour image of the last render (H x W x 3) with a palette
        self.aniso = 16.0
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
                self.rb_col.release()
                self.idx_fbo.release()
            self.rb = self.ctx.renderbuffer((w, h), components=1, dtype="u1")       # indices
            self.rb_col = self.ctx.renderbuffer((w, h), components=4, dtype="f1")   # colour
            self.fbo = self.ctx.framebuffer(color_attachments=[self.rb, self.rb_col])
            # the index image alone: the source of the screen copy for colour remaps (a blit
            # needs the same number of attachments on both sides)
            self.idx_fbo = self.ctx.framebuffer(color_attachments=[self.rb])
            self.size = (w, h)
        return self.fbo

    def _palette(self, palette):
        """palette: 768 bytes of 6-bit VGA DAC values -> (256 x 3 uint8, crc)."""
        p = np.frombuffer(palette, dtype=np.uint8).astype(np.uint16)
        p = np.minimum(255, p * 4 + (p >> 4)).astype(np.uint8).reshape(256, 3)
        key = zlib.crc32(p.tobytes())
        if key != self.pal_key:
            if self.pal_tex is None:
                self.pal_tex = self.ctx.texture((256, 1), 3, p.tobytes(), dtype="f1")
                self.pal_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
            else:
                self.pal_tex.write(p.tobytes())
            self.pal_key = key
        return p, key

    def ctexture(self, key, w, h, a, pal_rgb, pal_key):
        """Filtered colour texture: through the palette, index 0 transparent (alpha 0,
        premultiplied), mipmapped. Cached per texture and palette."""
        ck = (key, pal_key)
        t = self.ctextures.pop(ck, None)
        if t is None:
            idx = np.ascontiguousarray(a[:w * h])
            rgba = np.empty((w * h, 4), dtype=np.uint8)
            rgba[:, :3] = pal_rgb[idx]
            rgba[:, 3] = 255
            rgba[idx == 0] = 0
            t = self.ctx.texture((w, h), 4, rgba.tobytes(), dtype="f1")
            t.repeat_x = t.repeat_y = False
            t.build_mipmaps()
            t.filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
            try:
                t.anisotropy = self.aniso
            except Exception:
                pass
            self.stats["uploads_rgb"] = self.stats.get("uploads_rgb", 0) + 1
            while len(self.ctextures) >= self.max_textures:
                self.ctextures.pop(next(iter(self.ctextures))).release()
        self.ctextures[ck] = t
        return t

    def texture(self, ptr, w, h, pixels):
        """GPU texture for a game texture; pixels: bytes or a numpy view of guest memory.
        Cached by (address, size, checksum of a sample), so reloaded rooms re-upload."""
        a = np.frombuffer(pixels, dtype=np.uint8) if isinstance(pixels, (bytes, bytearray)) else pixels
        step = max(1, a.shape[0] // 2048)
        key = (ptr, w, h, zlib.crc32(np.ascontiguousarray(a[::step]).tobytes()))
        self.last_key, self.last_pixels = key, a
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

    def build(self, draws, textures, offset=0.5):
        """The same primitives as primitives(), as one vertex array: -> (vertices [k,5]
        float32 in draw order, [(tex ptr, vertex count, swap_uv, mode, remap)]). Polygon
        vertices are decoded and fanned into triangles in bulk (one numpy pass a frame)."""
        items = []          # (ptr, rec, n or None, sprite triangles or None, swap, mode, remap)
        polys = []
        for rec in draws:
            t = rec["type"]
            if rec["tex"] not in textures:
                continue
            if rec["site"] == "tilted" and t in (1, 2):
                continue
            if "sprite" in rec:
                for _r, tri, swap, mode, remap in self._sprites(rec, offset):
                    items.append((rec["tex"], None, tri, swap, mode, remap))
                continue
            n = rec["n"]
            if n < 3 or not rec["verts"] or t == 12:
                continue
            transp = t in TRANSPARENT_TYPES or (t == 0 and rec["flags"] & 0x10)
            mode = "remap" if t == 11 else "flat" if t == 15 else bool(transp)
            polys.append(rec)
            items.append((rec["tex"], n, rec if t in AFFINE_TYPES else None, t in SWAP_UV, mode, t == 11))
        P = None
        if polys:
            ns = np.fromiter((r["n"] for r in polys), dtype=np.int64, count=len(polys))
            raw = np.frombuffer(b"".join(r["verts"][:20 * r["n"]] for r in polys), dtype="<i4").reshape(-1, 5)
            V = np.empty(raw.shape, dtype=np.float32)
            V[:, 0:2] = raw[:, 0:2] / 4096.0 + offset
            V[:, 2:5] = raw[:, 2:5] / 65536.0
            starts = np.concatenate(([0], np.cumsum(ns)[:-1]))
            ntri = ns - 2
            tri_rec = np.repeat(np.arange(len(polys)), ntri)
            first_tri = np.concatenate(([0], np.cumsum(ntri)[:-1]))
            k = np.arange(int(ntri.sum())) - first_tri[tri_rec]
            i0 = starts[tri_rec]
            P = V[np.stack([i0, i0 + k + 1, i0 + k + 2], axis=1).ravel()]
        pieces, out = [], []
        pos = 0
        for ptr, n, aff, swap, mode, remap in ((i[0], i[1], i[2], i[3], i[4], i[5]) for i in items):
            if n is None:                      # sprite triangles
                tri = aff
            else:
                tri = P[pos:pos + 3 * (n - 2)]
                pos += 3 * (n - 2)
                if aff is not None:            # AFFINE_TYPES (none at present)
                    tri = tri.copy()
                    tri[:, 2] = 1.0
            pieces.append(tri)
            out.append((ptr, len(tri), swap, mode, remap))
        if not pieces:
            return None, []
        return np.concatenate(pieces), out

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

    def render(self, draws, textures, view_w, view_h, scale=1, clear=0, offset=0.5, palette=None,
               want_index=True):
        """draws: records from draw_capture; textures: ptr -> (w, h, bytes).
        Returns a (view_h*scale, view_w*scale) uint8 array of palette indices. With a palette
        (768 bytes, VGA DAC) self.last_rgb is the colour image (filtered textures); then
        want_index=False skips reading the index image back (returns None)."""
        W, H = int(view_w * scale), int(view_h * scale)
        fbo = self._target(W, H)
        fbo.use()
        ctx = self.ctx
        ctx.disable(moderngl.DEPTH_TEST | moderngl.CULL_FACE | moderngl.BLEND)
        pal_rgb = pal_key = None
        if palette is not None:
            pal_rgb, pal_key = self._palette(palette)
            self.pal_tex.use(3)
            self.prog["pal"].value = 3
        # attachment 0 (indices) gets the clear index; attachment 1 the clear colour
        fbo.clear(clear / 255.0, 0, 0, 0)
        if pal_rgb is not None:
            r, g, b = (pal_rgb[clear] / 255.0).tolist()
            self.clear_prog_colour(fbo, W, H, clear, (r, g, b))
        self.prog["view"].value = (float(view_w), float(view_h))
        verts, prims = self.build(draws, textures, offset)
        if not prims:
            return self._finish(fbo, W, H, palette is not None, want_index)
        data = verts.tobytes()
        if len(data) > self.vbo.size:
            self.vbo.orphan(len(data) * 2)
        self.vbo.write(data)
        # merge runs of draws with the same state (consecutive: the painter's order stays)
        runs = []
        for ptr, cnt, swap, transp, remap in prims:
            st = (ptr, swap, transp, remap)
            if runs and not remap and runs[-1][0] == st:
                runs[-1][1] += cnt
            else:
                runs.append([st, cnt])
        prog = self.prog
        u_tex, u_ctex, u_filt, u_tsize = prog["tex"], prog["ctex"], prog["filtered"], prog["tsize"]
        u_swap, u_transp, u_solid, u_remap = prog["swap_uv"], prog["transparent"], prog["solid"], prog["remap"]
        u_tex.value, u_ctex.value = 0, 2
        cur = {}
        def setu(name, u, v):
            if cur.get(name) != v:
                u.value = v
                cur[name] = v
        frame_tex = {}                  # ptr -> (texture, ctexture or None, w, h): once a frame
        first = 0
        for (ptr, swap, transp, remap), cnt in runs:
            ft = frame_tex.get(ptr)
            if ft is None:
                tw, th, px = textures[ptr]
                t = self.texture(ptr, tw, th, px)
                ft = frame_tex[ptr] = [t, None, tw, th, self.last_key, self.last_pixels]
            t, ct, tw, th = ft[0], ft[1], ft[2], ft[3]
            if cur.get("t") is not t:
                t.use(0)
                cur["t"] = t
            filt = bool(self.filtered and pal_rgb is not None and not remap and transp != "flat")
            if filt:
                if ct is None:
                    ct = ft[1] = self.ctexture(ft[4], tw, th, ft[5], pal_rgb, pal_key)
                if cur.get("ct") is not ct:
                    ct.use(2)
                    cur["ct"] = ct
            setu("filt", u_filt, filt)
            blend = filt and transp is True      # soft cut-out edges (premultiplied alpha)
            if cur.get("blend") != blend:
                if blend:
                    ctx.enable(moderngl.BLEND)
                    ctx.blend_func = moderngl.ONE, moderngl.ONE_MINUS_SRC_ALPHA
                else:
                    ctx.disable(moderngl.BLEND)
                cur["blend"] = blend
            setu("tsize", u_tsize, (tw, th))
            setu("swap", u_swap, swap)
            setu("transp", u_transp, transp is True)
            setu("solid", u_solid, transp == "flat")
            setu("remap", u_remap, remap)
            if remap:
                if self.screen is None or self.screen.size != (W, H):
                    self.screen = ctx.texture((W, H), 1, dtype="u1")
                    self.screen.filter = (moderngl.NEAREST, moderngl.NEAREST)
                    self.screen_fbo = ctx.framebuffer(color_attachments=[self.screen])
                ctx.copy_framebuffer(self.screen_fbo, self.idx_fbo)   # integer formats: fbo -> fbo blit
                self.screen.use(1)
                self.prog["screen"].value = 1
                fbo.use()
            self.vao.render(moderngl.TRIANGLES, vertices=cnt, first=first)
            first += cnt
        ctx.disable(moderngl.BLEND)
        self.stats["frames"] += 1
        self.stats["draws"] += len(runs)
        return self._finish(fbo, W, H, palette is not None, want_index)

    def clear_prog_colour(self, fbo, W, H, index, rgb):
        """Clear both attachments: the index one to index, the colour one to rgb (a single
        clear colour would land in both, as an integer in one and a float in the other)."""
        if getattr(self, "_clear_rb", None) is None or self._clear_size != (W, H):
            self._clear_fbo = self.ctx.framebuffer(color_attachments=[self.rb_col])
            self._clear_size = (W, H)
            self._clear_rb = True
        self._clear_fbo.use()
        self._clear_fbo.clear(*rgb, 1.0)
        fbo.use()

    def _finish(self, fbo, W, H, colour, want_index=True):
        """Read the images back (rows already top-down: the vertex shader renders y down)."""
        if colour:
            buf = bytearray(W * H * 3)
            fbo.read_into(buf, components=3, attachment=1, dtype="f1")
            self.last_rgb = np.frombuffer(buf, dtype=np.uint8).reshape(H, W, 3)
        else:
            self.last_rgb = None
        return self.read(fbo, W, H) if (want_index or not colour) else None

    def read(self, fbo, W, H):
        buf = bytearray(W * H)
        fbo.read_into(buf, components=1, dtype="u1")
        return np.frombuffer(buf, dtype=np.uint8).reshape(H, W)
