"""Sound Blaster 16 (DSP + 8237 DMA + IRQ) and MPU-401 (UART mode) emulation.

Digital audio: the game's HMI driver programs the DSP and a DMA channel; we pull the
samples out of emulated memory at the playback rate (driven by the machine clock, so
record/replay stays deterministic), stream them to the speakers, and raise the IRQ at
every block boundary so the driver refills its buffer.

MIDI: bytes written to the MPU-401 data port are parsed into MIDI messages and sent to
the Windows MIDI mapper (Microsoft GS Wavetable Synth by default) through winmm.
"""
import collections
import ctypes
import threading

import numpy as np

OUT_RATE = 44100

DMA_PAGE_PORT = {0: 0x87, 1: 0x83, 2: 0x81, 3: 0x82, 5: 0x8B, 6: 0x89, 7: 0x8A}


class DmaChannel:
    __slots__ = ("base_addr", "base_count", "page", "mode", "masked", "cur_addr", "cur_count", "tc")

    def __init__(self):
        self.base_addr = self.base_count = self.page = self.mode = 0
        self.masked = True
        self.cur_addr = self.cur_count = 0
        self.tc = False


class Dma:
    """Both 8237 controllers. Channels 0-3 are 8-bit, 4-7 are 16-bit (word units)."""

    def __init__(self, m):
        self.m = m
        self.ch = [DmaChannel() for _ in range(8)]
        self.flip = [False, False]
        for c in range(4):
            m.port_out[c * 2] = self._mk_addr_out(c)
            m.port_out[c * 2 + 1] = self._mk_count_out(c)
            m.port_in[c * 2] = self._mk_addr_in(c)
            m.port_in[c * 2 + 1] = self._mk_count_in(c)
        for c in range(4, 8):
            p = 0xC0 + (c - 4) * 4
            m.port_out[p] = self._mk_addr_out(c)
            m.port_out[p + 2] = self._mk_count_out(c)
            m.port_in[p] = self._mk_addr_in(c)
            m.port_in[p + 2] = self._mk_count_in(c)
        for c, port in DMA_PAGE_PORT.items():
            m.port_out[port] = self._mk_page_out(c)
            m.port_in[port] = lambda mm, s, c=c: self.ch[c].page
        m.port_out[0x0A] = lambda mm, s, v: self._single_mask(0, v)
        m.port_out[0xD4] = lambda mm, s, v: self._single_mask(1, v)
        m.port_out[0x0B] = lambda mm, s, v: self._mode(0, v)
        m.port_out[0xD6] = lambda mm, s, v: self._mode(1, v)
        m.port_out[0x0C] = lambda mm, s, v: self.flip.__setitem__(0, False)
        m.port_out[0xD8] = lambda mm, s, v: self.flip.__setitem__(1, False)
        m.port_out[0x0D] = lambda mm, s, v: self._master_clear(0)
        m.port_out[0xDA] = lambda mm, s, v: self._master_clear(1)
        m.port_out[0x0F] = lambda mm, s, v: self._all_mask(0, v)
        m.port_out[0xDE] = lambda mm, s, v: self._all_mask(1, v)
        m.port_in[0x08] = lambda mm, s: self._status(0)
        m.port_in[0xD0] = lambda mm, s: self._status(1)
        for p in (0x09, 0x0E, 0xD2, 0xDC):
            m.port_out.setdefault(p, lambda mm, s, v: None)

    def _ctl(self, c):
        return 0 if c < 4 else 1

    def _toggle(self, c):
        k = self._ctl(c)
        first = not self.flip[k]
        self.flip[k] = not self.flip[k]
        return first

    def _mk_addr_out(self, c):
        def f(m, s, v):
            ch = self.ch[c]
            if self._toggle(c):
                ch.base_addr = (ch.base_addr & 0xFF00) | (v & 0xFF)
            else:
                ch.base_addr = (ch.base_addr & 0x00FF) | ((v & 0xFF) << 8)
            ch.cur_addr = ch.base_addr
        return f

    def _mk_count_out(self, c):
        def f(m, s, v):
            ch = self.ch[c]
            if self._toggle(c):
                ch.base_count = (ch.base_count & 0xFF00) | (v & 0xFF)
            else:
                ch.base_count = (ch.base_count & 0x00FF) | ((v & 0xFF) << 8)
            ch.cur_count = ch.base_count
        return f

    def _mk_addr_in(self, c):
        def f(m, s):
            ch = self.ch[c]
            return (ch.cur_addr & 0xFF) if self._toggle(c) else ((ch.cur_addr >> 8) & 0xFF)
        return f

    def _mk_count_in(self, c):
        def f(m, s):
            ch = self.ch[c]
            return (ch.cur_count & 0xFF) if self._toggle(c) else ((ch.cur_count >> 8) & 0xFF)
        return f

    def _mk_page_out(self, c):
        def f(m, s, v):
            self.ch[c].page = v & 0xFF
        return f

    def _single_mask(self, k, v):
        self.ch[k * 4 + (v & 3)].masked = bool(v & 4)

    def _all_mask(self, k, v):
        for i in range(4):
            self.ch[k * 4 + i].masked = bool(v & (1 << i))

    def _mode(self, k, v):
        ch = self.ch[k * 4 + (v & 3)]
        ch.mode = v & 0xFF

    def _master_clear(self, k):
        self.flip[k] = False
        for i in range(4):
            self.ch[k * 4 + i].masked = True

    def _status(self, k):
        v = 0
        for i in range(4):
            ch = self.ch[k * 4 + i]
            if ch.tc:
                v |= 1 << i
                ch.tc = False
        return v

    def auto_init(self, c):
        return bool(self.ch[c].mode & 0x10)

    def read(self, c, nbytes) -> bytes:
        """Transfer nbytes (even for 16-bit channels) from memory, wrapping on auto-init."""
        ch = self.ch[c]
        unit = 2 if c >= 4 else 1
        out = bytearray()
        want = nbytes // unit
        while want > 0:
            if ch.cur_count == 0xFFFF and ch.tc and not self.auto_init(c):
                break
            if unit == 1:
                phys = (ch.page << 16) | ch.cur_addr
            else:
                phys = ((ch.page & 0xFE) << 16) | ((ch.cur_addr << 1) & 0x1FFFF)
            remaining = ch.cur_count + 1
            n = min(want, remaining, 0x10000 - ch.cur_addr)
            out += self.m.read(phys, n * unit)
            want -= n
            ch.cur_addr = (ch.cur_addr + n) & 0xFFFF
            ch.cur_count = (ch.cur_count - n) & 0xFFFF
            if n == remaining:        # terminal count
                ch.tc = True
                if self.auto_init(c):
                    ch.cur_addr, ch.cur_count = ch.base_addr, ch.base_count
                else:
                    ch.cur_count = 0xFFFF
                    break
        return bytes(out)


