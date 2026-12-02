"""Дообучение temporal-модели глотка на MMAction2.

Рекомендуемые конфиги (внутри MMAction2):
  configs/recognition/tsm/tsm_r50_1x1x8_50e_kinetics400_rgb.py
  configs/recognition/slowfast/slowfast_r50_4x16x1_256e_kinetics400_rgb.py

Сначала подготовь свой датасет в формате MMAction2 (annotation txt + видео/кадры),
затем:
    python training/train_swallow.py \
        --mmaction-dir D:/src/mmaction2 \
        --config configs/recognition/tsm/my_swallow.py \
        --work-dir runs/swallow
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mmaction-dir", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--work-dir", default="runs/swallow")
    parser.add_argument("--gpus", type=int, default=1)
    args = parser.parse_args()

    root = Path(args.mmaction_dir).resolve()
    train_py = root / "tools" / "train.py"
    if not train_py.exists():
        raise SystemExit(f"Не найден {train_py} — проверь --mmaction-dir")

    cmd = [
        sys.executable,
        str(train_py),
        args.config,
        "--work-dir",
        str(Path(args.work_dir).resolve()),
    ]
    if args.gpus:
        cmd += ["--gpus", str(args.gpus)]

    print(" ".join(cmd))
    subprocess.run(cmd, cwd=root, check=True)


if __name__ == "__main__":
    main()
