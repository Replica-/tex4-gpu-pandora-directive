"""Parse the LE (Linear Executable) image embedded in TEX4.EXE (DOS/4GW bound).

Offsets in the LE header are relative to the LE header, except the data pages
offset, which is relative to the start of the file.
"""
import struct
from dataclasses import dataclass, field

LE_SIG_OFFSET_DEFAULT = 0x37C3C  # found by scanning for b"LE\0\0"

# Fixup source types (low nibble of the source byte)
FIX_BYTE = 0x0
FIX_SEL16 = 0x2
FIX_PTR1616 = 0x3
FIX_OFF16 = 0x5
FIX_PTR1632 = 0x6
FIX_OFF32 = 0x7
FIX_REL32 = 0x8


@dataclass
class LEObject:
    index: int
    virt_size: int
    base_addr: int          # preferred base (fixups make the image relocatable)
    flags: int
    page_map_index: int     # first entry in the object page table (1-based)
    page_count: int

    @property
    def readable(self): return bool(self.flags & 0x1)
    @property
    def writable(self): return bool(self.flags & 0x2)
    @property
    def executable(self): return bool(self.flags & 0x4)
    @property
    def big(self): return bool(self.flags & 0x2000)

    @property
    def flags_str(self):
        s = "".join(c for c, on in (("R", self.readable), ("W", self.writable), ("X", self.executable)) if on)
        return (s or "-") + (" 32" if self.big else " 16")


@dataclass
class LEPage:
    number: int     # 1-based page number in the data pages area
    flags: int      # 0 = legal physical page


@dataclass
class Fixup:
    page: int           # 0-based index into the module page table
    src_off: int        # signed offset within the page
    src_type: int       # FIX_*
    target_obj: int     # 1-based object number
    target_off: int


@dataclass
class LEImage:
    le_off: int
    data_pages_off: int
    page_size: int
    last_page_bytes: int
    eip_obj: int
    eip: int
    esp_obj: int
    esp: int
    objects: list = field(default_factory=list)
    pages: list = field(default_factory=list)
    fixups: list = field(default_factory=list)
    unsupported_fixups: int = 0

    def page_file_range(self, page_number: int):
        """File offset and length for a 1-based page number."""
        start = self.data_pages_off + (page_number - 1) * self.page_size
        length = self.last_page_bytes if page_number == len(self.pages) else self.page_size
        return start, length


def find_embedded_mz(data: bytes, le_off: int) -> int:
    """Offset of the MZ header whose e_lfanew points at le_off (0 if the LE is not embedded)."""
    for x in range(le_off - 0x40, -1, -2):
        if data[x:x + 2] == b"MZ" and struct.unpack_from("<I", data, x + 0x3C)[0] == le_off - x:
            return x
    return 0