class AudioOut:
    """Stereo int16 ring buffer played by a sounddevice callback stream."""

    def __init__(self, log, enabled=True, wav_path=None):
        self.log = log
        self.buf = collections.deque()
        self.queued = 0
        self.lock = threading.Lock()
        self.stream = None
        self.wav = None
        self.max_queued = OUT_RATE // 4          # cap latency at ~250 ms
        if wav_path:
            import wave
            self.wav = wave.open(wav_path, "wb")
            self.wav.setnchannels(2); self.wav.setsampwidth(2); self.wav.setframerate(OUT_RATE)
            self.stream = True               # marks "output active" for the emulator
            log(f"[sound] recording audio to {wav_path}")
            return
        if not enabled:
            return
        try:
            import sounddevice as sd
            self.stream = sd.OutputStream(samplerate=OUT_RATE, channels=2, dtype="int16",
                                          blocksize=512, latency="low", callback=self._cb)
            self.stream.start()
            log(f"[sound] audio output {self.stream.device} at {OUT_RATE} Hz")
        except Exception as e:  # no device, headless, etc.
            log(f"[sound] no audio output: {e!r}")
            self.stream = None

    def _cb(self, outdata, frames, time_info, status):
        filled = 0
        with self.lock:
            while filled < frames and self.buf:
                chunk = self.buf[0]
                take = min(frames - filled, len(chunk))
                outdata[filled:filled + take] = chunk[:take]
                filled += take
                if take == len(chunk):
                    self.buf.popleft()
                else:
                    self.buf[0] = chunk[take:]
            self.queued -= filled
        if filled < frames:
            outdata[filled:] = 0

    def push(self, stereo_i16):
        if self.stream is None or not len(stereo_i16):
            return
        if self.wav is not None:
            self.wav.writeframes(stereo_i16.tobytes())
            return
        with self.lock:
            self.buf.append(stereo_i16)
            self.queued += len(stereo_i16)
            while self.queued > self.max_queued and self.buf:   # drop oldest if far behind
                self.queued -= len(self.buf.popleft())

    def close(self):
        if self.wav is not None:
            self.wav.close()
        elif self.stream is not None:
            self.stream.stop()
            self.stream.close()


