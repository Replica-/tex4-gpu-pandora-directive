"""Map the LE image of TEX4.EXE into a Unicorn 32-bit flat address space and run it.

Proof of concept: stop at the first interrupt, I/O access, or fault and report it.
"""
import sys
from unicorn import Uc, UcError, UC_ARCH_X86, UC_MODE_32, UC_PROT_ALL, UC_HOOK_INTR, UC_HOOK_MEM_UNMAPPED
from unicorn.x86_const import UC_X86_REG_EIP, UC_X86_REG_ESP, UC_X86_REG_EAX
from le_parse import parse_le, summarize

GAME_EXE = r"D:\SteamLibrary\steamapps\common\Tex Murphy 4\TEX4\TEX4.EXE"
PAGE = 0x1000


def load_image(blob: bytes):
    img = parse_le(blob)
    # Page data offsets: LE object page table gives offsets relative to the data pages base.
    base = img.file_data_base
    print(summarize(img))
    print(f"data pages base: 0x{base:X}, first page entry offset: 0x{img.pages[0].data_offset:X}, size {img.pages[0].data_size}")
    return img, base


def map_objects(mu: Uc, img, blob: bytes, data_base: int):
    # The object page table's offset field does not decode cleanly yet (the page-offset
    # shift reads as nonsense), so this assumes pages are stored back to back, one 4 KiB
    # page each, from data_base. That layout produces plausible DOS/4GW code at the entry
    # point (see notes), but it is unverified and may break on compressed/iterated pages.
    for obj in img.objects:
        size = (obj.virt_size + PAGE - 1) & ~(PAGE - 1)
        mu.mem_map(obj.base_addr, size, UC_PROT_ALL)  # unmapped tail stays zero-filled
        for n in range(obj.page_count):
            global_idx = obj.page_map_index - 1 + n
            dst = obj.base_addr + n * PAGE
            src = data_base + global_idx * PAGE
            mu.mem_write(dst, blob[src:src + PAGE])


def main():
    with open(GAME_EXE, "rb") as f:
        blob = f.read()
    img, data_base = load_image(blob)

    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    map_objects(mu, img, blob, data_base)

    eip_obj = img.objects[img.eip_obj - 1]
    esp_obj = img.objects[img.esp_obj - 1]
    entry = eip_obj.base_addr + img.eip
    stack_top = esp_obj.base_addr + img.esp
    mu.reg_write(UC_X86_REG_EIP, entry)
    mu.reg_write(UC_X86_REG_ESP, stack_top)
    print(f"entry 0x{entry:X}, stack 0x{stack_top:X}")

    def on_intr(uc, intno, _ud):
        eip = uc.reg_read(UC_X86_REG_EIP)
        eax = uc.reg_read(UC_X86_REG_EAX)
        print(f"INT 0x{intno:02X} at 0x{eip:X}, EAX=0x{eax:08X}")
        uc.emu_stop()

    def on_unmapped(uc, access, addr, size, value, _ud):
        eip = uc.reg_read(UC_X86_REG_EIP)
        print(f"unmapped access at 0x{addr:X} size {size} from EIP 0x{eip:X}")
        return False

    mu.hook_add(UC_HOOK_INTR, on_intr)
    mu.hook_add(UC_HOOK_MEM_UNMAPPED, on_unmapped)

    try:
        mu.emu_start(entry, 0, count=2_000_000)
        print("stopped (instruction limit or stop request)")
    except UcError as e:
        eip = mu.reg_read(UC_X86_REG_EIP)
        print(f"emulation error at EIP 0x{eip:X}: {e}")


if __name__ == "__main__":
    main()
