Play *Tex Murphy: The Pandora Directive* on Windows 10/11 without DOSBox, with the 3D world redrawn on the GPU in 16:9 widescreen. Built from source by GitHub Actions.

**You need your own copy of the game** (e.g. Steam). No game files are included.

### How to use
1. Download `Pandora-windows-x64.zip` below and unzip it anywhere.
2. Run `Pandora\Pandora.exe`. No Python needed; keep the whole `Pandora` folder together (the EXE needs its `_internal` folder).
3. It finds the Steam install itself, or asks once for the game folder (the one with `TEX4.EXE`, for Steam `...\steamapps\common\Tex Murphy 4\TEX4`).

Saves, settings and logs go to a `run` folder next to the EXE; the installed game is never modified. The first start takes a little longer while the renderer's native code is compiled and cached.

### Features
- GPU renderer: walls, floors, objects and sprites redrawn with OpenGL at 2x (default; `--gpu 4` for 4x), perspective-correct, from the game's full-resolution textures
- 16:9 widescreen with a wider field of view; full-screen menus shown whole
- Sound Blaster 16 audio and General MIDI music
- W/A/S/D walking, mouse-look, Alt+Enter fullscreen, F5 smooth/sharp, F3 story overlay (good-guy points, path, dialogue badges)

### Requirements
64-bit Windows 10/11 and a graphics driver with OpenGL 3.3.

Licensed under the PolyForm Noncommercial License 1.0.0 (free for noncommercial use).
