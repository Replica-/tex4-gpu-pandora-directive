"""Compare probe screenshots: percentage of 3D-viewport pixels that differ."""
import os
import sys
import pygame

SHOTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run", "shots")
VIEW = (10, 10, 438, 330)   # x0, y0, x1, y1 of the 3D view in 640x480 SVGA


def load(name):
    return pygame.image.load(os.path.join(SHOTS, name))


def diff(a, b, step=3):
    if a.get_size() != b.get_size():
        return 100.0
    x0, y0, x1, y1 = VIEW if a.get_width() == 640 else (0, 0, 320, 200)
    n = c = 0
    for y in range(y0, y1, step):
        for x in range(x0, x1, step):
            n += 1
            c += a.get_at((x, y)) != b.get_at((x, y))
    return 100 * c / n


if __name__ == "__main__":
    base_tag = sys.argv[1]
    tags = sys.argv[2:]
    base_end, base_start = load(f"{base_tag}_1_end.png"), load(f"{base_tag}_0_start.png")
    print(f"{base_tag}: start vs end {diff(base_start, base_end):5.1f}%")
    for t in tags:
        print(f"{t:10s} end vs {base_tag} end {diff(load(f'{t}_1_end.png'), base_end):5.1f}%   "
              f"start vs {base_tag} start {diff(load(f'{t}_0_start.png'), base_start):4.1f}%")
