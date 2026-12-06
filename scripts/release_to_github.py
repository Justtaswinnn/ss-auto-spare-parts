"""Interactive helper to bump version, run tests, commit, tag, and push to GitHub."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def _run(cmd: list[str]) -> int:
    print(">", " ".join(cmd))
    return subprocess.call(cmd, cwd=str(ROOT))


def main() -> int:
    cfg_path = ROOT / "app" / "config.py"
    iss_paths = [
        ROOT / "packaging" / "installer.iss",
        ROOT / "packaging" / "updater.iss",
    ]

    cfg_text = cfg_path.read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', cfg_text)
    current_ver = match.group(1) if match else "1.0.0"

    print(f"Current version: v{current_ver}")
    new_ver = input("Enter new release version (e.g. 1.0.1): ").strip().lstrip("vV")
    if not re.match(r"^\d+\.\d+\.\d+$", new_ver):
        print("Invalid version format. Use X.Y.Z such as 1.0.1")
        return 1

    notes = input("Short release summary (optional): ").strip() or f"Release v{new_ver}"

    # Stamp version
    cfg_updated = re.sub(
        r'APP_VERSION\s*=\s*"[^"]+"',
        f'APP_VERSION = "{new_ver}"',
        cfg_text,
        count=1,
    )
    cfg_path.write_text(cfg_updated, encoding="utf-8")

    for iss_path in iss_paths:
        if iss_path.is_file():
            iss_text = iss_path.read_text(encoding="utf-8")
            iss_updated = re.sub(
                r'#define MyAppVersion "[^"]+"',
                f'#define MyAppVersion "{new_ver}"',
                iss_text,
                count=1,
            )
            iss_path.write_text(iss_updated, encoding="utf-8")

    # Run tests first
    py = ROOT / ".venv" / "Scripts" / "python.exe"
    py_exe = str(py if py.is_file() else sys.executable)
    env_cmd = [
        "cmd",
        "/c",
        f'set QT_QPA_PLATFORM=offscreen && "{py_exe}" -m pytest -v',
    ]
    if _run(env_cmd) != 0:
        print("Tests failed! Aborting release.")
        return 1

    if _run(["git", "add", "-A"]) != 0:
        return 1
    if _run(["git", "commit", "-m", f"Release v{new_ver}: {notes}"]) != 0:
        print("Nothing new to commit or commit failed.")
    if _run(["git", "tag", "-a", f"v{new_ver}", "-m", notes]) != 0:
        return 1
    if _run(["git", "push", "origin", "HEAD", "--tags"]) != 0:
        print("Git push failed. Make sure GitHub remote & login are configured.")
        return 1

    print(
        f"\nPushed v{new_ver} to GitHub! GitHub Actions is now building the release.\n"
        "In ~3 minutes, all store PCs will automatically detect and offer this update."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
