"""Clear the Control Flow Guard flag of an EXE (used by build_exe.cmd on Pandora.exe).

PyInstaller's launcher is built with /guard:cf. With CFG on in the process, longjmp checks
its target, and Unicorn (QEMU's setjmp/longjmp exits from translated code) is killed with a
fast fail (0xC0000409 in VCRUNTIME140). python.exe has CFG off; this makes the EXE match.
"""
import struct
import sys

GUARD_CF = 0x4000


def main(path):
    with open(path, "r+b") as f:
        d = f.read(4096)
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        if d[pe:pe + 4] != b"PE\0\0":
            raise SystemExit(f"{path}: not a PE file")
        off = pe + 24 + 70                      # OptionalHeader.DllCharacteristics
        v = struct.unpack_from("<H", d, off)[0]
        if v & GUARD_CF:
            f.seek(off)
            f.write(struct.pack("<H", v & ~GUARD_CF))
            print(f"{path}: Control Flow Guard off (0x{v:04X} -> 0x{v & ~GUARD_CF:04X})")
        else:
            print(f"{path}: Control Flow Guard already off")


if __name__ == "__main__":
    main(sys.argv[1])
