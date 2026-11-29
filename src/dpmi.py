"""DPMI 0.9 host services (INT 31h) for the emulated DOS/4GW program."""
import struct
from machine import (
    Machine, Descriptor, StopEmulation, sel, ACC_DATA, ACC_CODE,
    HEAP_BASE, HEAP_SIZE, LOW_MEM_SIZE,
)

# Conventional memory arena for DOS allocations (segments), below the video window
DOS_ARENA_START = 0x2000   # segment
DOS_ARENA_END = 0x9F00     # segment


class Heap:
    """First-fit allocator over the extended memory window."""

    def __init__(self, base, size, align=0x1000):
        self.base, self.size, self.align = base, size, align
        self.blocks = {}  # handle -> (addr, size)
        self.next_handle = 1

    def _free_ranges(self):
        used = sorted(self.blocks.values())
        pos = self.base
        for a, s in used:
            if a > pos:
                yield pos, a - pos
            pos = max(pos, a + s)
        if pos < self.base + self.size:
            yield pos, self.base + self.size - pos

    def alloc(self, size):
        size = (size + self.align - 1) & ~(self.align - 1)
        for a, s in self._free_ranges():
            if s >= size:
                h = self.next_handle
                self.next_handle += 1
                self.blocks[h] = (a, size)
                return h, a
        return None, None

    def free(self, h):
        return self.blocks.pop(h, None) is not None

    def resize(self, h, size):
        if h not in self.blocks:
            return None
        a, old = self.blocks[h]
        size = (size + self.align - 1) & ~(self.align - 1)
        del self.blocks[h]
        # grow in place if the following space is free
        for fa, fs in self._free_ranges():
            if fa == a and fs >= size:
                self.blocks[h] = (a, size)
                return a
        self.blocks[h] = (a, old)
        nh, na = self.alloc(size)
        if nh is None:
            return None
        return ("move", nh, na, a, old)

    def largest_free(self):
        return max((s for _, s in self._free_ranges()), default=0)

    def total_free(self):
        return sum(s for _, s in self._free_ranges())


class DosArena:
    """Paragraph allocator for conventional memory (DPMI 0100h, DOS 48h real mode)."""

    def __init__(self, start=DOS_ARENA_START, end=DOS_ARENA_END):
        self.start, self.end = start, end
        self.blocks = {}  # segment -> paragraphs

    def alloc(self, paras):
        pos = self.start
        for seg in sorted(self.blocks):
            if seg - pos >= paras:
                break
            pos = max(pos, seg + self.blocks[seg])
        if pos + paras > self.end:
            return None
        self.blocks[pos] = paras
        return pos

    def free(self, seg):
        return self.blocks.pop(seg, None) is not None

    def largest(self):
        pos, best = self.start, 0
        for seg in sorted(self.blocks):
            best = max(best, seg - pos)
            pos = max(pos, seg + self.blocks[seg])
        return max(best, self.end - pos)


