"""OpenGL presentation of the game window (pygame OPENGL display + moderngl).

Replaces the CPU path (pygame scale / blit / convert) when an OpenGL window can be opened.
Pass 1 composes the frame at canvas x S into an RGBA texture:
  - the canvas (palette indices: the game screen, widescreen-composed) at canvas resolution,
  - in the 3D pane, where the canvas equals the game's own 1x frame (no overlay: cursor,
    text), the full-resolution pane image (GPU renderer or render scale) instead,
  - colours through the palette (a 256x1 texture), then the story overlay (RGBA) on top.
Pass 2 draws that texture letterboxed into the window, smooth (linear) or sharp (nearest).
"""
import moderngl
import numpy as np

QUAD_VS = """
#version 330
in vec2 p;
out vec2 uv;
uniform vec4 rect;       // x, y, w, h in clip space (pass 2 letterbox); (−1,−1,2,2) = full
void main() {
    uv = p;
    gl_Position = vec4(rect.xy + p * rect.zw, 0.0, 1.0);
}
"""
COMPOSE_FS = """
#version 330
in vec2 uv;
out vec4 color;
uniform usampler2D canvas;     // canvas indices (W x H)
uniform usampler2D frame1x;    // the game's own pane frame (pw x ph), canvas resolution
uniform usampler2D big;        // full-resolution pane (pw*S x ph*S), palette indices
uniform sampler2D bigc;        // ... or as colour (the GPU renderer's filtered image)
uniform bool big_rgb;
uniform sampler2D pal;         // 256 x 1 RGB
uniform sampler2D story;       // RGBA overlay at output resolution
uniform bool has_pane;
uniform bool has_story;
uniform ivec4 pane;            // x, y, w, h in canvas pixels
uniform vec2 csize;            // canvas size
uniform float S;               // pane scale
void main() {
    vec2 c = vec2(uv.x, 1.0 - uv.y) * csize;          // canvas pixels, y down
    ivec2 ci = ivec2(floor(c));
    uint idx = texelFetch(canvas, ci, 0).r;
    vec3 rgb = texelFetch(pal, ivec2(int(idx), 0), 0).rgb;
    if (has_pane) {
        ivec2 p = ci - pane.xy;
        if (p.x >= 0 && p.y >= 0 && p.x < pane.z && p.y < pane.w) {
            if (texelFetch(frame1x, p, 0).r == idx) {   // not an overlay: full resolution
                ivec2 b = ivec2(floor((c - vec2(pane.xy)) * S));
                if (big_rgb) {
                    rgb = texelFetch(bigc, b, 0).rgb;
                } else {
                    rgb = texelFetch(pal, ivec2(int(texelFetch(big, b, 0).r), 0), 0).rgb;
                }
            }
        }
    }
    if (has_story) {
        vec4 s = texture(story, vec2(uv.x, 1.0 - uv.y));
        rgb = mix(rgb, s.rgb, s.a);
    }
    color = vec4(rgb, 1.0);
}
"""
BLIT_FS = """
#version 330
in vec2 uv;
out vec4 color;
uniform sampler2D img;
void main() { color = texture(img, uv); }
"""


