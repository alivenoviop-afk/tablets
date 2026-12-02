"""Проверка собранных APK: размер и вшитый адрес backend'а."""

import json
import pathlib
import zipfile

for name in ("tablets-patient-debug.apk", "tablets-patient-debug-emulator.apk"):
    path = pathlib.Path(name)
    if not path.exists():
        print(f"{name}: MISSING")
        continue
    with zipfile.ZipFile(path) as archive:
        config_name = next(
            n for n in archive.namelist() if n.endswith("capacitor.config.json")
        )
        config = json.loads(archive.read(config_name))
    print(
        f"{path.name}: {path.stat().st_size} bytes | "
        f"url={config['server']['url']} | appId={config['appId']}"
    )
