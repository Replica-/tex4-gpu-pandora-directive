# Loader status (TEX4.EXE)

## Working (2026-11-29)
- The game boots without DOSBox, plays the Access intro, and draws the main game panel
  in VESA 640x480x256. Screenshots are written to `run/shots/` (`python src/run.py`).
- About 2 billion instructions in 33 s (~60 M instructions/s) with timer IRQs delivered.

## How it loads
- TEX4.EXE is a DOS/4GW bound executable. The program's own MZ header is at 0x352A4,
  its LE header at 0x37C3C. LE data-page offsets are relative to that embedded MZ.
- LE object page table: 4-byte entries (24-bit big-endian page number + flags).
  Header offset 0x2C is "bytes on last page" (2097) in LE, not a shift.
- 3 objects, relocated to 0x200000+ with 31,767 fixups (types 2, 6, 7).
- The program runs at ring 3 with flat selectors; INT n is intercepted in Python.
- The Watcom runtime takes the DOS/4G path (INT 21h AX=FF00h returns AL=1).

## Emulated services
- DPMI 0.9 (INT 31h): descriptors, DOS memory, vectors, 0300h real-mode INT, memory.
- DOS (INT 21h): files, find first/next, memory, vectors. Writes go to `run/overlay/`;
  the Steam install is never modified.
- INT 10h incl. VESA 1.2 (banked 64 KiB window), palette; INT 33h mouse (stubs);
  INT 2Fh MSCDEX (one CD drive, D:); PIT/PIC/VGA DAC ports.
- Timer IRQ0 is injected at the PIT rate the game programs (120 Hz).

## Workarounds
- Sound is off: overlay `CONFIG.INI` sets both BoardNum values to 0. The HMI drivers
  (HMIDET.386 / HMIMDRV.386) crashed when they probed ports.

## 3D rooms, frame rate and input (2026-11-29)
- Movement mode (Space) renders 320x200 in mode 13h; interactive mode can render 640x480 SVGA.
- The 3D renderer is NOT frame-capped: frame rate scales with CPU speed
  (~31 fps at 30 M instructions/s, ~1 M instructions per frame). Movement is time-based:
  walking 1 s at 15/30/120 M instr/s ends in about the same place.
- Frame blits (found by watching writes to a screen pixel):
  obj1+0x652D0 copies the view to 0xA0000 (320 wide); obj1+0x65391 is the banked SVGA copy.
  View rect: width 0x2D3A78, height 0x2D3A7C, y 0x2D3A80, x 0x2D3A84; source buffer ptr 0x2D17C4.
  run.py hooks the end of the VGA blit for a frame counter and tear-free presentation.
- Native controls in movement mode: W/A/S/D move; mouse motion turns (x) and tilts (y);
  Up arrow tilts. Cursor position, Q/E/Z and Left/Right arrows do nothing.
- The mouse is polled from the 120 Hz timer ISR at 30 Hz (0x22D9AA gate), via 0x23FF85.
  Patch "mouse60" NOPs that gate: polls at 60 Hz, same total turn per mickey.
- Unicorn caches compiled code: patches must call ctl_remove_cache.
- The texture mapper's idiv (obj1+0x66DDC) faulted once with time-based slices
  (--time-slices, experimental); count-based slices never fault.

## Sound and MIDI (2026-11-29)
- src/sound.py emulates a Sound Blaster 16 (DSP 4.05 at 0x220, IRQ 5 -> INT 0Dh, 16-bit
  DMA 5 / 8-bit DMA 1, both 8237 controllers + page registers, mixer IRQ status) and an
  MPU-401 in UART mode at 0x330. Digital audio is pulled from DMA memory at the playback
  rate (machine clock, so replays stay deterministic), resampled to 44.1 kHz and played
  through sounddevice; MIDI bytes go to the Windows MIDI mapper via winmm.
