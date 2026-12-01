"""Emulated 32-bit protected-mode machine for a DOS/4GW program, on Unicorn.

The program runs at ring 3 with flat 4 GiB code/data selectors, like a DPMI client.
Software interrupts are intercepted by a Python hook instead of going through an IDT.
"""
import struct
from unicorn import (
    Uc, UcError, UC_ARCH_X86, UC_MODE_32, UC_PROT_ALL,
    UC_HOOK_INTR, UC_HOOK_MEM_UNMAPPED, UC_HOOK_INSN, UC_HOOK_CODE,
)
from unicorn import x86_const as X

from le_parse import (
    LEImage, FIX_BYTE, FIX_SEL16, FIX_PTR1616, FIX_OFF16, FIX_PTR1632, FIX_OFF32, FIX_REL32,
)

PAGE = 0x1000

# Linear memory layout
LOW_MEM_SIZE = 0x110000          # conventional memory + video window + HMA, at linear 0
GDT_BASE = 0x00F00000            # GDT (8192 entries = 64 KiB)
GDT_ENTRIES = 8192
STUB_BASE = 0x00F10000           # ring-0 helper code (IRET into ring 3)

_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_P16 = struct.Struct("<H").pack_into
_P32 = struct.Struct("<I").pack_into
IMAGE_BASE = 0x00200000          # LE objects are relocated here
HEAP_BASE = 0x01000000           # DPMI extended-memory allocations
HEAP_SIZE = 0x04000000           # 64 MiB
HOST_BASE = HEAP_BASE + HEAP_SIZE  # host-only scratch (widescreen frame buffer), not in the DPMI heap
HOST_SIZE = 0x01000000

# Fixed GDT indices
IDX_CODE0 = 1    # flat code, ring 0 (only for the startup stub)
IDX_DATA0 = 2    # flat data, ring 0
IDX_CODE = 3     # flat code, ring 3
IDX_DATA = 4     # flat data, ring 3
IDX_FIRST_FREE = 16

EFLAGS_CF = 0x0001
EFLAGS_ZF = 0x0040
EFLAGS_IF = 0x0200
EFLAGS_IOPL3 = 0x3000

ACC_CODE = 0x9A | 0x60   # present, DPL3, code, readable
ACC_DATA = 0x92 | 0x60   # present, DPL3, data, writable


def sel(index: int, rpl: int = 3) -> int:
    return (index << 3) | rpl


class StopEmulation(Exception):
    pass


class Descriptor:
    __slots__ = ("base", "limit", "access", "big")

    def __init__(self, base, limit, access, big):
        self.base, self.limit, self.access, self.big = base, limit, access, big

    def encode(self) -> bytes:
        limit = self.limit
        gran = 0
        if limit > 0xFFFFF:
            gran = 0x8
            limit >>= 12
        flags = gran | (0x4 if self.big else 0)
        v = (limit & 0xFFFF) | ((self.base & 0xFFFFFF) << 16) | ((self.access & 0xFF) << 40)
        v |= ((limit >> 16) & 0xF) << 48 | (flags << 52) | (((self.base >> 24) & 0xFF) << 56)
        return struct.pack("<Q", v)