def parse_le(data: bytes, le_off: int = LE_SIG_OFFSET_DEFAULT) -> LEImage:
    if data[le_off:le_off + 2] != b"LE":
        raise ValueError(f"no LE signature at 0x{le_off:X}")

    # 2s sig, B byte order, B word order, I format level, H cpu, H os, I module version,
    # then 29 dwords from module flags (offset 16) through data pages offset (offset 128).
    (
        _sig, byte_order, word_order, _fmt, _cpu, _os, _ver,
        _mod_flags, num_pages, eip_obj, eip, esp_obj, esp, page_size, last_page_bytes,
        _fixup_size, _fixup_ck, _loader_size, _loader_ck,
        obj_tab_off, obj_count, obj_page_tab_off, _obj_iter_off,
        _res_tab_off, _res_count, _res_name_off, _entry_tab_off,
        _mod_dir_off, _mod_dir_count, fixup_page_off, fixup_rec_off,
        _imp_mod_off, _imp_mod_count, _imp_proc_off, _page_ck_off,
        data_pages_off,
    ) = struct.unpack_from("<2sBBIHHI" + "I" * 29, data, le_off)
    if byte_order or word_order:
        raise ValueError("unexpected byte/word order")

    # In a DOS/4GW bound executable the program's own MZ+LE file is appended to the
    # extender stub. The data pages offset is relative to that embedded MZ header.
    mz_base = find_embedded_mz(data, le_off)
    img = LEImage(le_off, mz_base + data_pages_off, page_size, last_page_bytes, eip_obj, eip, esp_obj, esp)
    img.mz_base = mz_base

    for i in range(obj_count):
        o = le_off + obj_tab_off + i * 24
        vsize, base, oflags, pm_index, pm_count, _ = struct.unpack_from("<6I", data, o)
        img.objects.append(LEObject(i + 1, vsize, base, oflags, pm_index, pm_count))

    # LE object page table: 4 bytes per entry, 24-bit big-endian page number + flags byte.
    for i in range(num_pages):
        o = le_off + obj_page_tab_off + i * 4
        b0, b1, b2, fl = data[o:o + 4]
        img.pages.append(LEPage((b0 << 16) | (b1 << 8) | b2, fl))

    # Fixup page table: num_pages + 1 dwords, offsets into the fixup record table.
    fpt = struct.unpack_from(f"<{num_pages + 1}I", data, le_off + fixup_page_off)
    rec_base = le_off + fixup_rec_off
    for page in range(num_pages):
        p, end = rec_base + fpt[page], rec_base + fpt[page + 1]
        while p < end:
            src = data[p]; tflags = data[p + 1]; p += 2
            src_type = src & 0x0F
            is_list = bool(src & 0x20)
            if is_list:
                count = data[p]; p += 1
            else:
                (src_off,) = struct.unpack_from("<h", data, p); p += 2

            ttype = tflags & 0x03
            if ttype != 0:
                # Imports or entry-table targets: none expected (import module count is 0).
                raise ValueError(f"unsupported fixup target type {ttype} on page {page}")
            if tflags & 0x40:
                (tobj,) = struct.unpack_from("<H", data, p); p += 2
            else:
                tobj = data[p]; p += 1
            toff = 0
            if src_type != FIX_SEL16:
                if tflags & 0x10:
                    (toff,) = struct.unpack_from("<I", data, p); p += 4
                else:
                    (toff,) = struct.unpack_from("<H", data, p); p += 2
            if tflags & 0x04:  # additive value (not expected for internal targets)
                p += 4 if tflags & 0x20 else 2

            offsets = []
            if is_list:
                for _ in range(count):
                    (so,) = struct.unpack_from("<h", data, p); p += 2
                    offsets.append(so)
            else:
                offsets.append(src_off)

            for so in offsets:
                if src_type in (FIX_BYTE, FIX_SEL16, FIX_PTR1616, FIX_OFF16, FIX_PTR1632, FIX_OFF32, FIX_REL32):
                    img.fixups.append(Fixup(page, so, src_type, tobj, toff))
                else:
                    img.unsupported_fixups += 1
    return img


def summarize(img: LEImage) -> str:
    from collections import Counter
    kinds = Counter(f.src_type for f in img.fixups)
    lines = [
        f"LE header at 0x{img.le_off:X}, page size {img.page_size}, pages {len(img.pages)}, last page {img.last_page_bytes} bytes",
        f"EIP: object {img.eip_obj} + 0x{img.eip:X}; ESP: object {img.esp_obj} + 0x{img.esp:X}",
        f"fixups: {len(img.fixups)} ({', '.join(f'type {k}: {v}' for k, v in sorted(kinds.items()))}), unsupported {img.unsupported_fixups}",
        "Objects:",
    ]
    for o in img.objects:
        lines.append(
            f"  #{o.index}: base=0x{o.base_addr:08X} size=0x{o.virt_size:08X} {o.flags_str} "
            f"pages {o.page_map_index}..{o.page_map_index + o.page_count - 1}"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else r"D:\SteamLibrary\steamapps\common\Tex Murphy 4\TEX4\TEX4.EXE"
    with open(path, "rb") as f:
        print(summarize(parse_le(f.read())))