- The HMI driver (HMIDRV.386) uses 16-bit stereo auto-init at 22050 Hz, 4096-byte blocks.
- Bugs fixed on the way: (1) Unicorn kept compiled code for memory refilled by DOS file
  reads, so HMIDRV.386 (loaded where HMIDET.386 had run) executed stale code; file reads now
  call ctl_remove_cache. (2) The INT hook checked for "CD xx" at a flat address; drivers
  run in segments with a non-zero base. (3) IRQ handlers in another code segment are
  entered through a flat `jmp fword` trampoline.
- Overlay CONFIG.INI now has DIGI BoardNum=3 (SB16) and MIDI BoardNum=12 (MPU-401 GM).
- --wav FILE records the digital output; --mute emulates without playing.

## Bigger 3D view and native renderer loops (2026-11-29)
- The game already supports a full-screen 3D view: number keys 1-7 set the view
  (1 240x180, 2 320x240, 3 400x300, 4 428x324 + panel, 5 480x360, 6 560x420,
  7 640x480 full screen). View rect vars: w 0x2D3A78, h 0x2D3A7C, y 0x2D3A80, x 0x2D3A84.
- SVGA 3D is expensive in emulation: turning at size 4/6/7 ran ~15/10.5/8 fps.
  Profile (instructions): wall column mapper obj1+0x67EC5..0x68073 ~44%, floor/ceiling
  span mapper obj1+0x69E9E..0x6A15C ~25-55%, blit ~2%.
- Guest memory is now one numpy-backed mapping (mem_map_ptr), so native code can access it.
- native.py: the wall column mapper (unrolled x32 movsb loop) runs in numba. Validated
  bit-exact in shadow mode (48k columns, 18M pixels, 0 mismatches). Enabled by patching
  the loop entry with INT F1h (no code hook). Gain: 17.9/11.9/9.0 fps at sizes 4/6/7.
  Recordings store "native"; old recordings replay with it off.
- Floor/ceiling polygons (native_floor.py): the whole row loop from obj1+0x69C29 runs in
  numba (left/right edge stepping with idiv, span setup, perspective span passes with
  carry row stepping) until an edge counter runs out; then the emulator does that row
  (it calls the edge setup routines 0x26A7A2 / 0x26A92F). Patched with INT F2h at the
  loop head. Shadow-validated: 36k rows, 0 mismatches (registers incl. leaked imul high
  halves, all state vars in 0x2D6600..0x2D6840, every pixel). ~130 rows per trap.
- Result: turning at sizes 4/6/7 = 29.9/21.3/17.1 fps (from 15/10.5/8).
- Whole wall segments (native_wall.py): column loop obj1+0x67D10 .. ret 0x680A7 incl. the
  three perspective modes ([0x2D6048]), clipping, v-step idiv. INT F3h over the 7-byte
  `test` at the head (flags emulated when a column is left to the emulator).
  Shadow-validated: 24k columns, 0 mismatches. ~143 columns per trap.
- Result: turning at sizes 4/6/7 = 40.4/27.9/23.4 fps (from 15/10.5/8 originally).
- Third renderer loop still emulated: row loop obj1+0x68142..0x682C0 (5.7k rows in a 2 s
  trace; own jump-table span mapper at [0x2D6220]), probably objects / flat polygons.

## Widescreen (2026-11-29)
- The renderer draws wider than 640 correctly: set view width [0x2D3A78] and pitch
  [0x2D3A74] to 854, centre [0x2D3A54] = 427<<12, right edge [0x2D3A68] = 853<<12, rebuild
  the y*pitch row table at 0x2D3A8C, point [0x2D17C4] at a bigger buffer. Keeping the
  scale constants [0x2D3A5C]/[0x2D3A60] (554<<12 at 640) gives a wider field of view
  (Hor+). Complete frames captured at the SVGA blit entry are clean.
- The game's blit assumes 640-wide rows, so widescreen needs our own compositing.
- Layout mockups: run/shots/widescreen_mockups.png (A: wide view + UI right, B: centred
  view, UI split left/right).
