"""Дообучение YOLO на детекцию таблеток.

Данные: https://huggingface.co/datasets/Ultralytics/Medical-pills
        https://github.com/usuyama/ePillID-benchmark

data.yaml:
    path: ../datasets/pills
    train: images/train
    val: images/val
    names:
      0: pill

Запуск: python training/train_pill.py --data datasets/pills/data.yaml
"""

from __future__ import annotations

import argparse


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True, help="путь к data.yaml")
    parser.add_argument("--weights", default="yolov8n.pt")
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--project", default="runs/pill")
    args = parser.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.weights)
    model.train(
        data=args.data,
        epochs=args.epochs,
        imgsz=args.imgsz,
        project=args.project,
        name="detector",
        exist_ok=True,
    )
    model.val()
    model.export(format="onnx")  # для MediaPipe / мобильного инференса


if __name__ == "__main__":
    main()