class Midi:
    """MIDI byte stream -> Windows MIDI mapper via winmm (short messages only)."""

    LEN = {0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xC0: 1, 0xD0: 1, 0xE0: 2}

    def __init__(self, log, enabled=True):
        self.log = log
        self.handle = None
        self.status = 0
        self.data = []
        self.in_sysex = False
        self.sent = 0
        if not enabled:
            return
        try:
            self.winmm = ctypes.WinDLL("winmm")
            h = ctypes.c_void_p()
            r = self.winmm.midiOutOpen(ctypes.byref(h), ctypes.c_uint(0xFFFFFFFF), None, None, 0)
            if r == 0:
                self.handle = h
                log("[midi] opened the Windows MIDI mapper")
            else:
                log(f"[midi] midiOutOpen failed ({r})")
        except Exception as e:
            log(f"[midi] unavailable: {e!r}")

    notes = 0

    def _send(self, status, d1=0, d2=0):
        self.sent += 1
        if (status & 0xF0) == 0x90 and d2:
            self.notes += 1
        if self.handle is not None:
            self.winmm.midiOutShortMsg(self.handle, ctypes.c_uint(status | (d1 << 8) | (d2 << 16)))

    def byte(self, b):
        b &= 0xFF
        if b >= 0xF8:                   # real-time: pass through, keep running status
            return
        if self.in_sysex:
            if b == 0xF7 or b & 0x80:
                self.in_sysex = False   # sysex dropped (GS/GM resets are not needed)
            if b == 0xF7:
                return
        if b == 0xF0:
            self.in_sysex = True
            return
        if b & 0x80:
            self.status = b
            self.data = []
            return
        if not self.status:
            return
        self.data.append(b)
        need = self.LEN.get(self.status & 0xF0, 0)
        if need and len(self.data) >= need:
            self._send(self.status, self.data[0], self.data[1] if need > 1 else 0)
            self.data = []              # running status

    def all_notes_off(self):
        for ch in range(16):
            self._send(0xB0 | ch, 123, 0)

    def close(self):
        if self.handle is not None:
            self.all_notes_off()
            self.winmm.midiOutReset(self.handle)
            self.winmm.midiOutClose(self.handle)
            self.handle = None


