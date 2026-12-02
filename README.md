# Tex Murphy: The Pandora Directive — GPU / widescreen wrapper

Runs *The Pandora Directive* (1996, DOS) natively on Windows 10/11 without DOSBox, and
redraws its 3D world on the GPU at 2×–4× resolution in 16:9 widescreen.

The game's own `TEX4.EXE` runs in an x86 emulator (Unicorn) with DOS, DPMI, VESA, Sound
Blaster 16 and MPU-401 emulation. The 3D renderer is intercepted at the point where the
game hands each visible surface to its polygon fillers, and the same surfaces are drawn
by OpenGL instead: sharper, perspective-correct, from the game's full-resolution textures.

**You need your own copy of the game** (e.g. the Steam release). No game files are
included in this repository.

![Widescreen, GPU renderer at 2x](docs/screenshots/widescreen-gpu-2x.jpg)

## Features

- **No DOSBox.** The game runs in an emulator built for it; writes go to an overlay
  folder, so the installed game is never modified.
- **GPU renderer** (`--gpu 2`, `3` or `4`). Every wall, floor, object and sprite the game
  draws is captured from its draw list (screen-space polygons, textures, painter's order)
  and rasterised with OpenGL at the chosen scale: perspective-correct texturing, no
  fixed-point wobble. The game's textures carry more detail than its 1× output shows;
  they are mipmapped with trilinear and anisotropic filtering, so they don't shimmer or
  crawl while you move (`--gpu-filter off` gives the game's crisp nearest-texel look).
  It is the default; the game's own polygon fillers are switched off, which makes it faster.
  Checked against the game's own frames in 55 of its 58 3D rooms.
- **Widescreen 16:9.** The 3D view is rendered wider (Hor+, wider field of view), and the
  panel, verb bar and message box are laid out around it. Objects in the side strips can
  be clicked. Full-screen menus (travel map, configuration, credits) are shown whole.
- **Display options in the game's own menu.** Auxiliary Panel → Config → Preferences has a
  DISPLAY panel where the game's window-size and rendering-quality options were (those are
  fixed so the 3D view stays in the frame): resolution 2×/3×/4×, filtered or sharp
  textures, smooth or sharp scaling, widescreen on/off, dynamic movement mode. They are saved in
  `run\settings.json`; widescreen takes effect at the next start.
- **Window drawn on the GPU.** The frame is composed, scaled and letterboxed in a shader.
  F5 switches smooth or sharp scaling; Alt+Enter toggles fullscreen.
- **Sound and music.** Sound Blaster 16 digital audio and General MIDI music through the
  Windows MIDI mapper.
- **Better controls.** W/A/S/D walk (switching to movement mode and back automatically),
  mouse-look with its own sensitivity, smoothed mouse.
- **Dynamic movement mode** (on by default; Preferences → DISPLAY to turn it off). The
  game stays in interactive mode with its cursor: W/A/S/D walk, **hold the right mouse
  button** to look around (the cursor comes back where it was on release), and a quick
  right-click still switches verbs as usual, Ctrl crouches. While in movement mode
  (walking, or after Space) the mouse looks around without the button, and standing still
  returns to interactive mode. The cursor comes back where it was and is hidden while the
  game switches. It only switches where the game itself allows movement mode.
- **Story overlay** (press F3 to hide or show it). Good-guy points and the path flags with
  the ending you would get now (`Path A:1, C:0 (Current B)`), in the top-right corner of
  the 3D view. Every dialogue answer gets a badge: A / B / C (pushes toward that path) and
  +N (good-guy points) for its own effect; `if: ...` (or `?`) when it only applies under a
  condition, e.g. `+2 if: Nilo's wallet returned` on the slot for offering an item;
  `→ C A +2` when the answer itself does nothing but answers further down its branch can
  (unconditionally); and a dash (—) when nothing down that
  branch affects the story.
- **Portable EXE.** `Pandora.exe` finds the Steam installation itself (all Steam
  libraries) or asks for the game folder once, and keeps everything it writes in a
  `run` folder next to itself.

| | |
|---|---|
| ![Movement mode](docs/screenshots/movement-mode.jpg) | ![Warehouse](docs/screenshots/warehouse.jpg) |
| Movement mode, GPU 2× | Another room, GPU 2× |
| ![Travel map](docs/screenshots/travel-map.jpg) | ![1x vs GPU 4x](docs/screenshots/detail-1x-vs-gpu-4x.jpg) |
| Full-screen menus stay whole in widescreen | Game's own 1× (left) vs GPU 4× (right) |

**Dynamic movement mode**

| | |
|---|---|
| ![Interactive mode](docs/screenshots/dynamic-1-interactive.jpg) | ![Right button held](docs/screenshots/dynamic-2-right-button-look.jpg) |
| Interactive mode, cursor on the room | Right button held: the mouse turns the view |
| ![Released](docs/screenshots/dynamic-3-released.jpg) | ![Preferences](docs/screenshots/preferences-display.jpg) |
| Released: interactive again, cursor where it was | The option in Config → Preferences |

## Running

**Packaged:** download `Pandora-windows-x64.zip` from the
[Releases](https://github.com/Replica-/tex4-gpu-pandora-directive/releases) page (or build
it, below), unzip it anywhere and run `Pandora\Pandora.exe`. No Python needed; keep the
whole folder together (the EXE needs its `_internal` folder). The first start
finds the game or asks for its folder (the one with `TEX4.EXE`, for Steam
`...\steamapps\common\Tex Murphy 4\TEX4`); the choice is saved in `run\settings.json`.
Arguments are passed to `run.py`, e.g. `Pandora.exe --gpu 4 --gpu-only` or
`Pandora.exe --game "E:\Games\TEX4"`.

**From source** (Python 3.12, 64-bit):

```powershell
pip install -r requirements.txt
python src\run.py --window --scale 1
```

The GPU renderer (2×, game fillers off) is the default; `--gpu 0` uses the game's own
renderer. `play.cmd` (default), `play-gpu.cmd` and `play-hd.cmd` (the game's own renderer
at 2×) start common setups.

### Controls added by the wrapper

| Key | |
|---|---|
| W / A / S / D | walk from interactive mode: movement mode is entered while a key is held and left when the last one is released (F6 toggles this when dynamic movement mode is off) |
| right mouse button (hold) | look around from interactive mode; on release the game is back in interactive mode with the cursor where it was (dynamic movement mode) |
| right mouse button (click) | the game's own right click (next verb) |
| Ctrl (hold) | crouch (the game's own crouch, C); from interactive mode it switches to movement mode and back like W/A/S/D |
| mouse in movement mode | looks around (turn and tilt), also while walking, no button needed |
| standing still | in movement mode with no key, button or mouse motion for a moment, the game goes back to interactive mode by itself (dynamic movement mode) |
| Q / E | turn |
| Space | the game's own switch between interactive and movement mode |
| mouse | click the window to capture (the pointer stays inside it, so turning never stops at the screen edge), Ctrl+F10 releases |
| F7 / F8 | cursor speed down / up |
| Shift+F7 / Shift+F8 | mouse-look speed down / up |
| Alt+Enter | fullscreen |
| F5 | smooth / sharp scaling |
| F9 | widescreen on / off |
| F3 | story overlay on / off |
| F12 | screenshot (`run\shots`) |

### Options

| Option | |
|---|---|
| `--gpu 2/3/4` | GPU renderer at that scale (default 2; needs widescreen) |
| `--gpu 0` | the game's own renderer instead |
| `--gpu-only off` | keep the game's own polygon fillers running too (by default the GPU draws everything) |
| `--gpu-filter off` | nearest texels like the game instead of filtered, mipmapped textures |
| `--render-scale 2/3` | the game's own renderer at 2×/3× (slower; turns the GPU renderer off) |
| `--widescreen off` | original 4:3 layout |
| `--game DIR` | the game folder (saved for next time) |
| `--record NAME` / `--replay NAME` | deterministic input recording and replay |
| `--capture-draws N` | save N frames of the 3D draw list for offline work (`src\gpu_compare.py`) |

Set `PANDORA_GL=0` to present with the SDL renderer instead of OpenGL.

## Building the EXE

GitHub Actions builds it from source on every push (the zip is kept as a build artifact
of the run) and publishes a release for every tag `v*`
([.github/workflows/build.yml](.github/workflows/build.yml)). To build it yourself:

```powershell
pip install -r requirements.txt
.\build_exe.cmd
```

The result is the folder `dist\Pandora` (about 256 MB: Python, numba, Unicorn and OpenGL
inside). `build_exe.cmd` also copies in the current Visual C++ runtime and turns off
Control Flow Guard for `Pandora.exe` (with it on, Windows kills Unicorn's `longjmp`).
It uses `python` from PATH; set `PYTHON` to use another interpreter.

## How it works

- `src/machine.py`, `dos.py`, `dpmi.py`, `bios.py`, `sound.py`: the emulated PC (one
  numpy-backed guest memory, INT handlers in Python, interrupts injected at
  instruction-count slices so recordings replay exactly).
- `src/native*.py`: the game's hottest software-renderer loops (wall columns, floor spans,
  polygon fillers) reimplemented in numba, validated bit-exact against the original code.
- `src/draw_capture.py`: traps the game's per-face draw call and the end of its draw loop.
- `src/gpu_render.py`, `gpu_live.py`: OpenGL rasteriser for the captured faces
  (affine / perspective polygons, column-major walls and floors, sprites, colour-remap
  shadows, flat fills).
- `src/widescreen.py`: wider 3D view, widescreen layout, cursor mapping.
- `src/gl_present.py`, `window.py`: the window, input, GPU composition.
- `src/gamepath.py`, `pandora_main.py`: game folder detection and the EXE entry point.
- `notes/loader-status.md`: the reverse-engineering notes (memory map, renderer
  internals, everything found on the way).

Headless self-test: `selftest.cmd` (boot, room route, click and walk, sound, determinism).

## License

Source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md): free to
use, change and share for any noncommercial purpose (personal use, hobby projects,
research, education, charities and similar). Commercial use is not permitted.
Copies you share must include the license and its `Required Notice:` line.

This project contains no part of the game. *The Pandora Directive* is © Access Software;
buy it (e.g. on Steam) to play.
