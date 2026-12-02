"""Задать URL backend'а, который будет открывать APK пациента.

Пример:
    python scripts/set_apk_url.py http://192.168.1.10:8000
    python scripts/set_apk_url.py https://tablets.example.com
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "apk" / "capacitor.config.json"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(f"Использование: python {Path(sys.argv[0]).name} <URL>")
    url = sys.argv[1].rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise SystemExit("Нужен адрес вида http://... или https://...")

    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    config["server"]["url"] = url
    config["server"]["cleartext"] = url.startswith("http://")
    config["server"]["androidScheme"] = "https" if url.startswith("https://") else "http"
    CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"APK будет открывать: {url}")


if __name__ == "__main__":
    main()
