"""Live GPU rendering of the 3D view (--gpu S).

The game keeps rendering its own (widescreen, 1x) frame - video memory, the game's
overlays and the window's overlay detection all stay as they were - unless --gpu-only,
which skips the game's polygon fillers (the GPU draws every face). At the end of every
draw loop the captured draw list is rendered on the GPU at S x the game's resolution;
the widescreen compositor shows that image as the full-resolution pane.
"""
import time

import draw_capture
from gpu_render import GpuRenderer


class GpuView:
    def __init__(self, m, log, scale=2, skip_soft=False, filtered=True):
        self.m, self.log = m, log
        self.S = scale
        self.r = GpuRenderer(filtered=filtered)      # filtered: mipmapped textures, no shimmer
        self.image = None          # last rendered frame (H*S x W*S palette indices)
        self.image_view = None     # (width, height) in game pixels it was rendered for
        self.frames = 0
        self.ms = 0.0
        self.sec_t, self.sec_frames, self.sec_ms = time.perf_counter(), 0, 0.0
        self.cap = draw_capture.DrawCapture(m, log, sink=self.on_frame, skip_soft=skip_soft)
        info = self.r.ctx.info
        log(f"[gpu] {info.get('GL_RENDERER')} / OpenGL {info.get('GL_VERSION')}: 3D view at {scale}x"
            f"{' (game fillers off)' if skip_soft else ''}")

    MAX_FPS = 60          # the window shows at most 60 frames a second: render no more than that

    def on_frame(self, frame, view):
        """A finished draw list. Rendered now if the last render was 1/60 s ago or more, else
        kept as pending and rendered by flush() (the window calls it before each present),
        so the newest frame is always the one shown and the GPU does at most 60 a second."""
        self.pending = (frame, view)
        self.flush()

    pending = None
    last_render = 0.0

    def flush(self):
        """Render the pending draw list if there is one and 1/60 s has passed since the last
        render (else it waits for the next call). -> True when a new image was made."""
        if self.pending is None or time.perf_counter() - self.last_render < 1.0 / self.MAX_FPS:
            return False
        frame, view = self.pending
        self.pending = None
        self.last_render = time.perf_counter()
        self._render(frame, view)
        return True

    def _render(self, frame, view):
        t0 = time.perf_counter()
        w, h = view["pitch"], view["h"]        # vertices are in rendered-buffer pixels
        if not (8 <= w <= 2048 and 8 <= h <= 1024):
            return
        texs = self.cap.frame_textures(frame)
        with self.r.ctx:               # the window may have its own OpenGL context current
            idx = self.r.render(frame, texs, w, h, scale=self.S, palette=bytes(self.m.video.palette),
                                want_index=False)     # the colour image is what is shown
            # the filtered colour image when there is one (else the palette indices)
            self.image = self.r.last_rgb if self.r.last_rgb is not None else idx
        self.image_view = (w, h)
        self.frames += 1
        self.ms += (time.perf_counter() - t0) * 1000
        now = time.perf_counter()
        if now - self.sec_t >= 1.0:
            n = self.frames - self.sec_frames
            self.log(f"[gpu] {n / (now - self.sec_t):.1f} fps, {(self.ms - self.sec_ms) / max(1, n):.2f} ms/frame "
                     f"on the GPU path, {self.r.stats['uploads']} texture uploads, {len(self.r.textures)} cached")
            self.sec_t, self.sec_frames, self.sec_ms = now, self.frames, self.ms