class SoundBlaster16:
    ARGS = {0x10: 1, 0x14: 2, 0x16: 2, 0x17: 2, 0x24: 2, 0x40: 1, 0x41: 2, 0x42: 2, 0x48: 2,
            0x74: 2, 0x75: 2, 0x76: 2, 0x77: 2, 0x80: 2, 0xE0: 1, 0xE4: 1, 0xF8: 0}

    def __init__(self, m, log, base=0x220, irq=5, dma8=1, dma16=5, audio=None):
        self.m, self.log = m, log
        self.base, self.irq, self.dma8, self.dma16 = base, irq, dma8, dma16
        self.dma = Dma(m)
        self.audio = audio
        self.out = collections.deque()
        self.cmd = None
        self.args = []
        self.reset_latch = 0
        self.rate = 22050
        self.block = 0x7FF
        self.mixer_index = 0
        self.mixer = bytearray(256)
        self.mixer[0x80] = {2: 1, 5: 2, 7: 4, 10: 8}.get(irq, 2)
        self.mixer[0x81] = (1 << dma8) | (1 << dma16)
        self.irq_status = 0          # bit0 8-bit, bit1 16-bit
        self.irq_pending = False
        self.play = None             # dict: bits, stereo, signed, auto, bytes_left, block_bytes, chan
        self.frac = 0.0
        self.last_clock = None
        self.unknown = set()
        b = base
        m.port_out[b + 6] = self._reset
        m.port_in[b + 0xA] = self._read_data
        m.port_out[b + 0xC] = self._write
        m.port_in[b + 0xC] = lambda mm, s: 0x00          # always ready for writes
        m.port_in[b + 0xE] = self._read_status_ack8
        m.port_in[b + 0xF] = self._ack16
        m.port_out[b + 4] = lambda mm, s, v: setattr(self, "mixer_index", v & 0xFF)
        m.port_out[b + 5] = self._mixer_write
        m.port_in[b + 5] = self._mixer_read
        m.port_in[b + 4] = lambda mm, s: self.mixer_index
        for p in range(b, b + 0x10):
            m.port_in.setdefault(p, lambda mm, s: 0xFF)
            m.port_out.setdefault(p, lambda mm, s, v: None)

    @property
    def vector(self):
        return 0x08 + self.irq if self.irq < 8 else 0x70 + self.irq - 8

    # ---------------------------------------------------------------- ports
    def _reset(self, m, s, v):
        if v & 1:
            self.reset_latch = 1
        elif self.reset_latch:
            self.reset_latch = 0
            self.out.clear()
            self.out.append(0xAA)
            self.cmd = None
            self.play = None

    def _read_data(self, m, s):
        return self.out.popleft() if self.out else 0xFF

    def _read_status_ack8(self, m, s):
        self.irq_status &= ~1
        return 0x80 if self.out else 0x00

    def _ack16(self, m, s):
        self.irq_status &= ~2
        return 0xFF

    def _mixer_write(self, m, s, v):
        i = self.mixer_index
        if i == 0x00:
            self.mixer = bytearray(256)
        elif i not in (0x80, 0x81, 0x82):
            self.mixer[i] = v & 0xFF

    def _mixer_read(self, m, s):
        i = self.mixer_index
        if i == 0x82:
            return self.irq_status
        return self.mixer[i]

    def _write(self, m, s, v):
        v &= 0xFF
        if self.cmd is None:
            self.cmd = v
            self.args = []
            n = self._nargs(v)
            if n == 0:
                self._exec()
            return
        self.args.append(v)
        if len(self.args) >= self._nargs(self.cmd):
            self._exec()

    def _nargs(self, c):
        if 0xB0 <= c <= 0xCF:
            return 3
        return self.ARGS.get(c, 0)

    # ---------------------------------------------------------------- DSP commands
    def _start(self, bits, stereo, signed, auto, length_units):
        chan = self.dma16 if bits == 16 else self.dma8
        unit = 2 if bits == 16 else 1
        block_bytes = length_units * unit
        self.play = {"bits": bits, "stereo": stereo, "signed": signed, "auto": auto,
                     "block": block_bytes, "left": block_bytes, "chan": chan, "paused": False}
        ch = self.dma.ch[chan]
        if chan >= 4:
            phys = ((ch.page & 0xFE) << 16) | ((ch.base_addr << 1) & 0x1FFFF)
            size = (ch.base_count + 1) * 2
        else:
            phys = (ch.page << 16) | ch.base_addr
            size = ch.base_count + 1
        self.dma_buf = (phys, size)
        self.log(f"[sb16] start {bits}-bit {'stereo' if stereo else 'mono'} "
                 f"{'auto' if auto else 'single'} {self.rate} Hz block {block_bytes} bytes DMA {chan}: "
                 f"buffer 0x{phys:05X} size {size} (page {ch.page:02X} addr {ch.base_addr:04X} "
                 f"count {ch.base_count:04X} mode {ch.mode:02X} masked {ch.masked})")

    def _exec(self):
        c, a = self.cmd, self.args
        self.cmd = None
        if c == 0xE1:
            self.out.extend([4, 5])                   # DSP 4.05 (SB16)
        elif c == 0xE0:
            self.out.append((~a[0]) & 0xFF)
        elif c == 0xE3:
            self.out.extend(b"COPYRIGHT (C) CREATIVE TECHNOLOGY LTD, 1992.\0")
        elif c == 0xE4:
            self._test = a[0]
        elif c == 0xE8:
            self.out.append(getattr(self, "_test", 0))
        elif c in (0xD1, 0xD3):
            pass
        elif c == 0xD8:
            self.out.append(0xFF)
        elif c == 0x40:
            self.rate = max(4000, 1000000 // (256 - a[0]))
        elif c in (0x41, 0x42):
            self.rate = max(4000, (a[0] << 8) | a[1])
        elif c == 0x48:
            self.block = a[0] | (a[1] << 8)
        elif c == 0x14:
            self._start(8, False, False, False, (a[0] | (a[1] << 8)) + 1)
        elif c == 0x1C:
            self._start(8, False, False, True, self.block + 1)
        elif c in (0x90, 0x91):
            self._start(8, False, False, c == 0x90, self.block + 1)
        elif 0xB0 <= c <= 0xCF:
            bits = 16 if c < 0xC0 else 8
            mode = a[0]
            self._start(bits, bool(mode & 0x20), bool(mode & 0x10), bool(c & 0x04),
                        (a[1] | (a[2] << 8)) + 1)
        elif c in (0xD0, 0xD5):
            if self.play:
                self.play["paused"] = True
        elif c in (0xD4, 0xD6):
            if self.play:
                self.play["paused"] = False
        elif c in (0xD9, 0xDA):
            if self.play:
                self.play["auto"] = False
        elif c == 0xF2:
            self._raise(1)
        elif c == 0xF3:
            self._raise(2)
        elif c == 0x10:
            pass                                       # direct DAC sample: ignored
        elif c == 0x80:
            pass                                       # silence block: ignored
        else:
            if c not in self.unknown:
                self.unknown.add(c)
                self.log(f"[sb16] unhandled DSP command 0x{c:02X} args {a}")

    def _raise(self, bit):
        self.irq_status |= bit
        self.irq_pending = True

    # ---------------------------------------------------------------- playback
    def advance(self, now):
        """Consume DMA data for the elapsed machine time; raise IRQs at block ends."""
        if self.last_clock is None:
            self.last_clock = now
            return
        dt = min(now - self.last_clock, 0.1)
        self.last_clock = now
        p = self.play
        if p is None or p["paused"] or self.dma.ch[p["chan"]].masked or dt <= 0:
            return
        frame_bytes = (p["bits"] // 8) * (2 if p["stereo"] else 1)
        self.frac += self.rate * dt
        frames = int(self.frac)
        self.frac -= frames
        nbytes = frames * frame_bytes
        while nbytes > 0 and self.play is p:
            take = min(nbytes, p["left"])
            data = self.dma.read(p["chan"], take)
            self._emit(data, p)
            nbytes -= take
            p["left"] -= take
            if p["left"] <= 0:
                self._raise(2 if p["bits"] == 16 else 1)
                if p["auto"]:
                    p["left"] = p["block"]
                else:
                    self.play = None
            if len(data) < take:
                break

    def _emit(self, data, p):
        if self.audio is None or self.audio.stream is None or not data:
            return
        if p["bits"] == 16:
            s = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32)
            if not p["signed"]:
                s -= 32768
        else:
            s = np.frombuffer(data, dtype=np.uint8).astype(np.float32)
            s = (s - 128) * 256 if not p["signed"] else s.view(np.int8).astype(np.float32) * 256
        if p["stereo"]:
            s = s[: len(s) // 2 * 2].reshape(-1, 2)
        else:
            s = np.repeat(s[:, None], 2, axis=1)
        if len(s) < 2:
            return
        n_out = max(1, int(round(len(s) * OUT_RATE / self.rate)))
        x = np.linspace(0, len(s) - 1, n_out)
        i0 = np.floor(x).astype(int)
        i1 = np.minimum(i0 + 1, len(s) - 1)
        w = (x - i0)[:, None]
        out = s[i0] * (1 - w) + s[i1] * w
        self.audio.push(np.clip(out, -32768, 32767).astype(np.int16))


class Mpu401:
    def __init__(self, m, log, base=0x330, midi=None):
        self.m, self.log, self.midi = m, log, midi
        self.out = collections.deque()
        self.uart = False
        m.port_out[base] = self._data_out
        m.port_in[base] = lambda mm, s: self.out.popleft() if self.out else 0xFE
        m.port_out[base + 1] = self._cmd
        # status: bit7 clear = data available to read, bit6 clear = ready for a write
        m.port_in[base + 1] = lambda mm, s: 0x00 if self.out else 0x80

    def _cmd(self, m, s, v):
        v &= 0xFF
        if v == 0xFF:
            self.uart = False
            self.out.append(0xFE)
            if self.midi:
                self.midi.all_notes_off()
        elif v == 0x3F:
            self.uart = True
            self.out.append(0xFE)
            self.log("[mpu401] UART mode")
        else:
            self.out.append(0xFE)

    def _data_out(self, m, s, v):
        if self.midi:
            self.midi.byte(v)


def install(m, log, audio_enabled=True, midi_enabled=True, wav_path=None):
    audio = AudioOut(log, enabled=audio_enabled, wav_path=wav_path)
    sb = SoundBlaster16(m, log, audio=audio)
    midi = Midi(log, enabled=midi_enabled)
    mpu = Mpu401(m, log, midi=midi)
    m.sound = sb
    m.midi = midi
    return sb, mpu, audio, midi
