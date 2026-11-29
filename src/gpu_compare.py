"""Compare GPU-rendered frames with the game's software frames (run/draws/*.pkl).

  python gpu_compare.py [--scale 1] [--png N]   match rate per frame and per material type
"""
import argparse
import glob
import os
import pickle

import numpy as np

from gpu_render import GpuRenderer

RUN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run")


def soft_frame(d):
    v = d["view"]
    s = d["scale"]
    a = np.frombuffer(d["pixels"], dtype=np.uint8).reshape(v["h"] * s, v["pitch"])
    return a


def near_match(a, b):
    """True where a's value occurs in b's 3x3 neighbourhood (sub-pixel sampling differences)."""
    ok = np.zeros(a.shape, bool)
    bp = np.pad(b, 1, mode="edge")
    H, W = a.shape
    for dy in range(3):
        for dx in range(3):
            ok |= a == bp[dy:dy + H, dx:dx + W]
    return ok


def to_rgb(idx, pal):
    p = np.frombuffer(pal, dtype=np.uint8).reshape(256, 3).astype(np.uint16)
    p = np.minimum(255, p * 4 + (p >> 4)).astype(np.uint8)
    return p[idx]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--png", type=int, default=3, help="write side-by-side PNGs of the first N frames")
    ap.add_argument("--offset", type=float, default=0.5)
    ap.add_argument("--dir", default=os.path.join(RUN, "draws"))
    ap.add_argument("--tag", default="", help="prefix for the PNG names")
    ap.add_argument("--show", nargs="*", default=[], help="also write PNGs of these frame files")
    args = ap.parse_args()
    files = sorted(glob.glob(os.path.join(args.dir, "frame_*.pkl")))
    r = GpuRenderer()
    tot = []
    for i, f in enumerate(files):
        d = pickle.load(open(f, "rb"))
        v = d["view"]
        img = r.render(d["draws"], d["textures"], v["pitch"] // d["scale"], v["h"], scale=args.scale,
                       offset=args.offset)
        soft = soft_frame(d)
        if args.scale == 1 and d["scale"] == 1:
            same = (img == soft).mean()
            near = near_match(soft, img)
            tot.append(near.mean())
            print(f"{os.path.basename(f)} {v['w']}x{v['h']} draws={len(d['draws'])} tilted={d['tilted']} "
                  f"exact={same * 100:.2f}% near={near.mean() * 100:.2f}%")
        if i < args.png or os.path.basename(f) in args.show:
            import pygame
            a = to_rgb(soft, d["palette"])
            b = to_rgb(img, d["palette"])
            if b.shape != a.shape:
                a = np.repeat(np.repeat(a, args.scale, 0), args.scale, 1)
            diff = np.zeros_like(a)
            if a.shape == b.shape:
                m = ~near_match(soft, img) if args.scale == 1 else np.zeros(a.shape[:2], bool)
                diff[m] = (255, 0, 255)
            out = np.concatenate([a, b, diff], axis=1)
            surf = pygame.surfarray.make_surface(out.swapaxes(0, 1))
            p = os.path.join(RUN, "shots", f"gpu_cmp_{args.tag}{i}_x{args.scale}.png")
            pygame.image.save(surf, p)
            print("  wrote", p)
    if tot:
        print(f"mean near-match {np.mean(tot) * 100:.2f}%  (min {np.min(tot) * 100:.2f}%)")
    print(r.stats)


if __name__ == "__main__":
    main()
