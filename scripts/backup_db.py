"""Резервная копия SQLite-базы.

Копия делается через sqlite3 backup API — он корректно работает даже при
параллельной записи (WAL), в отличие от сырого Copy-Item.

Пример:
    python scripts/backup_db.py              # в backups/tablets-YYYYMMDD-HHMMSS.db
    python scripts/backup_db.py --keep 14    # хранить только последние 14 копий
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKUP_DIR = ROOT / "backups"


def resolve_db_path() -> Path:
    """Путь берётся из DATABASE_URL в .env, иначе — tablets.db в корне."""
    env = ROOT / ".env"
    if env.exists():
        match = re.search(
            r"^DATABASE_URL=sqlite:///(.+)$",
            env.read_text(encoding="utf-8"),
            re.M,
        )
        if match:
            raw = match.group(1).strip()
            path = Path(raw)
            return path if path.is_absolute() else ROOT / path
    return ROOT / "tablets.db"


def backup(db_path: Path, keep: int) -> Path:
    if not db_path.exists():
        raise SystemExit(f"База не найдена: {db_path}")

    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = BACKUP_DIR / f"tablets-{stamp}.db"

    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)  # атомарно и при живой записи
        finally:
            dst.close()
    finally:
        src.close()

    size = target.stat().st_size
    print(f"OK: {target} ({size} байт)")

    # Чистим старые копии
    old = sorted(BACKUP_DIR.glob("tablets-*.db"))[:-keep] if keep > 0 else []
    for path in old:
        path.unlink()
        print(f"  удалена старая копия: {path.name}")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Бэкап SQLite-базы проекта")
    parser.add_argument("--keep", type=int, default=30,
                        help="сколько копий хранить (0 — не чистить)")
    args = parser.parse_args()

    try:
        backup(resolve_db_path(), args.keep)
    except sqlite3.Error as exc:
        print(f"ОШИБКА бэкапа: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