class Machine:
    def __init__(self, log=print):
        self.log = log
        self.mu = Uc(UC_ARCH_X86, UC_MODE_32)
        self.descs: dict[int, Descriptor] = {}
        self.int_handlers = {}           # intno -> callable(machine)
        self.port_in = {}                # port -> callable(machine, size) -> value
        self.port_out = {}               # port -> callable(machine, size, value)
        self.unknown_ports = {}
        self.stop_reason = None
        self.sync_due = None             # fast mode: callable -> True when a stop is wanted
        self.sync_stops = 0
        self.sync_hooks = {}             # addr -> hook handle
        self.sync_hits = {}              # addr -> hits since last check
        self.obj_load = {}               # LE object number -> linear base
        self.obj_sel = {}                # LE object number -> selector
        # Seconds since start. Wall clock by default; run.py swaps in a virtual clock
        # driven by the instruction count for deterministic record/replay.
        import time as _time
        _t0 = _time.perf_counter()
        self.clock = lambda: _time.perf_counter() - _t0

        mu = self.mu
        # One host buffer backs all guest memory (0 .. end of heap), so native code
        # (numba) can read and write emulated memory directly by linear address.
        import numpy as np
        total = HOST_BASE + HOST_SIZE
        raw = np.zeros(total + PAGE, dtype=np.uint8)
        skip = (-raw.ctypes.data) % PAGE                # page-align the host pointer
        self.mem = raw[skip:skip + total]
        self._mem_raw = raw                             # keep the allocation alive
        self._mv = memoryview(self.mem)                 # fast scalar access (r32 etc.)
        self._msize = total
        mu.mem_map_ptr(0, total, UC_PROT_ALL, self.mem.ctypes.data)
        mu.reg_write(X.UC_X86_REG_GDTR, (0, GDT_BASE, GDT_ENTRIES * 8 - 1, 0))

        self.set_desc(IDX_CODE0, Descriptor(0, 0xFFFFFFFF, 0x9A, True))
        self.set_desc(IDX_DATA0, Descriptor(0, 0xFFFFFFFF, 0x92, True))
        self.set_desc(IDX_CODE, Descriptor(0, 0xFFFFFFFF, ACC_CODE, True))
        self.set_desc(IDX_DATA, Descriptor(0, 0xFFFFFFFF, ACC_DATA, True))

        mu.hook_add(UC_HOOK_INTR, self._on_intr)
        mu.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        mu.hook_add(UC_HOOK_INSN, self._on_in, None, 1, 0, X.UC_X86_INS_IN)
        mu.hook_add(UC_HOOK_INSN, self._on_out, None, 1, 0, X.UC_X86_INS_OUT)

    # ---------------------------------------------------------------- descriptors
    def set_desc(self, index: int, d: Descriptor):
        self.descs[index] = d
        self.mu.mem_write(GDT_BASE + index * 8, d.encode())

    def free_desc(self, index: int):
        self.descs.pop(index, None)
        self.mu.mem_write(GDT_BASE + index * 8, b"\0" * 8)

    def alloc_descs(self, count: int) -> int:
        """Allocate `count` consecutive descriptors; returns the first index."""
        i = IDX_FIRST_FREE
        while i + count <= GDT_ENTRIES:
            if all((i + k) not in self.descs for k in range(count)):
                for k in range(count):
                    self.set_desc(i + k, Descriptor(0, 0, ACC_DATA, False))
                return i
            i += 1
        raise MemoryError("out of descriptors")

    def new_selector(self, base, limit, code=False, big=True) -> int:
        i = self.alloc_descs(1)
        self.set_desc(i, Descriptor(base, limit, ACC_CODE if code else ACC_DATA, big))
        return sel(i)

    def seg_base(self, selector: int) -> int:
        d = self.descs.get(selector >> 3)
        if d is None:
            raise StopEmulation(f"bad selector 0x{selector:04X}")
        return d.base

    # ---------------------------------------------------------------- memory helpers
    # Guest memory is self.mem (mapped into Unicorn by pointer): reads and writes go to the
    # buffer directly (a Unicorn mem_read/mem_write call costs several microseconds; the
    # trap handlers make hundreds of thousands a minute). Like a Unicorn host write, this
    # does not drop compiled code: use write_code_safe for code. Addresses outside the
    # buffer still go through Unicorn (which raises for unmapped memory).
    def r8(self, a):
        if 0 <= a < self._msize:
            return self._mv[a]
        return self.mu.mem_read(a, 1)[0]

    def r16(self, a):
        if 0 <= a <= self._msize - 2:
            return _U16(self._mv, a)[0]
        return struct.unpack("<H", self.mu.mem_read(a, 2))[0]

    def r32(self, a):
        if 0 <= a <= self._msize - 4:
            return _U32(self._mv, a)[0]
        return struct.unpack("<I", self.mu.mem_read(a, 4))[0]

    def w8(self, a, v):
        if 0 <= a < self._msize:
            self._mv[a] = v & 0xFF
        else:
            self.mu.mem_write(a, bytes([v & 0xFF]))

    def w16(self, a, v):
        if 0 <= a <= self._msize - 2:
            _P16(self._mv, a, v & 0xFFFF)
        else:
            self.mu.mem_write(a, struct.pack("<H", v & 0xFFFF))

    def w32(self, a, v):
        if 0 <= a <= self._msize - 4:
            _P32(self._mv, a, v & 0xFFFFFFFF)
        else:
            self.mu.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def read(self, a, n):
        if 0 <= a and a + n <= self._msize:
            return bytes(self._mv[a:a + n])
        return bytes(self.mu.mem_read(a, n))

    def write(self, a, data):
        data = bytes(data)
        if 0 <= a and a + len(data) <= self._msize:
            self._mv[a:a + len(data)] = data
        else:
            self.mu.mem_write(a, data)

    def write_code_safe(self, a, data):
        """Write memory that may hold (or have held) code: drop stale compiled blocks.

        Unicorn does not notice host-side writes, so code loaded over memory that held
        other code (e.g. a sound driver loaded into a freed heap block) would otherwise
        keep running the old translations.
        """
        data = bytes(data)
        self.mu.mem_write(a, data)
        if data:
            self.mu.ctl_remove_cache(a & ~0xFFF, (a + len(data) + 0xFFF) & ~0xFFF)

    def read_asciiz(self, a, limit=512) -> str:
        out = bytearray()
        while len(out) < limit:
            c = self.r8(a + len(out))
            if c == 0:
                break
            out.append(c)
        return out.decode("latin-1")

    def lin(self, selector, offset):
        return (self.seg_base(selector) + offset) & 0xFFFFFFFF

    # ---------------------------------------------------------------- registers
    def reg(self, name):
        return self.mu.reg_read(getattr(X, "UC_X86_REG_" + name.upper()))

    def set(self, **regs):
        for name, v in regs.items():
            self.mu.reg_write(getattr(X, "UC_X86_REG_" + name.upper()), v)

    def set_cf(self, on: bool):
        f = self.reg("eflags")
        self.set(eflags=(f | EFLAGS_CF) if on else (f & ~EFLAGS_CF))

    def ok(self):
        self.set_cf(False)

    def fail(self, ax_code: int):
        self.set(eax=(self.reg("eax") & 0xFFFF0000) | (ax_code & 0xFFFF))
        self.set_cf(True)

    def set16(self, name, v):
        r = self.reg("e" + name)
        self.set(**{"e" + name: (r & 0xFFFF0000) | (v & 0xFFFF)})

    def set8l(self, name, v):  # AL, BL, CL, DL
        r = self.reg("e" + name + "x")
        self.set(**{"e" + name + "x": (r & 0xFFFFFF00) | (v & 0xFF)})

    def set8h(self, name, v):  # AH, BH, CH, DH
        r = self.reg("e" + name + "x")
        self.set(**{"e" + name + "x": (r & 0xFFFF00FF) | ((v & 0xFF) << 8)})

    # ---------------------------------------------------------------- loading
    def load_le(self, img: LEImage, blob: bytes):
        mu = self.mu
        addr = IMAGE_BASE
        for obj in img.objects:
            size = (obj.virt_size + PAGE - 1) & ~(PAGE - 1)
            # (already mapped: all guest memory is one host buffer)
            self.obj_load[obj.index] = addr
            for n in range(obj.page_count):
                start, length = img.page_file_range(img.pages[obj.page_map_index - 1 + n].number)
                mu.mem_write(addr + n * PAGE, blob[start:start + length])
            if obj.big:
                self.obj_sel[obj.index] = sel(IDX_CODE if obj.executable else IDX_DATA)
            else:
                self.obj_sel[obj.index] = self.new_selector(addr, max(obj.virt_size, 1) - 1,
                                                            code=obj.executable, big=False)
            addr = (addr + size + 0xFFFF) & ~0xFFFF

        # page index (0-based, module-wide) -> linear address of that page
        page_lin = {}
        for obj in img.objects:
            for n in range(obj.page_count):
                page_lin[obj.page_map_index - 1 + n] = self.obj_load[obj.index] + n * PAGE

        objs = {o.index: o for o in img.objects}
        for f in img.fixups:
            src = page_lin[f.page] + f.src_off
            tobj = objs[f.target_obj]
            tsel = self.obj_sel[f.target_obj]
            # 32-bit objects use flat selectors (base 0), 16-bit ones use their own base
            toff = (self.obj_load[f.target_obj] + f.target_off) if tobj.big else f.target_off
            t = f.src_type
            if t == FIX_OFF32:
                self.w32(src, toff)
            elif t == FIX_REL32:
                self.w32(src, toff - (src + 4))
            elif t == FIX_OFF16:
                self.w16(src, toff)
            elif t == FIX_SEL16:
                self.w16(src, tsel)
            elif t == FIX_PTR1632:
                self.w32(src, toff); self.w16(src + 4, tsel)
            elif t == FIX_PTR1616:
                self.w16(src, toff); self.w16(src + 2, tsel)
            elif t == FIX_BYTE:
                self.w8(src, toff)

        self.entry = self.obj_load[img.eip_obj] + img.eip
        self.stack_top = self.obj_load[img.esp_obj] + img.esp
        self.image_end = addr

    # A ring-3 IRETD used as the "previous handler" for every interrupt vector, so
    # programs that chain to the old handler return cleanly.
    IRET_STUB = STUB_BASE + 0x10

    def default_vector(self):
        return sel(IDX_CODE), self.IRET_STUB

    def inject_interrupt(self, cs, eip_handler) -> int | None:
        """Push a 32-bit interrupt frame on the ring-3 stack; returns the handler EIP.

        Returns None if interrupts are disabled or the CPU is not in ring-3 code.
        """
        flags = self.reg("eflags")
        cur_cs = self.reg("cs")
        if not flags & EFLAGS_IF or cur_cs != sel(IDX_CODE):
            return None
        esp = self.reg("esp") - 12
        self.write(self.lin(self.reg("ss"), esp), struct.pack("<3I", self.reg("eip"), cur_cs, flags))
        self.set(esp=esp, eflags=flags & ~EFLAGS_IF)
        if cs == cur_cs:
            return eip_handler
        # Handler in another code segment (e.g. a sound driver's IRQ handler): enter it
        # through a flat-code trampoline doing `jmp far [ptr]`; its iretd returns here.
        self.write(self.FAR_PTR, struct.pack("<IH", eip_handler, cs))
        return self.FAR_JMP

    FAR_JMP = STUB_BASE + 0x20       # jmp fword ptr cs:[FAR_PTR]
    FAR_PTR = STUB_BASE + 0x30

    def start_ring3(self, eip, esp, ds, es, fs=0, gs=0):
        """Enter ring 3 through an IRETD from a ring-0 stub."""
        mu = self.mu
        mu.mem_write(STUB_BASE, b"\xCF")  # iretd
        mu.mem_write(self.IRET_STUB, b"\xCF")
        # jmp fword ptr cs:[ptr]: through CS (always flat). Through DS it faulted (#GP) when an
        # IRQ for a handler in another segment (the sound driver) arrived while the game had
        # DS loaded with a small selector (e.g. video memory, base 0xA0000, limit 64 KiB).
        mu.mem_write(self.FAR_JMP, b"\x2E\xFF\x2D" + struct.pack("<I", self.FAR_PTR))
        frame_esp = STUB_BASE + 0x800
        frame = struct.pack("<5I", eip, sel(IDX_CODE), EFLAGS_IF | EFLAGS_IOPL3 | 0x2, esp, sel(IDX_DATA))
        mu.mem_write(frame_esp, frame)
        # ring-0 segments for the stub, ring-3 data selectors already loaded (legal at CPL 0)
        mu.reg_write(X.UC_X86_REG_SS, sel(IDX_DATA0, 0))
        mu.reg_write(X.UC_X86_REG_ESP, frame_esp)
        mu.reg_write(X.UC_X86_REG_DS, ds)
        mu.reg_write(X.UC_X86_REG_ES, es)
        mu.reg_write(X.UC_X86_REG_FS, fs)
        mu.reg_write(X.UC_X86_REG_GS, gs)
        mu.reg_write(X.UC_X86_REG_CS, sel(IDX_CODE0, 0))
        return STUB_BASE

    # ---------------------------------------------------------------- hooks
    def _on_intr(self, uc, intno, _ud):
        if intno >= 0x20:
            # Not a CPU exception (those are 0..31): a software INT. Fast path for the
            # handlers (the trap vectors fire hundreds of thousands of times a minute;
            # reading EIP, CS and the instruction bytes through Unicorn cost ~15 us each).
            h = self.int_handlers.get(intno)
            if h is not None:
                try:
                    h(self)
                    if self.sync_due is not None and self.sync_due():
                        self.sync_stops += 1
                        uc.emu_stop()
                except StopEmulation as e:
                    self.stop_reason = str(e)
                    uc.emu_stop()
                except Exception as e:
                    import traceback
                    self.stop_reason = f"handler error in INT 0x{intno:02X}: {e!r}\n" + traceback.format_exc()
                    uc.emu_stop()
                return
        eip = self.reg("eip")
        try:
            # EIP is relative to CS; drivers run in segments with a non-zero base
            d = self.descs.get(self.reg("cs") >> 3)
            lin = ((d.base if d else 0) + eip) & 0xFFFFFFFF
            is_soft = self.read(lin - 2, 2) == bytes([0xCD, intno])
        except UcError:
            is_soft = False
        if not is_soft:
            if intno == 0 and self._saturate_divide(eip):
                # Restart emulation cleanly at the next instruction: returning from
                # the hook would leave Unicorn's exception state set (-> #DF next time).
                uc.emu_stop()
                return
            self.stop_reason = f"CPU exception {intno} at EIP 0x{eip:08X}" + self._fault_detail(eip)
            uc.emu_stop()
            return
        h = self.int_handlers.get(intno)
        if h is None:
            self.stop_reason = f"unhandled INT 0x{intno:02X} AX=0x{self.reg('eax') & 0xFFFF:04X} at 0x{eip - 2:08X}"
            uc.emu_stop()
            return
        try:
            h(self)
            if self.sync_due is not None and self.sync_due():
                self.sync_stops += 1
                uc.emu_stop()          # synchronous stop at an instruction boundary
        except StopEmulation as e:
            self.stop_reason = str(e)
            uc.emu_stop()
        except Exception as e:  # a bug in a Python handler: report it, don't crash Unicorn
            import traceback
            self.stop_reason = f"handler error in INT 0x{intno:02X}: {e!r}\n" + traceback.format_exc()
            uc.emu_stop()

    def guard_divides(self, sites):
        """Pre-check DIV/IDIV r32 at the given addresses so they never raise #DE.

        Unicorn cannot recover cleanly from a CPU fault taken through a hook (the next
        fault becomes a double fault), so overflowing divides are saturated before they
        execute instead.
        """
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        cs = Cs(CS_ARCH_X86, CS_MODE_32)
        regs = {}
        for a in sites:
            ins = next(cs.disasm(self.read(a, 4), a, 1))
            regs[a] = (getattr(X, "UC_X86_REG_" + ins.op_str.strip().upper()), ins.mnemonic == "idiv", ins.size)
        rd, wr = self.mu.reg_read, self.mu.reg_write
        EAX, EDX, EIP = X.UC_X86_REG_EAX, X.UC_X86_REG_EDX, X.UC_X86_REG_EIP

        def check(uc, addr, size, _ud):
            reg, signed, isize = regs[addr]
            d = rd(reg)
            edx = rd(EDX)
            if signed:
                if d == 0:
                    q = 0x7FFFFFFF
                else:
                    num = (edx << 32) | rd(EAX)
                    if num & (1 << 63):
                        num -= 1 << 64
                    ds = d - (1 << 32) if d & 0x80000000 else d
                    qq = abs(num) // abs(ds)
                    if (num < 0) != (ds < 0):
                        qq = -qq
                    if -0x80000000 <= qq <= 0x7FFFFFFF:
                        return               # fits: let the real instruction run
                    q = 0x7FFFFFFF if qq > 0 else -0x80000000
            else:
                if d != 0 and edx < d:
                    return
                q = 0xFFFFFFFF
            wr(EAX, q & 0xFFFFFFFF)
            wr(EDX, 0)
            wr(EIP, addr + isize)            # skip the divide
            self.divide_faults += 1
            if self.divide_faults <= 5:
                self.log(f"[cpu] divide at 0x{addr:08X} would overflow, saturated")

        for a in sites:
            self.mu.hook_add(UC_HOOK_CODE, check, None, a, a)
        return len(sites)

    def _fault_detail(self, eip):
        """Instruction and segment descriptors at a fault, for debugging."""
        parts = []
        for r in ("cs", "ds", "es", "ss", "fs", "gs"):
            s = self.reg(r)
            d = self.descs.get(s >> 3)
            parts.append(f"{r.upper()}={s:04X}" + (f"[base {d.base:08X} lim {d.limit:X} acc {d.access:02X}"
                                                   f"{' 32' if d.big else ' 16'}]" if d else "[none]"))
        try:
            cs_base = self.seg_base(self.reg("cs"))
            ins = self.disasm(cs_base + eip, 3)
        except Exception:
            ins = []
        regs = " ".join(f"{r}={self.reg(r):08X}" for r in ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp"))
        return "\n  " + "\n  ".join(parts) + "\n  " + regs + "\n" + "\n".join(ins)

    def add_sync_points(self, addrs):
        """Code hooks that stop emulation synchronously when sync_due() says so.

        Used instead of instruction-count slices (slow) or timeouts (asynchronous
        stops corrupted the run): these fire only at the given addresses.
        """
        hits = self.sync_hits

        def at_point(uc, addr, size, _ud):
            hits[addr] += 1
            if self.sync_due is not None and self.sync_due():
                self.sync_stops += 1
                uc.emu_stop()
        added = []
        for a in addrs:
            if a in self.sync_hooks:
                continue
            hits[a] = 0
            self.sync_hooks[a] = self.mu.hook_add(UC_HOOK_CODE, at_point, None, a, a)
            added.append(a)
        return added

    def remove_sync_point(self, a):
        h = self.sync_hooks.pop(a, None)
        if h is not None:
            self.mu.hook_del(h)
            self.sync_hits.pop(a, None)

    divide_faults = 0

    def _saturate_divide(self, eip) -> bool:
        """Handle a #DE from DIV/IDIV r32 by saturating the quotient and skipping it.

        The texture mapper's perspective divide can overflow on edge-on spans; the game
        installs no handler. Saturating keeps the frame going (at worst one bad span).
        """
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        cs = getattr(self, "_cs", None)
        if cs is None:
            cs = self._cs = Cs(CS_ARCH_X86, CS_MODE_32)
            cs.detail = True
        try:
            ins = next(cs.disasm(self.read(eip, 15), eip, 1))
        except (StopIteration, UcError):
            return False
        if ins.mnemonic not in ("idiv", "div") or ins.op_str.count(",") or "ptr" in ins.op_str:
            return False
        reg = ins.op_str.strip()
        if not reg.startswith("e") or len(reg) != 3:
            return False                       # only 32-bit register divisors
        divisor = self.reg(reg)
        edx, eax = self.reg("edx"), self.reg("eax")
        signed = ins.mnemonic == "idiv"
        if signed:
            num = (edx << 32 | eax)
            num = num - (1 << 64) if num & (1 << 63) else num
            d = divisor - (1 << 32) if divisor & 0x80000000 else divisor
            neg = (num < 0) != (d < 0)
            q = -0x80000000 if neg else 0x7FFFFFFF
        else:
            q = 0xFFFFFFFF
        self.set(eax=q & 0xFFFFFFFF, edx=0, eip=eip + ins.size)
        self.divide_faults += 1
        if self.divide_faults <= 5:
            self.log(f"[cpu] divide overflow at 0x{eip:08X} ({ins.mnemonic} {reg}={divisor:08X}), saturated")
        return True

    def _on_unmapped(self, uc, access, addr, size, value, _ud):
        self.stop_reason = f"unmapped access at 0x{addr:08X} (size {size}) from EIP 0x{self.reg('eip'):08X}"
        return False

    io_count = 0

    def _on_in(self, uc, port, size, _ud):
        self.io_count += 1
        h = self.port_in.get(port)
        if h:
            return h(self, size)
        self.unknown_ports[("in", port)] = self.unknown_ports.get(("in", port), 0) + 1
        return 0

    def _on_out(self, uc, port, size, value, _ud):
        self.io_count += 1
        h = self.port_out.get(port)
        if h:
            h(self, size, value)
            return
        self.unknown_ports[("out", port)] = self.unknown_ports.get(("out", port), 0) + 1

    # ---------------------------------------------------------------- running
    def run(self, begin, count=0, timeout_us=0):
        self.stop_reason = None
        try:
            self.mu.emu_start(begin, 0xFFFFFFFF, timeout=timeout_us, count=count)
        except UcError as e:
            if not self.stop_reason:
                self.stop_reason = f"emulation error at EIP 0x{self.reg('eip'):08X}: {e}"
        return self.stop_reason

    def enable_trace(self, depth=64):
        from collections import deque
        self.trace = deque(maxlen=depth)
        self.mu.hook_add(UC_HOOK_CODE, lambda uc, a, s, ud: self.trace.append(a))

    def disasm(self, addr, n=12):
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        cs = Cs(CS_ARCH_X86, CS_MODE_32)
        try:
            code = self.read(addr, n * 15)
        except UcError:
            return [f"  0x{addr:08X}: <unreadable>"]
        return [f"  0x{i.address:08X}: {i.mnemonic} {i.op_str}" for i in list(cs.disasm(code, addr))[:n]]
