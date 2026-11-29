"""Mock up widescreen (854x480) layouts from a real UI screenshot and an 854-wide render."""
import os
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame

SH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run", "shots")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
pygame.init()
pygame.display.set_mode((1, 1))
ui = pygame.image.load(os.path.join(SH, "am_a_inter.png")).convert(24)
view = pygame.image.load(os.path.join(SH, "ws_854.png")).convert(24)
FILL = (70, 70, 78)
font = pygame.font.SysFont("arial", 13)


def frame(surf, rect):
    """Draw the game's metal view frame around rect using slices of the original border."""
    x, y, w, h = rect
    src = ui
    b = 12
    surf.blit(pygame.transform.scale(src.subsurface((b, 0, 426, b)), (w, b)), (x, y - b))          # top
    surf.blit(pygame.transform.scale(src.subsurface((b, 326, 426, b)), (w, b)), (x, y + h))         # bottom
    surf.blit(pygame.transform.scale(src.subsurface((0, b, b, 314)), (b, h)), (x - b, y))           # left
    surf.blit(pygame.transform.scale(src.subsurface((438, b, b, 314)), (b, h)), (x + w, y))         # right
    for cx, cy, sx, sy in ((x - b, y - b, 0, 0), (x + w, y - b, 438, 0), (x - b, y + h, 0, 326), (x + w, y + h, 438, 326)):
        surf.blit(src.subsurface((sx, sy, b, b)), (cx, cy))


def label(surf, text, pos):
    surf.blit(font.render(text, True, (230, 230, 120)), pos)


def layout_a():
    s = pygame.Surface((854, 480)); s.fill((0, 0, 0))
    vw, vh = 640, 324
    s.blit(pygame.transform.smoothscale(view, (vw, int(480 * vw / 854)))
           .subsurface((0, (int(480 * vw / 854) - vh) // 2, vw, vh)), (12, 12))
    frame(s, (12, 12, vw, vh))
    s.blit(ui.subsurface((450, 0, 190, 365)), (664, 0))           # right column, unchanged
    s.blit(ui.subsurface((0, 338, 450, 27)), (0, 338))            # verb bar
    s.fill(FILL, (450, 338, 214, 27))
    s.blit(ui.subsurface((0, 365, 370, 115)), (0, 365))           # message box
    s.fill(FILL, (370, 365, 214, 115))
    s.blit(ui.subsurface((370, 365, 270, 115)), (584, 365))       # A/B/?/C + boxes
    label(s, "outpaint", (500, 345)); label(s, "outpaint", (440, 410))
    return s


def layout_b():
    s = pygame.Surface((854, 480)); s.fill((0, 0, 0))
    vw, vh = 450, 324
    vx = 202
    v = pygame.transform.smoothscale(view, (int(854 * 324 / 480), 324))
    s.blit(v.subsurface(((v.get_width() - vw) // 2, 0, vw, vh)), (vx, 12))
    frame(s, (vx, 12, vw, vh))
    s.blit(ui.subsurface((450, 170, 190, 195)), (0, 143))         # inventory controls -> left
    s.fill(FILL, (0, 0, 190, 143))
    s.blit(ui.subsurface((450, 0, 190, 170)), (664, 0))           # item picture -> right
    s.fill(FILL, (664, 170, 190, 195))
    s.blit(ui.subsurface((0, 338, 450, 27)), (202, 338))          # verb bar under the view
    s.fill(FILL, (190, 338, 12, 27)); s.fill(FILL, (652, 338, 12, 27))
    s.blit(ui.subsurface((0, 365, 640, 115)), (107, 365))         # bottom row centred
    s.fill(FILL, (0, 365, 107, 115)); s.fill(FILL, (747, 365, 107, 115))
    label(s, "outpaint", (60, 60)); label(s, "outpaint", (730, 250)); label(s, "outpaint", (20, 420)); label(s, "outpaint", (770, 420))
    return s


a, b = layout_a(), layout_b()
sheet = pygame.Surface((854, 980)); sheet.fill((20, 20, 24))
sheet.blit(a, (0, 0)); sheet.blit(b, (0, 500))
label(sheet, "A: wide 3D view (640x324), UI on the right, bottom row split left/right", (8, 484))
label(sheet, "B: 3D view centred (450x324), inventory left, item picture right, bottom row centred", (8, 964))
out = os.path.join(SH, "widescreen_mockups.png")
pygame.image.save(sheet, out)
print(out)
