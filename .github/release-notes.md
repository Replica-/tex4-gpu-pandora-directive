Play *Tex Murphy: The Pandora Directive* on Windows 10/11 without DOSBox, with the 3D world redrawn on the GPU in 16:9 widescreen. Built from source by GitHub Actions.

**You need your own copy of the game** (e.g. Steam). No game files are included.

### New in v0.1.5
- **Ctrl crouches** (the game's own crouch); from interactive mode it switches to movement mode and back, like W/A/S/D.
- **Standing still** in movement mode goes back to interactive mode by itself (dynamic movement mode).
- The cursor comes back where it was after movement mode, is hidden while the game switches, and is no longer drawn in two pieces at the edge of the verb bar and message box in widescreen.
- GPU renderer: see-through floor objects (e.g. the rubbish in the alley) no longer have a black box around them, and see-through objects have soft outlines that don't shimmer while you move.

### New in v0.1.4
- **Dynamic movement mode** (on by default; Config → Preferences to turn it off): the game stays in interactive mode, W/A/S/D walk, holding the right mouse button looks around, a quick right-click still switches verbs. In movement mode the mouse looks around without a button.
- The captured mouse pointer stays inside the window, so turning never stops at the screen edge or loses the mouse.
- Faster 3D: about 160 frames a second (was about 100), batched GPU drawing and native vertex, face and draw-list stages.
- Near-instant switching between interactive and movement mode with W/A/S/D.
- 3D world animations paced by game time, not frame rate; the cursor in the GPU view comes from the game's own cursor buffers.

### How to use
1. Download `Pandora-windows-x64.zip` below and unzip it anywhere.
2. Run `Pandora\Pandora.exe`. No Python needed; keep the whole `Pandora` folder together (the EXE needs its `_internal` folder).
3. It finds the Steam install itself, or asks once for the game folder (the one with `TEX4.EXE`, for Steam `...\steamapps\common\Tex Murphy 4\TEX4`).

Saves, settings and logs go to a `run` folder next to the EXE; the installed game is never modified. The first start takes a little longer while the renderer's native code is compiled and cached.

### Features
- GPU renderer: walls, floors, objects and sprites redrawn with OpenGL at 2x (default; `--gpu 4` for 4x), perspective-correct, from the game's full-resolution textures
- 16:9 widescreen with a wider field of view; full-screen menus shown whole
- Sound Blaster 16 audio and General MIDI music
- W/A/S/D walking, right-button mouse-look, Alt+Enter fullscreen, F5 smooth/sharp, F3 story overlay (good-guy points, path, dialogue badges)

### Requirements
64-bit Windows 10/11 and a graphics driver with OpenGL 3.3.

Licensed under the PolyForm Noncommercial License 1.0.0 (free for noncommercial use).