class GLPresenter:
    def __init__(self, ctx=None):
        self.ctx = ctx or moderngl.create_context()
        quad = np.array([0, 0, 1, 0, 0, 1, 1, 1], dtype="f4")
        self.vbo = self.ctx.buffer(quad.tobytes())
        self.p_compose = self.ctx.program(vertex_shader=QUAD_VS, fragment_shader=COMPOSE_FS)
        self.p_blit = self.ctx.program(vertex_shader=QUAD_VS, fragment_shader=BLIT_FS)
        self.v_compose = self.ctx.vertex_array(self.p_compose, [(self.vbo, "2f", "p")])
        self.v_blit = self.ctx.vertex_array(self.p_blit, [(self.vbo, "2f", "p")])
        self.tex = {}                 # name -> texture (recreated on size change)
        self.out = None
        self.out_fbo = None
        self.story_key = None
        self.pal_key = None
        self.dummy = self._tex("dummy", (1, 1), 1, "u1", b"\0")
        self.dummy_rgba = self._tex("dummy_rgba", (1, 1), 4, "f1", b"\0\0\0\0")

    def _tex(self, name, size, comps, dtype, data=None, filt=moderngl.NEAREST):
        t = self.tex.get(name)
        if t is None or t.size != size or t.components != comps:
            if t is not None:
                t.release()
            t = self.ctx.texture(size, comps, data, dtype=dtype)
            t.filter = (filt, filt)
            self.tex[name] = t
        elif data is not None:
            t.write(data)
        return t

    def present(self, window_size, canvas, palette, pane=None, story=None, story_key=None,
                out_scale=1, aspect=None, smooth=True):
        """canvas: (H, W) uint8 indices. palette: 768 bytes of 6-bit VGA DAC values.
        pane: dict(rect=(x, y, w, h), frame1x=(h, w) uint8, big=(h*S, w*S) uint8, S=S) or None.
        story: pygame RGBA surface at output size (None = no overlay); story_key: re-upload only
        when it changes. aspect: display aspect of the canvas (None = W/H)."""
        ctx = self.ctx
        H, W = canvas.shape
        OW, OH = W * out_scale, H * out_scale
        cv = self._tex("canvas", (W, H), 1, "u1", np.ascontiguousarray(canvas).tobytes())
        if palette != self.pal_key:
            p = np.frombuffer(palette, dtype=np.uint8).astype(np.uint16)
            p = np.minimum(255, p * 4 + (p >> 4)).astype(np.uint8).reshape(256, 3)
            self._tex("pal", (256, 1), 3, "f1", p.tobytes())
            self.pal_key = palette
        if self.out is None or self.out.size != (OW, OH):
            if self.out is not None:
                self.out_fbo.release()
                self.out.release()
            self.out = ctx.texture((OW, OH), 4, dtype="f1")
            self.out_fbo = ctx.framebuffer(color_attachments=[self.out])
        pr = self.p_compose
        cv.use(0)
        pr["canvas"].value = 0
        self.tex["pal"].use(3)
        pr["pal"].value = 3
        big_rgb = False
        if pane is not None:
            f, b = pane["frame1x"], pane["big"]
            self._tex("frame1x", (f.shape[1], f.shape[0]), 1, "u1", np.ascontiguousarray(f).tobytes()).use(1)
            big_rgb = b.ndim == 3
            if big_rgb:      # colour (the GPU renderer's filtered image)
                self._tex("bigc", (b.shape[1], b.shape[0]), 3, "f1", np.ascontiguousarray(b).tobytes()).use(5)
                self.dummy.use(2)
            else:
                self._tex("big", (b.shape[1], b.shape[0]), 1, "u1", np.ascontiguousarray(b).tobytes()).use(2)
                self.dummy_rgba.use(5)
            pr["pane"].value = tuple(int(v) for v in pane["rect"])
            pr["S"].value = float(pane["S"])
        else:
            self.dummy.use(1)
            self.dummy.use(2)
            self.dummy_rgba.use(5)
        pr["frame1x"].value = 1
        pr["big"].value = 2
        pr["bigc"].value = 5
        pr["big_rgb"].value = big_rgb
        pr["has_pane"].value = pane is not None
        if story is not None:
            if story_key != self.story_key or "story" not in self.tex or self.tex["story"].size != story.get_size():
                import pygame
                data = pygame.image.tobytes(story, "RGBA")
                self._tex("story", story.get_size(), 4, "f1", data, filt=moderngl.LINEAR)
                self.story_key = story_key
            self.tex["story"].use(4)
        else:
            self.dummy_rgba.use(4)
        pr["story"].value = 4
        pr["has_story"].value = story is not None
        pr["csize"].value = (float(W), float(H))
        pr["rect"].value = (-1.0, -1.0, 2.0, 2.0)
        self.out_fbo.use()
        ctx.viewport = (0, 0, OW, OH)
        self.v_compose.render(moderngl.TRIANGLE_STRIP)
        # pass 2: letterboxed into the window
        sw, sh = window_size
        a = aspect or W / H
        if sw / max(sh, 1) > a:
            vh, vw = sh, int(sh * a)
        else:
            vw, vh = sw, int(sw / a)
        ctx.screen.use()
        ctx.viewport = (0, 0, sw, sh)
        ctx.clear(0, 0, 0, 1)
        self.out.filter = (moderngl.LINEAR, moderngl.LINEAR) if smooth else (moderngl.NEAREST, moderngl.NEAREST)
        self.out.use(0)
        self.p_blit["img"].value = 0
        x0, y0 = (sw - vw) / 2, (sh - vh) / 2
        self.p_blit["rect"].value = (x0 / sw * 2 - 1, y0 / sh * 2 - 1, vw / sw * 2, vh / sh * 2)
        self.v_blit.render(moderngl.TRIANGLE_STRIP)

    def snapshot(self):
        """The last composed frame (before letterboxing) as an RGB pygame surface."""
        import pygame
        if self.out is None:
            return None
        w, h = self.out.size
        data = self.out_fbo.read(components=3)
        surf = pygame.image.frombytes(data, (w, h), "RGB")
        return pygame.transform.flip(surf, False, True)
