"""Self-check of a built Pandora.exe without the game (used by the CI build).

Imports every module the game uses, compiles a numba function, and runs a few
instructions in Unicorn on numpy-backed memory with an interrupt hook (the path that
crashed with an old VC runtime or Control Flow Guard on). Writes the result to
<run>/smoketest.txt; the exit code is 0 when everything passed.
"""
import os
import sys
import traceback


def run_checks(out):
    import numpy as np
    out.append(f"python {sys.version.split()[0]}, numpy {np.__version__}")
    for mod in ("machine", "dos", "dpmi", "bios", "sound", "native", "native_poly", "native_floor",
                "native_wall", "widescreen", "draw_capture", "gpu_render", "gpu_live", "gl_present",
                "window", "story", "gamepath", "script_dis", "patches", "probe_script", "run"):
        __import__(mod)
    out.append("imports: ok")
    import native_poly as npl
    assert npl.mulsh16(3 << 16, 5 << 16) == 15 << 16
    out.append("numba: ok")
    from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_PROT_ALL, UC_HOOK_INTR
    from unicorn import x86_const as X
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    raw = np.zeros(0x20000 + 0x1000, dtype=np.uint8)
    skip = (-raw.ctypes.data) % 0x1000
    mem = raw[skip:skip + 0x20000]
    mu.mem_map_ptr(0, 0x20000, UC_PROT_ALL, mem.ctypes.data)
    code = bytes([0xB8, 0x07, 0, 0, 0,       # mov eax, 7
                  0xCD, 0x21,                # int 21h  (hook: eax += 1)
                  0x40,                      # inc eax
                  0xF4])                     # hlt
    mem[0x1000:0x1000 + len(code)] = np.frombuffer(code, dtype=np.uint8)
    hits = []

    def on_int(uc, intno, _ud):
        hits.append(intno)
        uc.reg_write(X.UC_X86_REG_EAX, uc.reg_read(X.UC_X86_REG_EAX) + 1)

    mu.hook_add(UC_HOOK_INTR, on_int)
    mu.reg_write(X.UC_X86_REG_ESP, 0x8000)
    mu.emu_start(0x1000, 0x1000 + len(code) - 1)
    eax = mu.reg_read(X.UC_X86_REG_EAX)
    assert hits == [0x21] and eax == 9, (hits, eax)
    out.append("unicorn: ok")
    import pygame
    out.append(f"pygame {pygame.version.ver}: ok")
    import moderngl
    out.append(f"moderngl {moderngl.__version__}: ok (no OpenGL context in this check)")


def main(run_dir):
    out = []
    ok = True
    try:
        run_checks(out)
    except BaseException:
        ok = False
        out.append("FAILED:\n" + traceback.format_exc())
    out.append("PASS" if ok else "FAIL")
    with open(os.path.join(run_dir, "smoketest.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return 0 if ok else 1
