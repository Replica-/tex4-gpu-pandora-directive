"""Draw the EXE's splash image (build_exe.cmd writes it to build/splash.png).
PyInstaller draws the status text over its bottom strip (see pandora.spec)."""
import os
import sys

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
import pygame

W, H = 520, 220


def main(out):
    pygame.init()
    s = pygame.Surface((W, H))
    for y in range(H):                                  # dark blue-grey gradient
        k = y / H
        pygame.draw.line(s, (int(18 + 14 * k), int(20 + 12 * k), int(30 + 22 * k)), (0, y), (W, y))
    pygame.draw.rect(s, (90, 96, 120), (0, 0, W, H), 2)
    big = pygame.font.SysFont("georgia", 30, bold=True)
    mid = pygame.font.SysFont("georgia", 20, italic=True)
    small = pygame.font.SysFont("segoeui", 14)
    s.blit(big.render("Tex Murphy", True, (230, 190, 120)), (24, 26))
    s.blit(mid.render("The Pandora Directive", True, (235, 235, 240)), (26, 66))
    s.blit(small.render("GPU renderer  ·  widescreen  ·  no DOSBox", True, (150, 160, 185)), (26, 104))
    pygame.draw.line(s, (70, 76, 100), (20, 170), (W - 20, 170), 1)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    pygame.image.save(s, out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join("build", "splash.png"))
