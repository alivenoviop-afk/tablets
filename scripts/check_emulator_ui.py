"""Разобрать UI-дамп эмулятора и показать видимый текст."""

import html
import os
import pathlib
import re
import subprocess

sdk = pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
adb = sdk / "platform-tools" / "adb.exe"

subprocess.run([str(adb), "shell", "uiautomator", "dump", "/sdcard/ui.xml"],
               capture_output=True, check=False)
raw = subprocess.run([str(adb), "exec-out", "cat", "/sdcard/ui.xml"],
                     capture_output=True, check=True).stdout.decode("utf-8", "ignore")
pathlib.Path("ui.xml").write_text(raw, encoding="utf-8")

texts = [html.unescape(t).strip() for t in re.findall(r'text="([^"]*)"', raw)]
print("VISIBLE TEXT:")
print(" | ".join(t for t in texts if t)[:1500])
print("\nactivity focus:")
out = subprocess.run([str(adb), "shell", "dumpsys", "window"],
                     capture_output=True, text=True).stdout
for line in out.splitlines():
    if "mCurrentFocus" in line:
        print(line.strip())