- Hooks added mid-run need ctl_remove_cache on their range (hooks are compiled in).
- Implemented (src/widescreen.py, on by default live; recordings store the setting):
  * The game's view rect (w/h/x/y) is left alone; only pitch, centre, right edge, the
    row table and the buffer pointer change. The SVGA view blit (obj1+0x6533A, via the
    driver table at 0x2D1787) is trapped with INT F4h at obj1+0x6535D: it copies the
    MIDDLE w columns of the wide frame into video memory, so the screen the game sees
    is identical to 4:3 and hotspots/clicks are unchanged (an earlier left-aligned copy
    broke the LOOK click). The full frame is kept for the window.
  * Only a geometry the game has blitted a 3D frame with is widened (from its next
    frame). Widening the stale 320x200 vars at boot broke the voice line.
  * The wide frame goes to a host-only region at 0x05000000 (after the DPMI heap, so
    allocation order is unchanged). Rendering it into the game's own buffer
    ([0x2D17C4] = [0x2BC04C], shared with other data at +0x10000/+0x18000) overran it
    and silenced the LOOK voice line. The pointer is restored when the view goes inactive.
  * Compositor (layout A, 854x480): wide pane at (12,12) with the game's overlays
    (pixels where video memory differs from the frame's middle) on top; if >40% differ
    (a video in the view) the middle is shown alone. Frame sides copied, top/bottom
    strips tiled, right column +214, verb bar and message box lengthened by repeating a
    plain column (x 439 / 359). Other views (sizes 1-7 without the panel) are widened
    in place inside a pillarboxed 640x480; low-res 13h movement stays 4:3.
  * The cursor is the game's own (relative mouse), so it simply follows the layout;
    the side strips are not reachable by it.
  * Cost: turning at size 4 ~37 fps vs ~43 at 4:3. In interactive mode the wider
    frustum makes the game's hotspot pass test ~9x more objects while idle.

## Freeze root cause, controls, presentation (2026-11-29, later)
- The "freeze" was timer phase-locking: a tight game loop (mouse polling with a short
  cli section) whose period divided the fixed 100k-instruction slice, so every interrupt
  attempt landed in the cli section and the timer never got in. Slices are now random
  (50k-150k, seeded) and, when a tick is due with IF=0, short random steps find an
  interruptible point. Recordings store "slice_jitter"; old ones replay with fixed slices.
- Movement-mode flag: byte 0x2C015F (1 = movement, 0 = interactive). W/A/S/D in
  interactive mode tap Space (held 100 ms, alone: the game ignores Space while W is
  held), then send the movement key; 0.3 s after the last release Space goes back. F6.
- Alt+Enter toggles fullscreen; the window uses SDL's GPU-scaled 640x480 surface
  (letterboxed 4:3), F5 switches smooth/sharp filtering.
- Tear-free frames: SVGA frames are snapshotted when the blit's bank switching wraps back
  down (no hook needed); in mode 13h the VGA blit-end hook is attached only while 13h is
  active (one hook costs ~14% in counted mode).

## Camera / freeze (2026-11-29)
- Mouse motion counts are smoothed (half of the pending motion per 60 Hz poll) and
  sensitivity defaults to 1.25x (F7/F8 adjust).
- Freeze guard: if interrupts stay off for >1.5 s the loop logs "[freeze]" (EIPs, stack)
  and re-enables them. The one reported freeze (IF=0 after opening the auxiliary panel)
  was not reproduced headless yet.

## Live default (2026-11-29, after headless testing)
- Live play and recording use counted slices with NO code hooks: ~45 real MIPS
  (vs ~19 with hooks), interrupts land at random instructions like real hardware,
  no asynchronous stops, deterministic. Presentation reads video memory directly
  (no tear-free snapshot, no frame counter); --hooks brings those back.
- Fast mode (below) is now opt-in (--fast). Findings that demoted it:
  * Any asynchronous emu_stop (Unicorn timeout, time slices, our watchdog thread) is
    unsafe: crashes (wild accesses, #DF), and a counted emu_start right after one can hang.
  * Without a watchdog, sync stop points must cover every screen; live sessions kept
    finding uncovered idle loops (timer starved to ~20-50 ticks/s, clicks lost).
  * Delivering ticks always at the same sync point made the dialog loop miss every
    click; random jitter fixed it, but the design kept needing patches.
- selftest.cmd now checks: boot ticks, room route MIPS/ticks/mouse, click + walk from a
  cold boot, and exact-replay determinism. All pass.

## Speed (fast mode, experimental: --fast)
- Unicorn micro-benchmark: 75-85 MIPS with no or ranged hooks; 43 MIPS with
  instruction-count slices; 23 MIPS with count slices + any code hooks (every hook is
  checked on every instruction once counting is on).
- Fast mode: no counting, no Unicorn timeout (on Windows its timer thread join rounds
  each run up to ~15 ms). Emulation stops synchronously, via code hooks, at the game's
  tick-wait spin loops, the idle routine obj1+0x45B7B, the 3D blits, and after INT calls,
  only when a timer tick (and IF=1) or a display frame is due. A watchdog thread stops a
  run after 100 ms without a sync point (rare: once at start-up).
- Result on the same walking route: 85-98 fps typical (up to 220) vs 14-44 with count slices.
- Asynchronous stops (Unicorn timeout / time slices) corrupted state: wild accesses and
  double faults. CPU faults taken through a hook escalate to #DF on the next fault
  (Unicorn never resets old_exception), so faults must be avoided, not handled.
- Recording keeps count slices for determinism (slower while recording).
- Stop points are adaptive: when the watchdog has to stop a run, that address becomes a
  sync point (saved in run/syncpoints.json); points hit > 80k/s are dropped and
  blacklisted. Stops are rate-limited to one per 0.5 ms; ticks are only "due" once the
  game has installed its timer vector; a pending keypress is also a reason to stop.
- Headless suite (selftest.cmd), 2026-11-29: boot 120 ticks/s, 3 watchdog stops in 40 s;
  room route 116 fps average (45-194), mouse ~53 polls/s; exact replays identical.
- --fast-replay (recorded input by game time in fast mode) covers boot and menus, but
  can diverge (a click landed on Help once), so it is not used to reach rooms.

## Tools
- `--record NAME` / `--replay NAME`: deterministic input record/replay (virtual clock).
- `--then probe.json`: scripted input after a replay (keys, mouse motion, patches, CPU speed).
- `xref.py ADDR`: instructions referencing an address. `shotdiff.py`, `contact_sheet.py`.

## Next
- Live window (show the framebuffer) and mouse + keyboard input (INT 33h, IRQ1).
- Then: find the VR renderer for higher-resolution rendering and frame pacing.

## Cursor in the wide view, story overlay (2026-11-29)
- 0x2C015F is the cursor-HIDE counter (inc at 0x242B10), not a movement-mode flag; it is
  1 for a moment on every cursor redraw. 0x2C0160 is 1 in interactive mode, 0 in
  movement mode (window debounces it over 0.3 s).
- The game's cursor (0x2C0167/69, pixels) is the sum of mouse motion, clamped. In
  widescreen interactive mode the window keeps its own canvas cursor; INT F6h at
  obj1+0x40079 (after the motion is added) puts the game's cursor at the mapped
  position, so the game sees a normal move (hover highlights work). Writing the vars
  from outside does not (no hover, stale click).
- Hotspot test 0x25A45D (point -> view coords) is trapped with INT F5h: objects are
  projected with the WIDE centre, so the point is given in wide-view coordinates
  (+107, or the canvas column when the cursor is in a side strip). In a strip the
  game's cursor is parked inside its view and the compositor moves its sprite.
- Redraw request: byte 0x2B218B |= 8 (re-sent every second until a wide frame exists).
- Script bytecode (script_dis.py, by a subagent): interpreter 0x2146D8, opcode table
  0x2B1DA3, PC [0x2E03E0], byte vars 0x2E07B6+i (A=var1, C=var2, points=var 0x20F,
  events var 0x240/0x241), MENU opcodes 0x34/0x79, choice byte 0x2E051C. Menu on screen:
  [0x2B1CCE]!=0, opcode at [0x2E04C8] is 0x34/0x79, PC == [0x2E04C8]+7. Not yet
  verified in a live conversation.

## Higher-resolution 3D rendering (2026-11-29) -- first attempt notes, see the fix below
- --render-scale 2/3 (widescreen.py): pitch/centre/edges/scale x S, row table moved to the
  host region (17 code refs + native_wall.V_ROWOFS), the game's VRAM gets a nearest
  downsample, hotspot x/y scaled. Walls/objects come out crisp, but floors/ceilings turn to
  noise or vanish and some wall columns drop out, also with --native off and also for
  small views (sizes 1/2 at 2x, <= 480 rows). So it is not a table size: the projection
  scale (370 at size 4, 554 at size 7; 2x size 4 = 741) overflows the game's own
  fixed-point floor/wall/clip maths. Turning at 2x was ~12 fps. Default stays 1.
- Ways forward: higher-precision rewrites of the floor/wall span setup (not just the inner
  loops) in native code; or 4 renders per frame with half-pixel centre offsets (needs
  re-running the render routine from the blit trap).
- Mouse: game speed byte [0x2B9F05] (CONFIG MouseSens Low/Med/High = 0/1/2: halves /
  keeps / doubles the motion, cursor and mouse-look). The window now has a separate
  mouse-look multiplier (Shift+F7/F8).

## Higher-resolution 3D rendering works (2026-11-29, later)
- The "overflow" was my row-table move: 8 more instructions read [0x2D3A90] (row table[1]
  = the pitch) and native_floor read the pitch from 0x2D3A90 too. Now patched (17 + 8
  references) and the native loops take the pitch from 0x2D3A74 (bit-exact: the table is
  always y*pitch). With the table moved at 1x the frame is pixel-identical to natives-off.
- Scaling the game's own view setup values by S (centre x/y, projection scale x/y, right
  and bottom edges, row table) renders correctly at 2x/3x; natives shadow-checked at 2x:
  0 mismatches (14k wall columns, 25k floor rows, 14k wall segments).
- Window at S>1: canvas scaled with pygame, the full-resolution frame blitted into the
  pane, overlays (cursor) re-blitted from the base canvas with alpha; presents skipped when
  nothing changed (was 72% of the time).
- Speed at 2x, turning at size 4: ~8 fps. Profile: span mapper 0x268A00-0x268F00 ~30%
  (unrolled movsb with carry row stepping, entered from the row loop 0x68142..0x682C0 via
  [0x2D6220], ~11%), 0x269640-0x269840 ~10%, 0x266D80-0x266FC0 ~10%. Native versions of
  these are the next speed-up.

## More renderer loops in native code (2026-11-29, latest)
- native_poly.py, all shadow-validated bit-exact at 1x and 2x (vars + pixels per row):
  1. textured polygons / objects: head obj1+0x68142, body 0x681E3, spans via 0x2D6220
     (transparent/opaque x forward/backward v), INT F7/F8.
  2. perspective polygons (u/z, v/z, 1/z per edge, one divide per row): head 0x69169,
     body 0x69274, spans via 0x2D6550 (16-bit fraction stepping), INT FA/FB.
  3. perspective-correct polygons (divide every 16 px): head 0x66B21, body 0x66C5E,
     blocks via 0x2D5F20, INT FC/FD.
  Each trap runs rows until an edge counter is about to run out; that row (edge setup
  0x68F23/0x69011, 0x698D0/0x69A4A, 0x6768A/0x67817) goes back to the emulator untouched.
- 3D buffer clear (rep stosd at obj1+0x65295/0x652B0/0x652CD) -> INT F9 numpy fill. At
  render scale S the game's count covers only h rows of the S*h-row buffer: now S*h.
- Turning at size 4: 1x 37 -> ~75 fps, 2x 8 -> ~30-35 fps.
- Left: a sibling of loop 3 at obj1+0x670DC (spans 0x674C0..0x67680, probably transparent)
  and the per-vertex projection/clipping around obj1+0x6C080..0x6C1C0.
- selftest click+walk: waits 3 s after Space before walking (under the parallel load the
  mode switch took longer than 1.5 s and the W press was missed).

## WASD fix, 4th polygon loop (2026-11-29, latest+1)
- WASD misfires: the mode flag lags the Space tap (and was debounced 0.3 s), so a second
  movement key soon after the first sent another Space (back to interactive), and a key
  pressed while returning to interactive went out without its Space. Now each tap records
  the mode it asks for (window.mode_request); in_movement_mode() returns that until the
  game shows it (max 1 s), and taps queue behind a pending tap instead of overlapping.
- Loop 3t: obj1+0x670DC (head) / 0x67219 (body), identical to loop 3 except transparent
  spans (lodsb; skip 0) via the table 0x2D5F60. INT FE/EF. Bit-exact in shadow at 2x.
- Turning at size 4: 1x ~82 fps, 2x ~32-42 fps.
- Vanishing doors: not reproduced (30-frame walk at 2x; 4:3 vs widescreen frames match).

## Objects vanishing in the widescreen side strips (2026-11-29)
- Per-object visibility obj1+0x6E269 (object list [0x2F6314]): level view -> bounding
  sphere vs a 45 degree cone (|x| - r > z + r culls), wide enough. Tilted view ([0x2D1605]
  != 0, i.e. mouse-look up/down while walking) -> 8 bounding-box corners through
  obj1+0x6E222: visible if 1.75*|x| <= z, a hard-coded 30 degree half-angle = the 4:3
  view. Objects (doors, the nightstand and lamp) lying wholly in a side strip were culled.
- Patch "widecull" (patches.py), applied by widescreen._install: 0.75*|x| (~53 degrees).
  A/B at the same camera: the nightstand/lamp in the left strip appear only with it.
- Draw order itself is a static BSP/leaf order (0x26DDCC builds the list at 0x2EE594,
  insertion-sorted per leaf by a reference depth; draw loops 0x25A8E1 / 0x25A99C) and was
  not the cause.

## GPU renderer (2026-11-29)
- All 3D surfaces go through one draw list: obj1+0x5A8E1 (tilted view) / 0x5A992 (level
  view) walk the list at 0x2EE594 (count [0x2F630C], 8-byte entries -> face record) in
  painter's (BSP leaf) order. Face record: +8 flags (&3 = visible; 0x10 = transparent for
  type 0; 1 = sprite colour remap), +0x10 material type, +0x1C vertex count, +0x20 screen
  vertex array, +0x24 texture index (12-byte entries at 0x2ED48C), +0x38 sprite rect count.
  Each face is drawn by `call [type*4 + table]` with esi = {count, verts, ?, texture}:
  level table 0x2D1625, tilted table 0x2D166D (clipped pieces re-dispatched at 0x66262).