class Dpmi:
    def __init__(self, m: Machine, log):
        self.m = m
        self.log = log
        self.heap = Heap(HEAP_BASE, HEAP_SIZE)
        self.dos = DosArena()
        self.dos_sel = {}          # selector -> segment for DPMI 0100h blocks
        self.pm_vectors = {}       # int -> (selector, offset)
        self.rm_vectors = {}       # int -> (segment, offset)
        self.exc_handlers = {}     # exception -> (selector, offset)
        self.seg_to_sel = {}       # DPMI 0002h cache
        self.realmode_int = {}     # int -> callable(m, regs_dict) for DPMI 0300h
        self.vif = True
        m.int_handlers[0x31] = self.handle

    # ------------------------------------------------------------ helpers
    def _get_ax(self):
        return self.m.reg("eax") & 0xFFFF

    def handle(self, m: Machine):
        ax = self._get_ax()
        seen = self.__dict__.setdefault("_seen", set())
        if ax not in seen:
            seen.add(ax)
            self.log(f"[dpmi] first use of function 0x{ax:04X} (BX=0x{self._bx():04X})")
        fn = getattr(self, f"f{ax:04X}", None)
        if fn is None:
            raise StopEmulation(f"unimplemented DPMI function 0x{ax:04X} at 0x{m.reg('eip') - 2:08X}")
        fn(m)

    def _bx(self): return self.m.reg("ebx") & 0xFFFF
    def _cx(self): return self.m.reg("ecx") & 0xFFFF
    def _dx(self): return self.m.reg("edx") & 0xFFFF
    def _si(self): return self.m.reg("esi") & 0xFFFF
    def _di(self): return self.m.reg("edi") & 0xFFFF

    def _desc(self, selector):
        d = self.m.descs.get(selector >> 3)
        if d is None:
            self.m.fail(0x8022)  # invalid selector
        return d

    # ------------------------------------------------------------ descriptors
    def f0000(self, m):  # allocate LDT descriptors
        n = max(1, self._cx())
        i = m.alloc_descs(n)
        m.set16("ax", sel(i)); m.ok()

    def f0001(self, m):  # free descriptor
        s = self._bx()
        if (s >> 3) in m.descs:
            m.free_desc(s >> 3)
        m.ok()

    def f0002(self, m):  # segment to descriptor
        seg = self._bx()
        s = self.seg_to_sel.get(seg)
        if s is None:
            s = m.new_selector(seg << 4, 0xFFFF, big=False)
            self.seg_to_sel[seg] = s
        m.set16("ax", s); m.ok()

    def f0003(self, m):  # selector increment
        m.set16("ax", 8); m.ok()

    def f0006(self, m):  # get segment base
        d = self._desc(self._bx())
        if d is None:
            return
        m.set16("cx", d.base >> 16); m.set16("dx", d.base); m.ok()

    def f0007(self, m):  # set segment base
        s = self._bx(); d = self._desc(s)
        if d is None:
            return
        d.base = (self._cx() << 16) | self._dx()
        m.set_desc(s >> 3, d); m.ok()

    def f0008(self, m):  # set segment limit
        s = self._bx(); d = self._desc(s)
        if d is None:
            return
        d.limit = (self._cx() << 16) | self._dx()
        m.set_desc(s >> 3, d); m.ok()

    def f0009(self, m):  # set access rights
        s = self._bx(); d = self._desc(s)
        if d is None:
            return
        cx = self._cx()
        d.access = cx & 0xFF
        d.big = bool(cx & 0x4000)
        m.set_desc(s >> 3, d); m.ok()

    def f000A(self, m):  # create alias (data) descriptor
        d = self._desc(self._bx())
        if d is None:
            return
        s = m.new_selector(d.base, d.limit, code=False, big=d.big)
        m.set16("ax", s); m.ok()

    def f000B(self, m):  # get descriptor into ES:EDI
        d = self._desc(self._bx())
        if d is None:
            return
        m.write(m.lin(m.reg("es"), m.reg("edi")), d.encode()); m.ok()

    def f000C(self, m):  # set descriptor from ES:EDI
        s = self._bx()
        raw = struct.unpack("<Q", m.read(m.lin(m.reg("es"), m.reg("edi")), 8))[0]
        limit = (raw & 0xFFFF) | (((raw >> 48) & 0xF) << 16)
        base = ((raw >> 16) & 0xFFFFFF) | (((raw >> 56) & 0xFF) << 24)
        access = (raw >> 40) & 0xFF
        flags = (raw >> 52) & 0xF
        if flags & 0x8:
            limit = (limit << 12) | 0xFFF
        m.set_desc(s >> 3, Descriptor(base, limit, access, bool(flags & 0x4))); m.ok()

    # ------------------------------------------------------------ DOS memory
    def f0100(self, m):  # allocate DOS memory block, BX paragraphs
        paras = self._bx()
        seg = self.dos.alloc(paras)
        if seg is None:
            m.set16("bx", self.dos.largest()); m.fail(0x0008); return
        s = m.new_selector(seg << 4, max(paras << 4, 1) - 1, big=False)
        self.dos_sel[s] = seg
        m.set16("ax", seg); m.set16("dx", s); m.ok()

    def f0101(self, m):  # free DOS memory block, DX selector
        s = self._dx()
        seg = self.dos_sel.pop(s, None)
        if seg is not None:
            self.dos.free(seg)
            m.free_desc(s >> 3)
        m.ok()

    def f0102(self, m):  # resize DOS memory block
        s = self._dx(); paras = self._bx()
        seg = self.dos_sel.get(s)
        if seg is None:
            m.fail(0x0009); return
        old = self.dos.blocks[seg]
        del self.dos.blocks[seg]
        if self.dos.alloc(paras) == seg or paras <= old:
            self.dos.blocks[seg] = paras
            d = m.descs[s >> 3]; d.limit = max(paras << 4, 1) - 1; m.set_desc(s >> 3, d)
            m.ok()
        else:
            self.dos.blocks[seg] = old
            m.set16("bx", self.dos.largest()); m.fail(0x0008)

    # ------------------------------------------------------------ interrupt vectors
    def f0200(self, m):  # get real-mode vector
        seg, off = self.rm_vectors.get(m.reg("ebx") & 0xFF, (0xF000, 0xFF53))
        m.set16("cx", seg); m.set16("dx", off); m.ok()

    def f0201(self, m):  # set real-mode vector
        self.rm_vectors[m.reg("ebx") & 0xFF] = (self._cx(), self._dx()); m.ok()

    def f0202(self, m):  # get exception handler
        s, o = self.exc_handlers.get(m.reg("ebx") & 0xFF, (0, 0))
        m.set16("cx", s); m.set(edx=o); m.ok()

    def f0203(self, m):  # set exception handler
        n = m.reg("ebx") & 0xFF
        self.exc_handlers[n] = (self._cx(), m.reg("edx"))
        self.log(f"[dpmi] exception {n} handler -> {self._cx():04X}:{m.reg('edx'):08X}")
        m.ok()

    def f0204(self, m):  # get protected-mode vector
        s, o = self.pm_vectors.get(m.reg("ebx") & 0xFF, m.default_vector())
        m.set16("cx", s); m.set(edx=o); m.ok()

    def f0205(self, m):  # set protected-mode vector
        n = m.reg("ebx") & 0xFF
        self.pm_vectors[n] = (self._cx(), m.reg("edx"))
        self.log(f"[dpmi] PM vector 0x{n:02X} -> {self._cx():04X}:{m.reg('edx'):08X}")
        m.ok()

    # ------------------------------------------------------------ real-mode calls
    def _read_rmregs(self, addr):
        f = struct.unpack("<8I9H", self.m.read(addr, 0x32))
        keys = ("edi", "esi", "ebp", "_res", "ebx", "edx", "ecx", "eax",
                "flags", "es", "ds", "fs", "gs", "ip", "cs", "sp", "ss")
        return dict(zip(keys, f))

    def _write_rmregs(self, addr, r):
        keys = ("edi", "esi", "ebp", "_res", "ebx", "edx", "ecx", "eax",
                "flags", "es", "ds", "fs", "gs", "ip", "cs", "sp", "ss")
        self.m.write(addr, struct.pack("<8I9H", *[r[k] & (0xFFFFFFFF if i < 8 else 0xFFFF) for i, k in enumerate(keys)]))

    def f0300(self, m):  # simulate real-mode interrupt
        n = m.reg("ebx") & 0xFF
        addr = m.lin(m.reg("es"), m.reg("edi"))
        r = self._read_rmregs(addr)
        h = self.realmode_int.get(n)
        if h is None:
            raise StopEmulation(f"real-mode INT 0x{n:02X} AX=0x{r['eax'] & 0xFFFF:04X} via DPMI 0300h not implemented")
        h(m, r)
        self._write_rmregs(addr, r)
        m.ok()

    def f0301(self, m):  # call real-mode far procedure
        addr = m.lin(m.reg("es"), m.reg("edi"))
        r = self._read_rmregs(addr)
        raise StopEmulation(f"DPMI 0301h far call to {r['cs']:04X}:{r['ip']:04X} not implemented")

    def f0303(self, m):  # allocate real-mode callback
        # Hand out a fake real-mode address; nothing in real mode will call it.
        self.cb_next = getattr(self, "cb_next", 0)
        m.set16("cx", 0xF100); m.set16("dx", self.cb_next)
        self.cb_next += 0x10
        m.ok()

    def f0304(self, m):  # free real-mode callback
        m.ok()

    # ------------------------------------------------------------ misc
    def f0400(self, m):  # version
        m.set16("ax", 0x005A)      # 0.90
        m.set16("bx", 0x0005)      # 32-bit, virtual memory not supported (bit 2 clear)
        m.set8l("c", 4)            # 486
        m.set16("dx", 0x0870)      # PIC bases
        m.ok()

    def f0500(self, m):  # free memory info
        free = self.heap.largest_free()
        pages = free // 0x1000
        info = [free, pages, pages, pages, HEAP_SIZE // 0x1000, self.heap.total_free() // 0x1000,
                HEAP_SIZE // 0x1000, 0, 0, 0, 0, 0xFFFFFFFF]
        m.write(m.lin(m.reg("es"), m.reg("edi")), struct.pack("<12I", *info)); m.ok()

    def f0501(self, m):  # allocate memory block BX:CX bytes
        size = (self._bx() << 16) | self._cx()
        h, a = self.heap.alloc(size)
        if h is None:
            m.fail(0x8013); return
        m.set16("bx", a >> 16); m.set16("cx", a); m.set16("si", h >> 16); m.set16("di", h)
        m.ok()

    def f0502(self, m):  # free memory block SI:DI
        self.heap.free((self._si() << 16) | self._di()); m.ok()

    def f0503(self, m):  # resize memory block
        h = (self._si() << 16) | self._di()
        size = (self._bx() << 16) | self._cx()
        res = self.heap.resize(h, size)
        if res is None:
            m.fail(0x8013); return
        if isinstance(res, tuple):
            _, nh, na, oa, osz = res
            m.write_code_safe(na, m.read(oa, osz))
            self.heap.free(h)
            h, a = nh, na
        else:
            a = res
        m.set16("bx", a >> 16); m.set16("cx", a); m.set16("si", h >> 16); m.set16("di", h)
        m.ok()

    def f0600(self, m): m.ok()   # lock linear region
    def f0601(self, m): m.ok()   # unlock linear region
    def f0602(self, m): m.ok()
    def f0603(self, m): m.ok()

    def f0604(self, m):  # page size
        m.set16("bx", 0); m.set16("cx", 0x1000); m.ok()

    def f0800(self, m):  # physical address mapping: identity below 1 MiB
        phys = (self._bx() << 16) | self._cx()
        if phys + ((self._si() << 16) | self._di()) <= LOW_MEM_SIZE:
            m.ok(); return
        raise StopEmulation(f"DPMI 0800h map of physical 0x{phys:08X} not implemented")

    def f0801(self, m): m.ok()

    def f0900(self, m):  # disable virtual interrupts, return previous in AL
        m.set8l("a", 1 if self.vif else 0); self.vif = False; m.ok()

    def f0901(self, m):
        m.set8l("a", 1 if self.vif else 0); self.vif = True; m.ok()

    def f0902(self, m):
        m.set8l("a", 1 if self.vif else 0); m.ok()

    def f0A00(self, m):  # vendor-specific API: none
        m.fail(0x8001)

    def f0E00(self, m):  # coprocessor status: FPU present
        m.set16("ax", 0x0045); m.ok()

    def f0E01(self, m):
        m.ok()
