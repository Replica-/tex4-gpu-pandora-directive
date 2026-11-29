"""DOS (INT 21h) services as DOS/4GW presents them to a 32-bit program.

File access maps DOS drives onto host folders. Writes go to an overlay folder so the
Steam install is never modified; reads check the overlay first, then the install.
"""
import datetime
import fnmatch
import os
import struct
from machine import Machine, StopEmulation, sel

GAME_DIR = ""        # the game folder (TEX4.EXE), set by set_game_dir()
OVERLAY_ROOT = os.path.join(os.environ.get("PANDORA_RUN") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run"), "overlay")

# DOS drive -> host folder (read-only source). The DOSBox launcher mounted the game
# folder's parent as C: and ran C:\TEX4\TEX4.EXE.
DRIVES = {"C": "", "D": ""}


def set_game_dir(d):
    r"""C: = the folder above the game, with C:\TEX4 = the game folder (whatever its name);
    D: (the CD drive in CONFIG.INI [CD_MAP]) = the game folder."""
    global GAME_DIR
    GAME_DIR = d
    DRIVES["C"] = os.path.dirname(d)
    DRIVES["D"] = d

ATTR_DIR = 0x10
ATTR_ARCH = 0x20


class OpenFile:
    def __init__(self, host_path, f, dos_name):
        self.host_path, self.f, self.dos_name = host_path, f, dos_name


class Dos:
    def __init__(self, m: Machine, dpmi, psp_sel, log):
        self.m, self.dpmi, self.log = m, dpmi, log
        self.psp_sel = psp_sel
        self.cur_drive = "C"
        self.cwd = {"C": "\\TEX4", "D": "\\"}
        self.files: dict[int, OpenFile] = {}
        self.dta = (psp_sel, 0x80)
        self.searches = {}
        self.mem_sel = {}   # selector -> heap handle (INT 21h 48h)
        self.exit_code = None
        self.last_open = None
        self.trace_files = True
        m.int_handlers[0x21] = self.handle

    # ------------------------------------------------------------ paths
    def to_dos_abs(self, path: str) -> tuple[str, str]:
        path = path.replace("/", "\\").strip()
        drive = self.cur_drive
        if len(path) >= 2 and path[1] == ":":
            drive, path = path[0].upper(), path[2:]
        if not path.startswith("\\"):
            base = self.cwd.get(drive, "\\")
            path = base.rstrip("\\") + "\\" + path
        parts = []
        for p in path.split("\\"):
            if p in ("", "."):
                continue
            if p == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(p.upper())
        return drive, "\\" + "\\".join(parts)

    def host_paths(self, drive, dos_path):
        rel = dos_path.lstrip("\\")
        overlay = os.path.join(OVERLAY_ROOT, drive, rel)
        root = DRIVES.get(drive)
        source = os.path.join(root, rel) if root else None
        first, _, rest = rel.partition("\\")
        if drive == "C" and first.upper() == "TEX4" and GAME_DIR:
            source = os.path.join(GAME_DIR, rest) if rest else GAME_DIR
        return overlay, source

    def resolve_read(self, drive, dos_path):
        overlay, source = self.host_paths(drive, dos_path)
        if os.path.exists(overlay):
            return overlay
        if source and os.path.exists(source):
            return source
        return None

    # ------------------------------------------------------------ dispatch
    def handle(self, m: Machine):
        ah = (m.reg("eax") >> 8) & 0xFF
        fn = getattr(self, f"f{ah:02X}", None)
        if fn is None:
            raise StopEmulation(f"unimplemented INT 21h AH=0x{ah:02X} (AX=0x{m.reg('eax') & 0xFFFF:04X}) at 0x{m.reg('eip') - 2:08X}")
        fn(m)

    def _ds_edx(self):
        return self.m.lin(self.m.reg("ds"), self.m.reg("edx"))

    # ------------------------------------------------------------ console / misc
    def f02(self, m):  # print char DL
        self.log(f"[dos] putc {chr(m.reg('edx') & 0xFF)!r}")

    def f09(self, m):  # print $-terminated string
        a = self._ds_edx(); s = bytearray()
        while len(s) < 4096:
            c = m.r8(a + len(s))
            if c == ord("$"):
                break
            s.append(c)
        self.log("[dos] print: " + s.decode("latin-1"))

    def f0B(self, m):  # stdin status: no key
        m.set8l("a", 0)

    def f0E(self, m):  # select drive
        d = m.reg("edx") & 0xFF
        letter = chr(ord("A") + d)
        if letter in DRIVES:
            self.cur_drive = letter
        m.set8l("a", 26)

    def f19(self, m):  # current drive
        m.set8l("a", ord(self.cur_drive) - ord("A"))

    def f1A(self, m):  # set DTA
        self.dta = (m.reg("ds"), m.reg("edx"))

    def f2F(self, m):  # get DTA -> ES:EBX
        s, o = self.dta
        m.set(es=s, ebx=o)

    def f25(self, m):  # set PM vector AL to DS:EDX
        n = m.reg("eax") & 0xFF
        self.dpmi.pm_vectors[n] = (m.reg("ds"), m.reg("edx"))
        self.log(f"[dos] set vector 0x{n:02X} -> {m.reg('ds'):04X}:{m.reg('edx'):08X}")

    def f35(self, m):  # get PM vector AL -> ES:EBX
        s, o = self.dpmi.pm_vectors.get(m.reg("eax") & 0xFF, m.default_vector())
        m.set(es=s, ebx=o)

    # Deterministic runs use a fixed start date/time advanced by the machine clock.
    fixed_start = None

    def _now(self):
        if self.fixed_start is not None:
            return self.fixed_start + datetime.timedelta(seconds=self.m.clock())
        return datetime.datetime.now()

    def f2A(self, m):  # date
        t = self._now().date()
        m.set16("cx", t.year); m.set8h("d", t.month); m.set8l("d", t.day); m.set8l("a", (t.weekday() + 1) % 7)

    def f2C(self, m):  # time
        t = self._now()
        m.set8h("c", t.hour); m.set8l("c", t.minute); m.set8h("d", t.second); m.set8l("d", t.microsecond // 10000)

    def f2B(self, m):  # set date: accept, but never change the host clock
        m.set8l("a", 0)

    def f2D(self, m):  # set time: accept, never change the host clock
        m.set8l("a", 0)

    def f30(self, m):  # DOS version 5.0
        m.set16("ax", 0x0005); m.set16("bx", 0); m.set16("cx", 0)

    def f33(self, m):  # ctrl-break
        if (m.reg("eax") & 0xFF) == 0:
            m.set8l("d", 0)

    def f62(self, m):  # get PSP
        m.set16("bx", self.psp_sel)

    def f4C(self, m):
        self.exit_code = m.reg("eax") & 0xFF
        raise StopEmulation(f"program exited with code {self.exit_code}")

    def fFF(self, m):  # DOS/4G detection (AX=FF00h, DX=0078h)
        # AL != 0 selects the Watcom runtime's DOS/4G path (PSP in ES, env selector at
        # ES:[2Ch]). AL = 0 selects the Phar Lap path, which needs fixed LDT selectors.
        # GS stays 0: no DOS/4G kernel info selector.
        if (m.reg("eax") & 0xFFFF) == 0xFF00:
            m.set8l("a", 1)
            return
        raise StopEmulation(f"INT 21h AX=0x{m.reg('eax') & 0xFFFF:04X} not implemented")

    def f59(self, m):  # extended error
        m.set16("ax", getattr(self, "last_error", 0)); m.set16("bx", 0x0101); m.set8h("c", 0)

    # ------------------------------------------------------------ memory (DOS/4GW extended)
    def f48(self, m):  # allocate BX paragraphs -> AX selector
        paras = m.reg("ebx") & 0xFFFF
        size = max(paras, 1) << 4
        h, a = self.dpmi.heap.alloc(size)
        if h is None:
            m.set16("bx", self.dpmi.heap.largest_free() >> 4); m.fail(8); return
        s = m.new_selector(a, size - 1)
        self.mem_sel[s] = h
        m.set16("ax", s); m.ok()

    def f49(self, m):  # free ES selector
        s = m.reg("es")
        h = self.mem_sel.pop(s, None)
        if h is not None:
            self.dpmi.heap.free(h); m.free_desc(s >> 3)
        m.ok()

    def f4A(self, m):  # resize ES block
        raise StopEmulation("INT 21h AH=4Ah resize not implemented")

    # ------------------------------------------------------------ directories
    def f47(self, m):  # get cwd: DL drive (0=default), DS:ESI buffer
        dl = m.reg("edx") & 0xFF
        drive = self.cur_drive if dl == 0 else chr(ord("A") + dl - 1)
        path = self.cwd.get(drive, "\\").lstrip("\\")
        m.write(m.lin(m.reg("ds"), m.reg("esi")), path.encode("latin-1") + b"\0")
        m.ok()

    def f3B(self, m):  # chdir
        name = m.read_asciiz(self._ds_edx())
        drive, path = self.to_dos_abs(name)
        overlay, source = self.host_paths(drive, path)
        if (source and os.path.isdir(source)) or os.path.isdir(overlay):
            self.cwd[drive] = path; m.ok()
        else:
            m.fail(3)

    def f39(self, m):  # mkdir (overlay only)
        drive, path = self.to_dos_abs(m.read_asciiz(self._ds_edx()))
        overlay, _ = self.host_paths(drive, path)
        os.makedirs(overlay, exist_ok=True); m.ok()

    def f36(self, m):  # disk free: plenty
        m.set16("ax", 64); m.set16("bx", 0xFFFF); m.set16("cx", 512); m.set16("dx", 0xFFFF)

    def f43(self, m):  # get/set attributes
        drive, path = self.to_dos_abs(m.read_asciiz(self._ds_edx()))
        host = self.resolve_read(drive, path)
        if host is None:
            m.fail(2); return
        if (m.reg("eax") & 0xFF) == 0:
            m.set16("cx", ATTR_DIR if os.path.isdir(host) else ATTR_ARCH)
        m.ok()

    # ------------------------------------------------------------ files
    def _new_handle(self):
        h = 5
        while h in self.files:
            h += 1
        return h

    def _open(self, m, create: bool):
        name = m.read_asciiz(self._ds_edx())
        drive, path = self.to_dos_abs(name)
        mode = m.reg("eax") & 0x03 if not create else 2
        overlay, source = self.host_paths(drive, path)
        if create:
            os.makedirs(os.path.dirname(overlay), exist_ok=True)
            host, f = overlay, open(overlay, "w+b")
        else:
            host = self.resolve_read(drive, path)
            if host is None or os.path.isdir(host):
                if self.trace_files:
                    self.log(f"[dos] open {drive}:{path} -> not found")
                self.last_error = 2
                m.fail(2); return
            if mode != 0 and host != overlay:
                # copy-on-write into the overlay before writing
                os.makedirs(os.path.dirname(overlay), exist_ok=True)
                with open(host, "rb") as src, open(overlay, "wb") as dst:
                    dst.write(src.read())
                host = overlay
            f = open(host, "rb" if mode == 0 else "r+b")
        h = self._new_handle()
        self.files[h] = OpenFile(host, f, f"{drive}:{path}")
        self.last_open = path.rsplit("\\", 1)[-1]
        if self.trace_files:
            self.log(f"[dos] open {drive}:{path} mode {mode} -> handle {h}")
        m.set16("ax", h); m.ok()

    def f3C(self, m): self._open(m, True)
    def f3D(self, m): self._open(m, False)

    def f3E(self, m):  # close
        h = m.reg("ebx") & 0xFFFF
        of = self.files.pop(h, None)
        if of:
            of.f.close()
        m.ok()

    def f3F(self, m):  # read ECX bytes into DS:EDX
        h = m.reg("ebx") & 0xFFFF
        n = m.reg("ecx")
        if h == 0:
            m.set(eax=0); m.ok(); return
        of = self.files.get(h)
        if of is None:
            m.fail(6); return
        data = of.f.read(n)
        m.write_code_safe(self._ds_edx(), data)    # file data may be code (sound drivers)
        m.set(eax=len(data)); m.ok()

    def f40(self, m):  # write ECX bytes from DS:EDX
        h = m.reg("ebx") & 0xFFFF
        n = m.reg("ecx")
        data = m.read(self._ds_edx(), n) if n else b""
        if h in (1, 2):
            self.log("[dos] stdout: " + data.decode("latin-1").rstrip())
            m.set(eax=n); m.ok(); return
        of = self.files.get(h)
        if of is None:
            m.fail(6); return
        if n == 0:
            of.f.truncate()
        else:
            of.f.write(data)
        m.set(eax=n); m.ok()

    def f41(self, m):  # delete (overlay only)
        drive, path = self.to_dos_abs(m.read_asciiz(self._ds_edx()))
        overlay, _ = self.host_paths(drive, path)
        if os.path.exists(overlay):
            os.remove(overlay); m.ok()
        else:
            m.fail(2)

    def f42(self, m):  # seek: AL method, CX:DX offset -> DX:AX
        h = m.reg("ebx") & 0xFFFF
        of = self.files.get(h)
        if of is None:
            m.fail(6); return
        off = ((m.reg("ecx") & 0xFFFF) << 16) | (m.reg("edx") & 0xFFFF)
        if off & 0x80000000:
            off -= 1 << 32
        pos = of.f.seek(off, m.reg("eax") & 0xFF)
        m.set16("ax", pos); m.set16("dx", pos >> 16); m.ok()

    def f44(self, m):  # IOCTL
        al = m.reg("eax") & 0xFF
        h = m.reg("ebx") & 0xFFFF
        if al == 0x00:
            if h <= 4:
                m.set16("dx", 0x80D3 if h != 4 else 0x80C0)
            elif h in self.files:
                m.set16("dx", 0x0002)   # disk file on drive C
            else:
                m.fail(6); return
            m.ok()
        elif al == 0x08:  # removable? 1 = fixed
            m.set16("ax", 1); m.ok()
        elif al == 0x09:  # remote?
            m.set16("dx", 0); m.ok()
        else:
            raise StopEmulation(f"INT 21h IOCTL AL=0x{al:02X} not implemented")

    def f45(self, m):  # dup handle
        h = m.reg("ebx") & 0xFFFF
        of = self.files.get(h)
        if of is None:
            m.fail(6); return
        nh = self._new_handle()
        f = open(of.host_path, of.f.mode); f.seek(of.f.tell())
        self.files[nh] = OpenFile(of.host_path, f, of.dos_name)
        m.set16("ax", nh); m.ok()

    def f57(self, m):  # file date/time
        if (m.reg("eax") & 0xFF) == 0:
            m.set16("cx", 0); m.set16("dx", (16 << 9) | (1 << 5) | 1)
        m.ok()

    # ------------------------------------------------------------ find first / next
    def _fill_dta(self, entry):
        name, attr, size = entry
        s, o = self.dta
        a = self.m.lin(s, o)
        rec = bytearray(43)
        rec[0x15] = attr
        struct.pack_into("<HHI", rec, 0x16, 0, (16 << 9) | (1 << 5) | 1, size)
        n = name.encode("latin-1")[:12]
        rec[0x1E:0x1E + len(n)] = n
        self.m.write(a, rec)
        return a

    def f4E(self, m):
        pattern = m.read_asciiz(self._ds_edx())
        attr = m.reg("ecx") & 0xFFFF
        drive, path = self.to_dos_abs(pattern)
        folder, _, mask = path.rpartition("\\")
        names = {}
        for host_dir in self.host_paths(drive, folder or "\\"):
            if host_dir and os.path.isdir(host_dir):
                for n in os.listdir(host_dir):
                    hp = os.path.join(host_dir, n)
                    is_dir = os.path.isdir(hp)
                    if is_dir and not attr & ATTR_DIR:
                        continue
                    if fnmatch.fnmatch(n.upper(), mask.upper().replace("*.*", "*")):
                        names.setdefault(n.upper(), (n.upper(), ATTR_DIR if is_dir else ATTR_ARCH,
                                                     0 if is_dir else os.path.getsize(hp)))
        entries = sorted(names.values())
        if self.trace_files:
            self.log(f"[dos] findfirst {drive}:{path} -> {len(entries)} match(es)")
        if not entries:
            m.fail(18); return
        a = self._fill_dta(entries[0])
        self.searches[a] = (entries, 1)
        m.ok()

    def f4F(self, m):
        s, o = self.dta
        a = m.lin(s, o)
        entries, i = self.searches.get(a, ([], 0))
        if i >= len(entries):
            m.fail(18); return
        self._fill_dta(entries[i])
        self.searches[a] = (entries, i + 1)
        m.ok()
