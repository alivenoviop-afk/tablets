"""Проверка публичного доступа: читает адрес из .env, а не хардкодит.

Раньше BASE был захардкожен и постоянно отставал от реального URL туннеля.
"""

import re
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def base_url() -> str:
    env = ROOT / ".env"
    if env.exists():
        match = re.search(
            r"^FRONTEND_BASE_URL=(\S+)", env.read_text(encoding="utf-8"), re.M
        )
        if match:
            return match.group(1).rstrip("/")
    raise SystemExit("FRONTEND_BASE_URL не найден в .env")


def main() -> None:
    base = base_url()
    print(f"BASE = {base}")
    for path in ["/api/v1/health", "/", "/guardian/", "/app.js"]:
        r = httpx.get(base + path, timeout=30)
        print(path, r.status_code, r.headers.get("content-type"))
        if path.endswith("health"):
            print(" ", r.text[:200])


if __name__ == "__main__":
    main()
