"""Утилита preparations: разбить размеченные клипы на train/val.

Ожидает папку с подпапками классов:
    data/swallow/swallow/*.mp4
    data/swallow/no_swallow/*.mp4
"""

from __future__ import annotations

import argparse
import random
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--val-frac", type=float, default=0.2)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    src = Path(args.source)
    out = Path(args.out)

    for class_dir in sorted(p for p in src.iterdir() if p.is_dir()):
        files = sorted(class_dir.glob("*.*"))
        rng.shuffle(files)
        n_val = max(1, int(len(files) * args.val_frac))
        splits = {"val": files[:n_val], "train": files[n_val:]}

        for split, items in splits.items():
            dest = out / split / class_dir.name
            dest.mkdir(parents=True, exist_ok=True)
            for f in items:
                shutil.copy2(f, dest / f.name)

        print(f"{class_dir.name}: train={len(splits['train'])} val={len(splits['val'])}")


if __name__ == "__main__":
    main()
