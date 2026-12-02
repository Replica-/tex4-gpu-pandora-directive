"""Run TEX4.EXE in the emulated DOS/4GW environment.

  python run.py                         headless run, screenshots every 5 s
  python run.py --window                play in a window
  python run.py --window --record walk  play and record input as "walk"
  python run.py --replay walk --profile replay "walk" headless, deterministic
"""
import argparse
import datetime
import os
import struct
import time
from collections import Counter

from le_parse import parse_le
from machine import Machine, sel, IDX_DATA
from dpmi import Dpmi
import dos as dos_mod
from dos import Dos
import bios
from session import Recorder, Player

RUN_DIR = os.environ.get("PANDORA_RUN") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run")
REC_DIR = os.path.join(RUN_DIR, "recordings")

DEFAULT_PATCHES = ("mouse60", "animpace", "cursorhide", "nativexform", "nativefaces",
                   "nativedrawlist", "nativeclip", "nativepick")

PSP_SEG = 0x1000
ENV_SEG = 0x1010


class Log:
    def __init__(self, path, echo=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.f = open(path, "w", encoding="utf-8", buffering=1)   # line-buffered: survives hangs
        self.echo = echo
        self.lines = 0

    def __call__(self, msg):
        self.lines += 1
        self.f.write(msg + "\n")
        if self.echo:
            print(msg)


def build_psp_env(m: Machine, program=r"C:\TEX4\TEX4.EXE", tail=""):
    env = b"COMSPEC=C:\\COMMAND.COM\0PATH=C:\\\0DOS4G=QUIET\0\0" + struct.pack("<H", 1) + program.encode() + b"\0"
    m.write(ENV_SEG << 4, env)
    env_sel = m.new_selector(ENV_SEG << 4, 0xFFF)
    psp = bytearray(256)
    psp[0:2] = b"\xCD\x20"
    struct.pack_into("<H", psp, 2, 0x9FFF)
    struct.pack_into("<H", psp, 0x2C, env_sel)
    t = tail.encode()[:126]
    psp[0x80] = len(t)
    psp[0x81:0x81 + len(t)] = t
    psp[0x81 + len(t)] = 0x0D
    m.write(PSP_SEG << 4, psp)
    return m.new_selector(PSP_SEG << 4, 0xFF), env_sel


def write_profile(path, m, samples, timeline, title=""):
    total = sum(samples.values()) or 1
    obj1 = m.obj_load.get(1, 0)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{title}\nsamples: {total} (one EIP sample per slice)\n\n")
        f.write("Hot 64-byte code regions:\n")
        for addr, n in samples.most_common(40):
            f.write(f"  0x{addr:08X}  obj1+0x{addr - obj1:06X}  {100 * n / total:5.1f}%\n")
        f.write("\nPer-second timeline (game clock): time, game loops/s, 3D frames/s, video mode, MIPS, last file, hottest\n")
        for row in timeline:
            t, loops, banks, mode, mips, last, top = row
            f.write(f"  {t:7.1f}s  {loops:6.1f} loops/s  {banks:6.1f} 3D fps  {mode:>5}  {mips:6.1f} MIPS  {last or '-':14s} 0x{top:08X}\n")
        calls = m.mouse.get("calls", {})
        f.write("\nINT 33h calls: " + ", ".join(f"{k:04X}h x{v}" for k, v in sorted(calls.items())) + "\n")


def _ensure_story_data(game_dir):
    """The story overlay's data (run/dialogue_effects.json) is made from the game's scripts."""
    out = os.path.join(RUN_DIR, "dialogue_effects.json")
    if os.path.exists(out):
        try:                                    # every choice point (older files: story ones only)
            import json as _json
            with open(out, encoding="utf-8") as f:
                d = _json.load(f)
            if d.get("choice_points_total") == len(d.get("choice_points", [])):
                return
        except (OSError, ValueError):
            pass
    try:
        import script_dis
        script_dis.GAME_DIR, script_dis.OUT_JSON = game_dir, out
        import sys as _sys
        saved = _sys.argv
        _sys.argv = ["script_dis", "--all"]
        try:
            script_dis.main()
        finally:
            _sys.argv = saved
    except Exception as e:                      # the overlay is optional
        print(f"[story] could not make {out}: {e!r}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=0, help="instruction budget (0 = none)")
    ap.add_argument("--trace", action="store_true", help="record recent EIPs (slow)")
    ap.add_argument("--echo", action="store_true", help="print the log as it is written")
    ap.add_argument("--slice", type=int, default=100_000, help="instructions between interrupt checks")
    ap.add_argument("--seconds", type=float, default=None, help="time limit (game clock); default 60 headless")
    ap.add_argument("--shot-every", type=float, default=None, help="game seconds between screenshots (0 = off)")
    ap.add_argument("--window", action="store_true", help="open a live game window with input")
    ap.add_argument("--scale", type=int, default=2, help="window scale factor")
    ap.add_argument("--profile", action="store_true", help="sample EIPs and write run/profile.txt")
    ap.add_argument("--profile-from", type=float, default=0, help="start sampling at this game time (s)")
    ap.add_argument("--record", metavar="NAME", help="record input (implies --window, deterministic)")
    ap.add_argument("--replay", metavar="NAME", help="replay a recording headless (deterministic)")
    ap.add_argument("--vips", type=float, default=30e6, help="virtual instructions per second (deterministic mode)")
    ap.add_argument("--then", metavar="JSON", help="after the replay ends, run scripted input steps (probe)")
    ap.add_argument("--tag", default="probe", help="name prefix for probe screenshots")
    ap.add_argument("--timeslice-us", type=int, default=3000,
                    help="slice length in microseconds for real-time (non-recording) play")
    ap.add_argument("--patch", action="append", default=[], help="apply a named patch (see patches.py)")
    ap.add_argument("--no-default-patches", action="store_true", help="run the game unpatched")
    ap.add_argument("--no-frame-hooks", action="store_true", help="disable the 3D frame counter hooks")
    ap.add_argument("--divide-guard", action="store_true",
                    help="pre-check renderer divides in Python (slow; only needed if faults appear)")
    ap.add_argument("--safe-inject", action="store_true",
                    help="never inject interrupts while EIP is inside the 3D renderer")
    ap.add_argument("--watch-code-writes", action="store_true", help="count writes into the code object (slow)")
    ap.add_argument("--fast", action="store_true",
                    help="experimental fast mode (sync stop points + watchdog); not reliable yet")
    ap.add_argument("--count-live", action="store_true", help="(default now) counted slices in live play")
    ap.add_argument("--hooks", action="store_true", help="keep code hooks in live play / recording (frame counter, tear-free frames)")
    ap.add_argument("--no-code-hooks", action="store_true", help="no code hooks at all (count mode speed test)")
    ap.add_argument("--no-learned", action="store_true", help="fast mode: ignore and do not learn sync points")
    ap.add_argument("--no-idle-point", action="store_true", help="fast mode: no sync point at the idle routine")
    ap.add_argument("--then-at", type=float, default=None,
                    help="start the --then script at this game time in a normal (non-replay) run")
    ap.add_argument("--max-sync-hits", type=float, default=400_000,
                    help="fast mode: drop a learned sync point hit more often than this per second")
    ap.add_argument("--fast-replay", action="store_true",
                    help="replay a recording in fast mode, applying input by game time (not exact)")
    ap.add_argument("--fallback-ms", type=float, default=30,
                    help="fast mode: watchdog stops a run with no synchronous stop for this long")
    ap.add_argument("--time-slices", action="store_true",
                    help="experimental: time-based slices in live play (crashed the renderer once)")
    ap.add_argument("--count-frames", action="store_true",
                    help="count writes to a mid-screen pixel in mode 13h (true frame rate; slower)")
    ap.add_argument("--native", choices=["off", "shadow", "on"], default="on",
                    help="native (numba) renderer loops: off, shadow (validate), on")
    ap.add_argument("--widescreen", choices=["on", "off"], default=None,
                    help="wider 3D view (854x480 window) with the UI around it; default on live, recorded setting on replay")
    ap.add_argument("--render-scale", type=int, default=None, choices=[1, 2, 3],
                    help="render the 3D view at 2x/3x the game's resolution (widescreen only; ~30-35 fps turning at 2x); default 1")
    ap.add_argument("--gpu", type=int, default=None, choices=[0, 2, 3, 4],
                    help="draw the 3D view on the GPU at 2x/3x/4x (widescreen only; the game renders at 1x); "
                         "default 2 in the window, 0 = the game's own renderer")
    ap.add_argument("--gpu-only", nargs="?", const="on", default=None, choices=["on", "off"],
                    help="with --gpu: skip the game's own polygon fillers (faster; default on in the window); "
                         "--gpu-only off keeps them running")
    ap.add_argument("--gpu-filter", choices=["on", "off"], default=None,
                    help="with --gpu: mipmapped, filtered textures (no shimmer while moving; default on); "
                         "off = nearest texels like the game")
    ap.add_argument("--capture-every", type=int, default=4, metavar="K", help="with --capture-draws: every Kth frame")
    ap.add_argument("--capture-draws", type=int, default=0, metavar="N",
                    help="write N frames of the 3D draw list + software frame to run/draws (GPU renderer work)")
    ap.add_argument("--game", metavar="DIR", help="the game folder (with TEX4.EXE); default: found or asked for")
    ap.add_argument("--mute", action="store_true", help="emulate sound hardware but play nothing")
    ap.add_argument("--wav", help="write the digital audio output to this WAV file instead of the speakers")
    ap.add_argument("--overlay", help="use this folder as the write overlay instead of run/overlay")
    ap.add_argument("--hang-dump", type=float, default=0,
                    help="dump all Python stacks and exit if still running after this many seconds")
    args = ap.parse_args()
    import gamepath
    if args.game:
        g = gamepath.normalise(args.game)
        if not g:
            raise SystemExit(f"no TEX4.EXE with the game's data in {args.game}")
        st = gamepath.load_settings(RUN_DIR); st["game_dir"] = g; gamepath.save_settings(RUN_DIR, st)
        os.environ["PANDORA_GAME"] = g
    game_dir = gamepath.find_game_dir(RUN_DIR, interactive=bool(args.window or args.record))
    if not game_dir:
        raise SystemExit("The Pandora Directive (TEX4.EXE) was not found; pass --game DIR")
    os.environ["PANDORA_GAME"] = game_dir
    dos_mod.set_game_dir(game_dir)
    GAME_EXE = os.path.join(game_dir, "TEX4.EXE")
    _ensure_story_data(game_dir)
    if args.overlay:
        dos_mod.OVERLAY_ROOT = os.path.abspath(args.overlay)
    if args.hang_dump:
        import faulthandler
        faulthandler.dump_traceback_later(args.hang_dump, exit=True)

    if args.record:
        args.window = True
    # Live play and recording: counted slices with no code hooks (2.3x faster than with
    # hooks, and no asynchronous stops). --hooks keeps the frame counter / tear-free frames.
    if (args.window or args.record) and not args.replay and not args.fast and not args.hooks:
        args.no_code_hooks = True
    deterministic = bool(args.record or (args.replay and not args.fast_replay))
    # Live play and new recordings get the smoothing patches unless told otherwise;
    # replays use exactly the patches their recording was made with.
    if not args.replay and not args.no_default_patches and not args.patch:
        args.patch = list(DEFAULT_PATCHES)
    if args.seconds is None:
        args.seconds = 0 if (args.window or args.replay) else 60
    if args.shot_every is None:
        args.shot_every = 0 if args.window else 5

    player = None
    if args.replay:
        suffix = f"_{args.tag}" if args.then else ""
        player = Player(os.path.join(REC_DIR, args.replay), os.path.join(RUN_DIR, "replay_overlay" + suffix))
        dos_mod.OVERLAY_ROOT = os.path.join(RUN_DIR, "replay_overlay" + suffix)
        if not args.fast_replay:
            args.vips = player.meta["vips"]
            args.slice = player.meta["slice"]
        recorded = player.meta.get("patches", [])
        # exact replays must match the recording; fast replays may add patches
        args.patch = sorted(set(recorded) | set(args.patch)) if args.fast_replay else recorded
        if not args.fast_replay:
            args.native = player.meta.get("native", "off")    # must match the recording
            if args.widescreen is None:
                args.widescreen = player.meta.get("widescreen", "off")
    # the choices made on the configuration screen (window options, run/settings.json)
    saved = gamepath.load_settings(RUN_DIR) if not (player and not args.fast_replay) else {}
    if args.widescreen is None:
        args.widescreen = "on" if saved.get("widescreen", True) else "off"
    scale_asked = args.render_scale is not None and args.render_scale > 1
    if args.render_scale is None:
        args.render_scale = player.meta.get("render_scale", 1) if (player and not args.fast_replay) else 1
    exact_replay = bool(player and not args.fast_replay)
    interactive = bool((args.window or args.record) and not exact_replay and not args.capture_draws)
    if args.gpu is None:
        # GPU renderer by default in the window, unless the game's own renderer was asked
        # to scale; replays use what their recording used
        args.gpu = player.meta.get("gpu", 0) if exact_replay else (
            int(saved.get("gpu_scale", 2)) if interactive and not scale_asked else 0)
    if args.gpu_filter is None:
        args.gpu_filter = "on" if saved.get("gpu_filter", True) else "off"
    if args.gpu_only is None:
        args.gpu_only = bool(player.meta.get("gpu_only")) if exact_replay else interactive
    else:
        args.gpu_only = args.gpu_only == "on"
    if args.gpu and args.widescreen != "on":
        args.gpu = 0                   # the GPU pane lives in the widescreen compositor
    if args.gpu:
        args.render_scale = 1          # the game renders at 1x; the GPU does the resolution

    log = Log(os.path.join(RUN_DIR, f"log_{args.tag}.txt" if args.then else "log.txt"), echo=args.echo)
    blob = open(GAME_EXE, "rb").read()
    img = parse_le(blob)
    m = Machine(log=log)
    m.load_le(img, blob)
    import patches
    patches.apply(m, args.patch, log)
    psp_sel, env_sel = build_psp_env(m)
    dpmi = Dpmi(m, log)
    dos = Dos(m, dpmi, psp_sel, log)
    bios.install(m, dpmi, log)
    import sound
    headless = os.environ.get("SDL_VIDEODRIVER") == "dummy" or not (args.window or args.record)
    sb, mpu, audio, midi = sound.install(m, log, audio_enabled=not headless and not args.mute,
                                         midi_enabled=not headless and not args.mute, wav_path=args.wav)
    # mouse smoothing: on for live play and new recordings; exact replays match their recording
    m.mouse["smooth"] = player.meta.get("smooth", False) if (player and not args.fast_replay) else True

    executed = 0
    # clock = base_t + (executed - base_exec) / vips; a probe may change vips mid-run
    clk = {"base_t": 0.0, "base_exec": 0, "vips": args.vips}

    rt = {"on": False, "slice_us": args.timeslice_us}

    def go_realtime():
        """Switch to wall-clock time and time-based slices (fast, not deterministic)."""
        base_t = m.clock()
        w0 = time.perf_counter()
        m.clock = lambda: base_t + (time.perf_counter() - w0)
        rt["on"] = True
        log("[clock] real-time mode: wall clock, time-based slices")

    def go_wallcount():
        """Wall clock but exact instruction-count slices (how live play ran before)."""
        base_t = m.clock()
        w0 = time.perf_counter()
        m.clock = lambda: base_t + (time.perf_counter() - w0)
        log("[clock] wall clock with count slices")

    watchdog = {"started": None, "fired": 0}

    def watchdog_loop():
        # Safety net only: stop a run that has gone args.fallback_ms without reaching a
        # synchronous stop point (asynchronous stops are risky, so this should be rare).
        limit = args.fallback_ms / 1000
        while True:
            time.sleep(0.01)
            s = watchdog["started"]
            if s is not None and time.perf_counter() - s > limit:
                watchdog["fired"] += 1
                watchdog["started"] = None
                m.mu.emu_stop()

    def go_fast():
        """Wall clock, no instruction counting; stop only at synchronous points."""
        import threading
        go_realtime()
        rt["fast"] = True
        threading.Thread(target=watchdog_loop, daemon=True).start()
        from unicorn.x86_const import UC_X86_REG_EFLAGS
        rd = m.mu.reg_read

        def due():
            t = m.clock()
            if t >= m.due_present:
                return True
            if t < m.quiet_until:          # rate limit: at most one stop per 0.5 ms
                return False
            # timer ticks and keypresses only help if the CPU can take an interrupt now
            if not rd(UC_X86_REG_EFLAGS) & 0x200:
                return False
            if (t >= m.due_tick and 0x08 in dpmi.pm_vectors) or (bool(scan_source) and not m.kbd["full"]):
                m.quiet_until = t + 0.0005
                return True
            return False
        m.sync_due = due
        log("[clock] fast mode: synchronous stops at spin loops, frame ends and INT calls")

    def set_vips(v):
        clk["base_t"] = m.clock()
        clk["base_exec"] = executed
        clk["vips"] = v
        log(f"[clock] virtual CPU now {v / 1e6:.0f} M instructions per game second")

    if deterministic:
        m.clock = lambda: clk["base_t"] + (executed - clk["base_exec"]) / clk["vips"]
        dos.fixed_start = datetime.datetime(1996, 6, 1, 12, 0, 0)

    recorder = None
    if args.record:
        recorder = Recorder(os.path.join(REC_DIR, args.record), dos_mod.OVERLAY_ROOT,
                            {"vips": args.vips, "slice": args.slice, "patches": args.patch, "smooth": True, "slice_jitter": True,
                             "native": args.native, "widescreen": args.widescreen,
                             "render_scale": args.render_scale, "gpu": args.gpu,
                             "gpu_only": bool(args.gpu and args.gpu_only), "kbd_fair": True,
                             "force_view": True})

    # The 3D view is drawn off-screen, then copied to video memory by one of two blit
    # routines (found by tracing writes to the screen). Hooking them gives a cheap
    # frame counter and lets the window show only completed frames (no tearing).
    from unicorn import UC_HOOK_CODE
    obj1 = m.obj_load[1]
    BLIT_VGA_DONE = obj1 + 0x65334     # after the 320x200 copy loop
    BLIT_SVGA_START = obj1 + 0x65394   # banked 640x480 copy (counted at entry)
    # 3D renderer code range (blits + texture mappers); see notes
    renderer_lo, renderer_hi = obj1 + 0x65000, obj1 + 0x6B000
    # Synchronous stop points for fast mode: the game's tick-wait spin loops and the
    # end of each 3D frame. (0x2304D2 is a counting loop, not a wait: excluded.)
    import spinloops
    spin = [a for a in spinloops.find(m, img) if a != obj1 + 0x304D2] + [obj1 + 0x4FF0F]
    if not args.no_idle_point:
        spin.append(obj1 + 0x45B7B)    # menu/interactive idle routine (~63k calls/s), no tick read
    if not args.no_code_hooks:
        m.add_sync_points(spin)        # the blit hooks above double as sync points
    # Learned sync points: places the watchdog had to interrupt in earlier sessions.
    import json
    sp_path = os.path.join(RUN_DIR, "syncpoints.json")
    learned = {"points": [], "blacklist": []}
    if os.path.exists(sp_path):
        with open(sp_path, encoding="utf-8") as f:
            learned.update(json.load(f))
    if not args.no_learned and not args.no_code_hooks:
        m.add_sync_points([obj1 + o for o in learned["points"]])
    code_lo, code_hi = obj1, obj1 + img.objects[0].virt_size

    def save_learned():
        with open(sp_path, "w", encoding="utf-8") as f:
            json.dump({"points": sorted(set(learned["points"])),
                       "blacklist": sorted(set(learned["blacklist"]))}, f, indent=1)

    def learn_point(addr):
        off = addr - obj1
        if args.no_learned or not (code_lo <= addr < code_hi) or off in learned["blacklist"] or addr in m.sync_hooks:
            return
        if renderer_lo <= addr < renderer_hi:
            return    # never hook inside the 3D renderer: every hit would cost frame time
        m.add_sync_points([addr])
        learned["points"].append(off)
        save_learned()
        log(f"[fast] learned sync point obj1+0x{off:X}")
    m.due_tick = m.due_present = float("inf")
    m.quiet_until = 0.0
    if args.divide_guard:
        import divsites
        n = m.guard_divides(divsites.find(m, img, renderer_lo, renderer_hi))
        log(f"[cpu] guarding {n} renderer divides against overflow")
    m.video.frames_3d = 0
    m.video.frame_snapshot = None

    m.resume_skip = None

    def sync_here(uc, addr):
        if m.sync_due is not None and m.sync_due():
            m.sync_stops += 1
            m.resume_skip = addr      # resuming here re-fires this hook: ignore that once
            uc.emu_stop()

    def on_vga_blit_done(uc, addr, size, _ud):
        if m.resume_skip == addr:
            m.resume_skip = None
            return
        m.video.frames_3d += 1
        m.video.frame_snapshot = m.read(0xA0000, 64000)
        sync_here(uc, addr)    # frame end is also a synchronous stop point in fast mode

    def on_svga_blit(uc, addr, size, _ud):
        if m.resume_skip == addr:
            m.resume_skip = None
            return
        m.video.frames_3d += 1
        sync_here(uc, addr)
    if not args.no_frame_hooks and not args.no_code_hooks:
        m.mu.hook_add(UC_HOOK_CODE, on_vga_blit_done, None, BLIT_VGA_DONE, BLIT_VGA_DONE)
        m.mu.hook_add(UC_HOOK_CODE, on_svga_blit, None, BLIT_SVGA_START, BLIT_SVGA_START)

    m.code_writes = Counter()
    if args.watch_code_writes:
        # measurement only (slow): who writes into the code object, and where
        from unicorn import UC_HOOK_MEM_WRITE
        from unicorn.x86_const import UC_X86_REG_EIP as _EIP
        code_lo, code_hi = obj1, obj1 + img.objects[0].virt_size

        def on_code_write(uc, access, addr, size, value, _ud):
            m.code_writes[(uc.reg_read(_EIP), addr & ~0xFFF)] += 1
        m.mu.hook_add(UC_HOOK_MEM_WRITE, on_code_write, None, code_lo, code_hi)

    import widescreen            # before the native loops: it may move the row table
    ws = widescreen.Widescreen(m, dpmi, log, enabled=args.widescreen == "on",
                               scale=args.render_scale if args.widescreen == "on" else 1)
    m.widescreen = ws
    # the 3D view stays in the panel frame at high quality (see Widescreen.force_view);
    # recordings made before this replay without it
    ws.force_view = (not exact_replay) or bool(player.meta.get("force_view"))
    if ws.force_view and ws.enabled:
        ws.install_sync()
    nat = None
    if args.native != "off":
        import native
        nat = native.NativeRenderer(m, log, mode=args.native)
    if args.gpu:
        import gpu_live
        try:
            ws.gpu = gpu_live.GpuView(m, log, scale=args.gpu, skip_soft=args.gpu_only,
                                      filtered=args.gpu_filter == "on")
        except Exception as e:               # no usable OpenGL 3.3: the game's own renderer
            if exact_replay:
                raise
            log(f"[gpu] unavailable ({e!r}); using the game's own renderer")
            print(f"GPU renderer unavailable ({e}); using the game's own renderer")
            args.gpu, args.gpu_only = 0, False
    elif args.capture_draws:
        import draw_capture
        m.draw_capture = draw_capture.DrawCapture(m, log, frames=args.capture_draws, every=args.capture_every,
                                                  out_dir=os.path.join(RUN_DIR, "draws" if not args.then else f"draws_{args.tag}"))
    m.frame_writes = 0
    if args.count_frames:
        from unicorn import UC_HOOK_MEM_WRITE
        probe_addr = 0xA0000 + 320 * 100 + 160      # centre pixel of a 320x200 screen

        m.frame_writers = Counter()

        def on_frame_write(uc, access, addr, size, value, _ud):
            m.frame_writes += 1
            m.frame_writers[uc.reg_read(X86_EIP)] += 1
        from unicorn.x86_const import UC_X86_REG_EIP as X86_EIP
        m.mu.hook_add(UC_HOOK_MEM_WRITE, on_frame_write, None, probe_addr, probe_addr)

    if args.trace:
        m.enable_trace()
    eip = m.start_ring3(m.entry, m.stack_top, ds=sel(IDX_DATA), es=psp_sel)

    win = None
    if args.window:
        from window import GameWindow
        os.environ.setdefault("PANDORA_RUN", RUN_DIR)       # the window saves its options there
        win = GameWindow(m, scale=args.scale)
        win.smooth_filter = bool(saved.get("smooth", True))
        win.dynamic_move = bool(saved.get("dynamic_move", True))
        win._caption()
        m.window = win
        if recorder:
            win.set_status("RECORDING")
            win.ws_toggle_ok = False

    shots_dir = os.path.join(RUN_DIR, "shots")
    os.makedirs(shots_dir, exist_ok=True)
    wall0 = time.perf_counter()
    next_shot = args.shot_every
    shot_n = 0
    next_tick = 0.0
    next_present = 0.0
    ticks_delivered = 0
    slice_index = 0
    reason = None
    samples = Counter()
    timeline = []
    sec_start, sec_wall, sec_polls, sec_banks, sec_exec = 0.0, wall0, 0, 0, 0
    sec_samples = Counter()
    sec_frames3d = 0
    fallback_stops = 0
    import random
    if_off = {"since": None, "eips": [], "recoveries": 0}
    vga_hook = [None]
    tstat = {"emu": 0.0, "present": 0.0, "t0": time.perf_counter(), "ex0": 0}
    # Slice jitter: on for live play and new recordings; exact replays follow their recording.
    slice_jitter = player.meta.get("slice_jitter", False) if (player and not args.fast_replay) else True
    slice_rng = random.Random(4321)
    jitter_rng = random.Random(1234)
    no_jitter = {BLIT_VGA_DONE, BLIT_SVGA_START}
    diag ={"runs": 0, "sync0": 0, "ticks0": 0, "stop_eips": []}
    scan_source = player.scan_queue if player else (win.scan_queue if win else [])
    kbd_fair = player is None or bool(player.meta.get("kbd_fair"))
    script = None
    if args.then:
        from probe_script import ProbeScript
        script = ProbeScript(args.then, m, scan_source, shots_dir, args.tag)
        script.set_vips = set_vips
        script.go_realtime = go_realtime
        if win is not None and not os.environ.get("PANDORA_STILL"):
            # scripted keys and motion are not window input: "standing still" would take
            # every scripted Space straight back to interactive mode
            win.STILL = float("inf")
        script.go_fast = go_fast
        script.go_wallcount = go_wallcount
    if not deterministic and args.fast:
        go_fast()     # experimental: fastest, but needs async watchdog stops (unreliable)
    elif not deterministic and args.time_slices:
        go_realtime()   # experimental: faster, but crashed the renderer once (see notes)
    elif not deterministic:
        # live play: wall clock, but exact instruction-count slices (safe)
        _w0 = time.perf_counter()
        m.clock = lambda: time.perf_counter() - _w0

    while not args.count or executed < args.count:
        if rt.get("fast"):
            stops_before = m.sync_stops
            watchdog["started"] = time.perf_counter()
            reason = m.run(eip, count=0, timeout_us=0)   # no Unicorn timeout thread (15 ms joins on Windows)
            watchdog["started"] = None
            stop_eip = m.reg("eip")
            if not reason and m.sync_stops != stops_before and stop_eip not in no_jitter:
                # Jitter: real interrupts land at random instructions. Always delivering
                # them at the same sync point made the game's click handling miss every
                # press, so run a short random stretch (exact count) before injecting.
                # Not at the 3D frame-end stops: there it only delays ticks.
                saved = m.sync_due
                m.sync_due = None
                watchdog["started"] = time.perf_counter()   # counted runs hung once: guard them too
                reason = m.run(stop_eip, count=jitter_rng.randint(50, 3000))
                for _ in range(8):           # land with interrupts enabled if we can
                    if reason or m.reg("eflags") & 0x200:
                        break
                    reason = m.run(m.reg("eip"), count=500)
                watchdog["started"] = None
                m.sync_due = saved
            diag["runs"] += 1
            if len(diag["stop_eips"]) < 5000:
                diag["stop_eips"].append(m.reg("eip"))
            if not reason and m.sync_stops == stops_before:
                fallback_stops += 1
                if fallback_stops <= 20:
                    log(f"[clock] fallback timeout stop at 0x{m.reg('eip'):08X}")
                # An asynchronous stop may leave CPU state (lazy flags) unsettled; run a
                # few counted instructions to reach a clean boundary before any
                # register read/write or interrupt injection.
                saved = m.sync_due
                m.sync_due = None
                reason = m.run(m.reg("eip"), count=20)
                m.sync_due = saved
                learn_point(m.reg("eip"))
        elif rt["on"]:
            reason = m.run(eip, count=0, timeout_us=rt["slice_us"])
        else:
            # Randomized slice length: with a fixed length, a tight game loop whose period
            # divides the slice put every interrupt attempt at the same loop position,
            # which could be an interrupts-off spot forever (timer starved: the "freeze").
            n = slice_rng.randint(args.slice // 2, args.slice * 3 // 2) if slice_jitter else args.slice
            _t = time.perf_counter()
            reason = m.run(eip, count=n)
            tstat["emu"] += time.perf_counter() - _t
            executed += n
            # A tick is due but interrupts are off here: take short random steps until an
            # interruptible point (normally a few dozen instructions away).
            if not reason and slice_jitter and m.clock() >= next_tick and 0x08 in dpmi.pm_vectors:
                for _ in range(32):
                    if reason or m.reg("eflags") & 0x200:
                        break
                    k = slice_rng.randint(1, 300)
                    reason = m.run(m.reg("eip"), count=k)
                    executed += k
        if reason:
            break
        if rt["on"] or rt.get("fast"):
            executed += args.slice   # nominal in real-time mode (true count is not tracked)
        slice_index += 1
        ws.update()
        eip = m.reg("eip")
        # Without code hooks, attach the VGA frame-end hook only while mode 13h is active
        # (tear-free 320x200 frames; SVGA frames are detected from bank switches for free).
        if args.no_code_hooks:
            vga_now = m.video.vesa_mode is None and m.video.mode == 0x13
            if vga_now and vga_hook[0] is None:
                vga_hook[0] = m.mu.hook_add(UC_HOOK_CODE, on_vga_blit_done, None, BLIT_VGA_DONE, BLIT_VGA_DONE)
                # hooks are compiled in: drop already-translated code so the hook fires
                m.mu.ctl_remove_cache(BLIT_VGA_DONE & ~0xFFF, (BLIT_VGA_DONE + 0x1000) & ~0xFFF)
            elif not vga_now and vga_hook[0] is not None:
                m.mu.hook_del(vga_hook[0])
                vga_hook[0] = None
                m.video.frame_snapshot = None
        now = m.clock()

        if args.profile and now >= args.profile_from:
            b = eip & ~0x3F
            samples[b] += 1
            sec_samples[b] += 1

        if now - sec_start >= 1.0:
            span = now - sec_start
            wall = time.perf_counter()
            polls = m.mouse["calls"].get(0x000B, 0) + m.mouse["calls"].get(0x0003, 0)
            loops = (polls - sec_polls) / span / 2   # the game polls AX=3 and AX=0Bh once per loop
            banks = (m.video.bank_switches - sec_banks) / span
            fps3d = (m.video.frames_3d - sec_frames3d) / span
            mips = (executed - sec_exec) / max(wall - sec_wall, 1e-6) / 1e6
            top = sec_samples.most_common(1)[0][0] if sec_samples else 0
            mode = "13h" if m.video.vesa_mode is None and m.video.mode == 0x13 else (
                f"{m.video.vesa_mode:X}h" if m.video.vesa_mode is not None else f"{m.video.mode:X}h")
            timeline.append((round(now, 1), round(loops, 1), round(fps3d, 1), mode, round(mips, 1), dos.last_open, top))
            if True:
                stop_where = Counter(diag["stop_eips"]).most_common(3)
                log(f"[sec] {now:6.1f}s runs={diag['runs']} sync_stops={m.sync_stops - diag['sync0']} "
                    f"ticks={ticks_delivered - diag['ticks0']} IF={(m.reg('eflags') >> 9) & 1} "
                    f"stops at: " + ", ".join(f"0x{a:08X}x{n}" for a, n in stop_where))
                el = time.perf_counter() - tstat["t0"]
                log(f"[time] emulator {100 * tstat['emu'] / el:.0f}%  present {100 * tstat['present'] / el:.0f}%  other {100 - 100 * (tstat['emu'] + tstat['present']) / el:.0f}%  MIPS {(executed - tstat['ex0']) / el / 1e6:.1f}  frames {m.video.svga_frames}  in/out {m.io_count}"
                    f"  3D fps {(ws.copies - tstat.get('copies0', 0)) / el:.1f}")
                tstat["copies0"] = ws.copies
                tstat.update(emu=0.0, present=0.0, t0=time.perf_counter(), ex0=executed)
                diag.update(runs=0, sync0=m.sync_stops, ticks0=ticks_delivered, stop_eips=[])
                # drop learned points that fire too often (each hit is a Python call)
                for a, n in list(m.sync_hits.items()):
                    if n / span > args.max_sync_hits and (a - obj1) in learned["points"]:
                        m.remove_sync_point(a)
                        learned["points"].remove(a - obj1)
                        learned["blacklist"].append(a - obj1)
                        save_learned()
                        log(f"[fast] dropped hot sync point obj1+0x{a - obj1:X} ({n / span:.0f}/s)")
                    elif a in m.sync_hits:
                        m.sync_hits[a] = 0
            if win:
                win.set_status(("RECORDING  " if recorder else "") +
                               f"3D {fps3d:.0f} fps, {mips:.0f} MIPS")
            sec_start, sec_wall, sec_polls, sec_exec = now, wall, polls, executed
            sec_banks = m.video.bank_switches
            sec_frames3d = m.video.frames_3d
            sec_samples = Counter()

        # Freeze guard: interrupts off for >1.5 s means the game is waiting for an interrupt
        # it can never get. Log where it is, then re-enable interrupts to recover.
        if m.reg("eflags") & 0x200:
            if_off["since"] = None
            if_off["eips"].clear()
        else:
            if if_off["since"] is None:
                if_off["since"] = now
            if len(if_off["eips"]) < 200:
                if_off["eips"].append(eip)
            if now - if_off["since"] > 5.0:     # last resort only; slice jitter should prevent it
                top = Counter(if_off["eips"]).most_common(5)
                esp_now = m.reg("esp")
                stack = [m.r32(m.lin(m.reg("ss"), esp_now + 4 * i)) for i in range(12)]
                log(f"[freeze] interrupts off for {now - if_off['since']:.1f}s; EIPs: "
                    + ", ".join(f"0x{a:08X}x{n}" for a, n in top)
                    + f"; ESP=0x{esp_now:08X} stack: " + " ".join(f"{v:08X}" for v in stack)
                    + f"; last DOS file {dos.last_open}; kbd queue {len(scan_source)}")
                m.set(eflags=m.reg("eflags") | 0x200)
                if_off["since"] = None
                if_off["eips"].clear()
                if_off["recoveries"] += 1

        # Timer: deliver IRQ0 at the programmed PIT rate.
        period = m.pit["reload"] / 1193182
        injected = False
        in_renderer = args.safe_inject and (renderer_lo <= eip < renderer_hi)
        # A scancode that already waited behind a timer tick goes first: when slices take
        # long (GPU rendering inside the game loop) a tick is due in every slice, and the
        # keyboard would never get its turn. Old recordings replay without this rule.
        kbd_first = (kbd_fair and scan_source and not m.kbd["full"] and m.kbd.get("waited", 0) > 0
                     and 0x09 in dpmi.pm_vectors)
        if now >= next_tick and 0x08 in dpmi.pm_vectors and not in_renderer and not kbd_first:
            cs, off = dpmi.pm_vectors[0x08]
            new_eip = m.inject_interrupt(cs, off)
            if new_eip is not None:
                eip = new_eip
                injected = True
                ticks_delivered += 1
                next_tick = max(next_tick + period, now - 4 * period)
        # Keyboard: one scancode per IRQ1.
        if not injected and not in_renderer and scan_source and not m.kbd["full"] and 0x09 in dpmi.pm_vectors:
            cs, off = dpmi.pm_vectors[0x09]
            m.kbd["data"] = scan_source[0]
            m.kbd["full"] = True
            new_eip = m.inject_interrupt(cs, off)
            if new_eip is not None:
                eip = new_eip
                scan_source.pop(0)
                m.kbd["waited"] = 0
            else:
                m.kbd["full"] = False
        elif injected and scan_source and not m.kbd["full"]:
            m.kbd["waited"] = m.kbd.get("waited", 0) + 1
        m.w32(0x46C, m.ticks())
        # Sound Blaster: play DMA data for the elapsed time, then deliver its IRQ
        sb.advance(now)
        if sb.irq_pending and not injected and sb.vector in dpmi.pm_vectors:
            cs, off = dpmi.pm_vectors[sb.vector]
            new_eip = m.inject_interrupt(cs, off)
            if new_eip is not None:
                eip = new_eip
                injected = True
                sb.irq_pending = False
                sb.irqs_delivered = getattr(sb, "irqs_delivered", 0) + 1
        if rt.get("fast"):
            # next moment we need control back: a timer tick or a display frame
            m.due_tick = next_tick
            m.due_present = (now + max(0.0, next_present - time.perf_counter())) if win else float("inf")

        # Input: live window (optionally recorded) or replayed events, at this slice.
        if script is not None and not script.active and not player and args.then_at is not None \
                and now >= args.then_at and script.i < 0:
            script.start(slice_index, now)
        if script is not None and script.active:
            if script.step(slice_index, now):
                reason = "probe script finished"
                break
        elif player and args.fast_replay:
            player.apply_time(now, m.mouse)
            if now >= player.end_time:
                if script is not None:
                    script.start(slice_index, now)
                else:
                    reason = "end of recording (fast replay)"
                    break
        elif player:
            player.apply(slice_index, m.mouse)
            if slice_index >= player.meta["end_slice"]:
                if script is not None:
                    script.start(slice_index, now)
                else:
                    reason = "end of recording"
                    break
        if win and not (player and not args.fast_replay):   # live window (also during probe scripts)
            wall = time.perf_counter()
            if deterministic:
                # keep the virtual clock near real time while recording
                ahead = now - (wall - wall0)
                if ahead > 0.002:
                    time.sleep(ahead)
                    wall = time.perf_counter()
            if wall >= next_present:
                next_present = wall + 1 / 60
                win.pump()
                if recorder:
                    recorder.record(slice_index, m.mouse, win.new_scans)
                win.new_scans.clear()
                _t = time.perf_counter()
                win.present()
                tstat["present"] += time.perf_counter() - _t
                if win.shot_requested:
                    win.shot_requested = False
                    m.video.save_png(os.path.join(shots_dir, f"window{shot_n:03d}.png")); shot_n += 1
                if win.closed:
                    reason = "window closed"
                    break

        if args.shot_every and now >= next_shot:
            next_shot = now + args.shot_every
            if m.video.save_png(os.path.join(shots_dir, f"shot{shot_n:03d}.png")):
                shot_n += 1
        if args.seconds and now > args.seconds:
            reason = f"time limit {args.seconds}s"
            break

    dt = time.perf_counter() - wall0
    if args.watch_code_writes:
        total = sum(m.code_writes.values())
        print(f"writes into code object: {total} over {m.clock():.1f}s game time")
        pages = Counter()
        for (e, p), n in m.code_writes.items():
            pages[p] += n
        print("  hottest written pages:", ", ".join(f"0x{p:08X} x{n}" for p, n in pages.most_common(6)))
        print("  top writers:", ", ".join(f"0x{e:08X}->0x{p:08X} x{n}" for (e, p), n in m.code_writes.most_common(8)))
    if args.count_frames:
        print("frame pixel writers:", ", ".join(f"0x{a:08X} x{n}" for a, n in m.frame_writers.most_common(6)))
    if recorder:
        recorder.close(slice_index)
        print(f"recording saved: {recorder.folder} ({slice_index} slices)")
    if args.profile:
        title = f"replay {args.replay}" if args.replay else ("record " + args.record if args.record else "live run")
        prof_path = os.path.join(RUN_DIR, f"profile_{args.tag}.txt" if args.then else "profile.txt")
        write_profile(prof_path, m, samples, timeline, title)
        print(f"profile: {prof_path}")
    if m.video.save_png(os.path.join(shots_dir, "last.png")):
        print(f"screenshot: {os.path.join(shots_dir, 'last.png')}")
    print(f"timer ticks delivered: {ticks_delivered}, instructions ~{executed:,}, game time {m.clock():.1f}s")
    print(f"stopped after {dt:.2f}s: {reason or 'instruction budget used'}")
    eip = m.reg("eip")
    print(f"EIP=0x{eip:08X} CS={m.reg('cs'):04X} DS={m.reg('ds'):04X} ES={m.reg('es'):04X} SS={m.reg('ss'):04X}")
    print("  " + " ".join(f"{r}={m.reg(r):08X}" for r in ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp")))
    print("\n".join(m.disasm(eip - 2 if reason and "INT" in reason else eip, 6)))
    if args.trace:
        print("recent EIPs:", " ".join(f"{a:08X}" for a in list(m.trace)[-16:]))
    if m.unknown_ports:
        print("unhandled ports:", ", ".join(f"{d} 0x{p:X} x{n}" for (d, p), n in sorted(m.unknown_ports.items())))
    print(f"log: {os.path.join(RUN_DIR, 'log.txt')} ({log.lines} lines)")
    log.f.close()
    print(f"sound: {getattr(sb, 'irqs_delivered', 0)} SB IRQs delivered, {midi.sent} MIDI messages ({midi.notes} note-ons)")
    if nat:
        print(nat.summary())
    audio.close()
    midi.close()
    if win:
        win.close()


if __name__ == "__main__":
    main()
