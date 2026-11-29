"""Tile probe screenshots into one labelled image: python contact_sheet.py OUT.png tag1 tag2 ..."""
import os
import sys
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame

SHOTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run", "shots")

pygame.font.init()
out, tags = sys.argv[1], sys.argv[2:]
imgs = [pygame.image.load(os.path.join(SHOTS, t if t.endswith(".png") else t + "_1_end.png")) for t in tags]
w, h = imgs[0].get_size()
cols = min(3, len(imgs))
rows = (len(imgs) + cols - 1) // cols
sheet = pygame.Surface((w * cols, h * rows))
font = pygame.font.SysFont("arial", 14)
for i, (t, im) in enumerate(zip(tags, imgs)):
    x, y = (i % cols) * w, (i // cols) * h
    sheet.blit(pygame.transform.scale(im, (w, h)), (x, y))
    sheet.blit(font.render(t, True, (255, 255, 0)), (x + 4, y + 4))
pygame.image.save(sheet, os.path.join(SHOTS, out))
print(os.path.join(SHOTS, out))