- Vertices (20 bytes, already projected and clipped): x, y 20.12 pixels of the rendered
  buffer, z depth (16.16, larger = farther), u, v 16.16 texels. Textures: +0 row length,
  +4 rows, +0xC row offset table, pixels; most are large per-surface images.
  Types 3 (walls), 7/8 and 16/17 (floors/ceilings) store textures column-major (u = row).
- Types 1/2 in the level view are sprite lists (0x6626C): screen-aligned rects scaled from
  an anchor: cam = scale x/y, offset x/y (16.16), anchor A (x; u at +0x10), anchor B (y at
  +4; v at +0x14); rects of 0x20 bytes (x, y, ?, flags, u0, v0, u1, v1). Variants: opaque,
  texel-0 transparent (rect flag 0x10), and colour remap of the screen through a 256-byte
  table (face flag 1: shadows).
- draw_capture.py traps the three call sites (INT E0-E2) and the loop end (`xor ecx,ecx`,
  INT E3/E4), gpu_render.py rasterises the list with moderngl into an R8UI index target
  (perspective-correct via w = z, nearest texels, painter's order, no depth buffer),
  gpu_live.py renders every frame and the widescreen compositor shows it as the pane.
- Checked against the game's own frames (gpu_compare.py, 40 frames, level and tilted
  views): ~90% of pixels match within a 3x3 neighbourhood; the rest is sub-texel sampling
  (pixel centres + exact perspective vs the game's affine spans / 16-px blocks).
- --capture-draws N writes frames (draw list, textures, software frame, palette) to
  run/draws for offline work.
- Live: --gpu 2/3/4 (needs widescreen; the game renders at 1x and the GPU pane replaces the
  full-resolution frame in the compositor; Widescreen.OS = pane scale). --gpu-only skips
  the game's fillers (the clip wrapper for tilted types 1/2 still runs); the game's buffer
  then holds only the clear colour, which keeps overlay detection working. play-gpu.cmd.
- Turning benchmark (same cold-boot route, 2x, RTX 3080; fps swings with the view):
  software --render-scale 2: 24-123 fps; --gpu 2: 21-110; --gpu 2 --gpu-only: 35-144.
  GPU path 2-7 ms/frame (mostly Python: per-face INT traps, texture checksums), the
  same at 4x. Presentation (hi-res canvas in pygame) takes ~40% of wall time now.
- Next: move face capture + vertex expansion into numba, present the pane with the GPU
  directly (skip the pygame scale/blit), texture filtering options; types 4/11/12/15
  were not seen in the rooms tested (check other rooms with --capture-draws).

## GPU renderer: all rooms (2026-11-29, later)
- Room number = byte 330 of GAMES/SAVEGAME.000 (loaded at boot): rooms.py copies the
  overlay to run/ov_rooms/rNN with that byte changed, boots, enters, walks/turns/tilts and
  captures draw lists (run/draws_roomNN); `rooms.py --report` compares GPU vs game per room
  (run/shots/rooms_cmp_NN.png). --talk N answers an opening conversation first.
- More material types: 4 = transparent wall (twin of the wall renderer 0x6B34C; tilted
  table maps it to the transparent perspective filler), 11 = colour-remap polygon (dst =
  table[dst], table = the texture's first 256 bytes; 0x6BB64), 15 = flat fill with the
  texture's first pixel (0x6E49C), 12 = nothing (table entry is a ret).
- Bug fixed: copy_framebuffer into an integer texture read zeros, so every remap (type 11,
  sprite shadows) came out black; now blitted fbo -> texture-backed fbo.
- Result: 55 of the 58 rooms with an R##VR.AP captured (all but 4 Chandler Ave., 26, 47:
  they open with a conversation / no 3D view reachable by the blind route). No unknown
  types. Near-match (3x3) per room 71-99% mean; every low score inspected (66, 69, 8, 3,
  ...) is sampling noise on high-frequency textures, visually identical.
- --gpu 2 --gpu-only, widescreen, ~70 s walk/turn/tilt in rooms 1, 9, 40: no errors,
  frames correct, GPU path 26-37 fps median. LOOK at the bed under --gpu-only still plays
  the voice line (hotspot clicks unaffected by skipping the game's fillers).

## Presentation on the GPU (2026-11-29, latest)
- gl_present.py: the window is an OpenGL display (pygame OPENGL + moderngl). Pass 1 builds
  the frame at canvas x S in a shader: canvas indices (854x480 or 640x480 / 320x200),
  the full-resolution pane where the canvas equals the game's 1x pane frame (same overlay
  rule as before: cursor and text keep their own pixels), palette lookup, story overlay
  (RGBA, re-uploaded only when it changes). Pass 2 letterboxes it into the window, linear
  or nearest (F5). Fullscreen recreates the window and presenter.
- The GPU renderer keeps its own standalone context; both sides activate theirs (`with
  ctx:`) since moderngl does not switch contexts itself.
- Fallback: the old SDL-renderer path (headless dummy driver, PANDORA_GL=0, or if OpenGL
  fails). PANDORA_HIDDEN=1 opens the GL window hidden (tests); probe winshots read the
  composed frame (window.snapshot()).
- Same turning route, --gpu 2 --gpu-only: presentation 31-40% -> 5-6% of wall time,
  3D fps 43-174 -> 61-343. 4:3, --render-scale 2 and --gpu 4 checked by screenshot.

## EXE, menus, keyboard, fullscreen (2026-11-29, latest)
- build_exe.cmd: PyInstaller folder build dist\Pandora\Pandora.exe (~256 MB; src\*.py shipped
  as data so numba can cache). pandora_main.py: defaults to --window --scale 1 --gpu 2
  --gpu-only, PANDORA_RUN = <exe>\run or the project's run folder, crash.txt + message box.
  Two fixes were needed: (1) a package brought MSVCP140.dll 14.40 -> the System32 VC
  runtime is copied in; (2) PyInstaller's launcher has Control Flow Guard on, and CFG kills
  Unicorn's longjmp (fast fail 0xC0000409 in VCRUNTIME140) -> pe_nocfg.py clears the flag
  (python.exe has it off). faulthandler "access violation" in mem_map_ptr is a handled
  first-chance exception, not the crash.
- Keyboard with --gpu-only: IRQ1 was only injected in slices without a timer tick; with
  long slices (GPU work inside the game loop) a tick was due every slice and keys starved
  (game stopped seeing keys). A scancode that waited one slice now goes first ("kbd_fair",
  stored in recordings; old recordings replay with the old rule).
- Menus: full-screen 640x480 screens (configuration, credits, travel) shown while the 3D
  view was still set up were cut into the widescreen panel layout. Widescreen.layout()
  now checks the panel's static frame (left border, strip at x 441-451) against one learnt
  from a 3D frame; no match -> whole screen pillarboxed (and the cursor mapping follows).
- Fullscreen: with an OPENGL display pygame keeps reporting the first surface size; the
  picture was drawn at 1708x960 into a 2560x1440 screen. window_size() uses
  get_window_size(); fullscreen asks for the desktop size.

## Forced view settings, IRQ trampoline fix (2026-11-29, v0.1.1)
- Settings block (memory diff between two CONFIG.INIs): 0x2B9F01 movement-mode window size
  (0-9 = sizes 1-0), 0x2B9F05 mouse speed, 0x2B9F06 rendering quality (0 low, 2 high).
  Low quality runs movement mode in 320x200 VGA: no GPU frame there, and with the game's
  fillers off the view was black (the Steam CONFIG.INI ships Rendering=Low, WindowSize=7).
  Widescreen.force_view (live and new recordings) keeps size 4 / high every loop pass,
  swallows F2-F4 and, in movement mode, 1-0, and blanks those two option groups on the
  configuration screen's Preferences tab (recognised by a checksum of its title rows) and
  ignores clicks there.
- IRQ trampoline (machine.FAR_JMP) for handlers in another code segment read its far
  pointer through DS: when the sound driver's IRQ arrived while the game had DS loaded
  with a small selector (video memory, base 0xA0000), #GP at 0x00F10020 ("CPU exception
  13", seen opening the configuration screen; intermittent). Now `jmp fword ptr cs:[ptr]`.

## Filtered textures (2026-11-29, v0.1.3)
- "Wobbling" textures: the game's textures have more texels than the screen has pixels, so
  nearest sampling shimmers as the view moves. gpu_render now writes two attachments:
  palette indices (nearest, as before: the colour-remap effects and gpu_compare use them)
  and colour from textures converted through the palette (premultiplied alpha, index 0
  transparent), mipmapped, trilinear + 16x anisotropic. Cached per texture and palette
  crc. The window shows the colour image in the pane (GL presenter: bigc; SDL path: RGB
  surface). Type 0 polygons are perspective-correct too (was affine like the game; ~2% of
  pixels change). --gpu-filter off restores nearest texels. ~6 ms/frame at 2x offline.
