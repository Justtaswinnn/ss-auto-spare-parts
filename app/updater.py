"""Online and USB offline application updater for SS AUTO SPARE PARTS."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import ssl
import subprocess
import sys
from typing import Callable
import urllib.parse
import urllib.request
import zipfile

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None  # type: ignore[assignment]

from app.config import APP_VERSION, DATA_DIR, get_app_root
from app.database import DatabaseManager

PROTECTED_ROOT_NAMES = {
    "store_data",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".git",
    "dist",
    "build",
}

PACKAGE_TOP_FILES = (
    "main.py",
    "requirements.txt",
    "run_app.bat",
    "build_exe.bat",
    "README.md",
)


@dataclass
class UpdateManifest:
    """Metadata describing an available online or USB update package."""

    version: str
    download_url: str = ""
    release_notes: str = ""
    sha256: str = ""
    source_kind: str = "online"
    file_count: int = 0
    files: list[str] = field(default_factory=list)


@dataclass
class UpdateResult:
    """Outcome summary after staging/applying an update."""

    from_version: str
    to_version: str
    backup_db_path: str
    backup_app_path: str
    files_updated: int
    restart_required: bool = True
    pending_frozen_swap: bool = False
    swap_script_path: str = ""


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parse version text like 'v1.2.3' into a comparable integer tuple."""
    cleaned = (version_str or "").strip().lstrip("vV")
    parts: list[int] = []
    for token in cleaned.replace("-", ".").split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        if digits:
            parts.append(int(digits))
        elif parts:
            break
    return tuple(parts) if parts else (0,)


def is_newer_version(candidate: str, current: str = APP_VERSION) -> bool:
    """Return True when candidate semantic version is strictly greater than current."""
    return parse_version(candidate) > parse_version(current)


def compute_sha256(file_path: Path) -> str:
    """Compute hex SHA-256 checksum of a file."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relpath(raw_name: str) -> PurePosixPath | None:
    """Validate an archive member path against traversal and unsafe segments."""
    slash_norm = (raw_name or "").replace("\\", "/")
    if slash_norm.startswith("/"):
        return None
    norm = slash_norm.rstrip("/")
    if not norm:
        return None
    p = PurePosixPath(norm)
    if p.is_absolute() or any(part in ("..", "") or ":" in part for part in p.parts):
        return None
    return p


def _strip_single_root(paths: list[PurePosixPath]) -> str | None:
    """If all zip entries share one wrapper folder (not 'app'), return its name."""
    first_parts = {p.parts[0] for p in paths if len(p.parts) > 1}
    if len(first_parts) == 1:
        root_name = next(iter(first_parts))
        if root_name not in ("app", "tests", *PROTECTED_ROOT_NAMES) and all(
            p.parts[0] == root_name for p in paths
        ):
            return root_name
    return None


def _is_protected_path(rel_parts: tuple[str, ...]) -> bool:
    return any(part in PROTECTED_ROOT_NAMES or part.endswith(".db") for part in rel_parts)


def build_usb_update_package(
    output_zip: Path | str,
    version: str = APP_VERSION,
    release_notes: str = "",
    source_root: Path | None = None,
) -> Path:
    """Bundle current application files + update_manifest.json into a portable USB ZIP."""
    root = Path(source_root) if source_root else get_app_root()
    out_path = Path(output_zip)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    collected: list[tuple[Path, str]] = []
    for folder_name in ("app", "assets", "_internal"):
        sub_dir = root / folder_name
        if sub_dir.is_dir():
            for file_path in sorted(sub_dir.rglob("*")):
                if file_path.is_file():
                    rel = file_path.relative_to(root)
                    if not _is_protected_path(rel.parts):
                        collected.append((file_path, rel.as_posix()))

    for name in PACKAGE_TOP_FILES:
        candidate = root / name
        if candidate.is_file():
            collected.append((candidate, name))

    for exe_path in sorted(root.glob("*.exe")):
        if exe_path.is_file() and not _is_protected_path((exe_path.name,)):
            collected.append((exe_path, exe_path.name))

    if not collected:
        raise ValueError("No application files found to package into a USB update.")

    manifest_data = {
        "app_name": "SS AUTO SPARE PARTS",
        "version": version.strip() or APP_VERSION,
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "release_notes": release_notes.strip()
        or f"SS AUTO SPARE PARTS update package v{version}",
        "files": {
            rel_posix: compute_sha256(src_path) for src_path, rel_posix in collected
        },
    }

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("update_manifest.json", json.dumps(manifest_data, indent=2))
        for src_path, rel_posix in collected:
            zf.write(src_path, arcname=rel_posix)

    return out_path


def inspect_update_zip(zip_path: Path | str) -> UpdateManifest:
    """Validate an update .zip and extract its manifest metadata."""
    path = Path(zip_path)
    if not path.is_file():
        raise FileNotFoundError(f"Update package not found: {path}")

    with zipfile.ZipFile(path, "r") as zf:
        raw_members = [info for info in zf.infolist() if not info.is_dir()]
        valid_paths: list[PurePosixPath] = []
        for info in raw_members:
            rel = _safe_relpath(info.filename)
            if rel is None:
                raise ValueError(f"Unsafe path in update zip: {info.filename}")
            valid_paths.append(rel)

        wrapper = _strip_single_root(valid_paths)
        normalized_map: dict[str, zipfile.ZipInfo] = {}
        for info, rel in zip(raw_members, valid_paths):
            trimmed = PurePosixPath(*rel.parts[1:]) if wrapper else rel
            if trimmed.parts and not _is_protected_path(trimmed.parts):
                normalized_map[trimmed.as_posix()] = info

        if not normalized_map:
            raise ValueError("Update ZIP contains no application files.")

        has_app_payload = "main.py" in normalized_map or any(
            k.startswith("app/") or k.endswith(".exe") for k in normalized_map
        )
        if not has_app_payload:
            raise ValueError(
                "Invalid update package: expected 'main.py', 'app/', or executable files."
            )

        version = "Custom"
        release_notes = "Local / USB ZIP update package"
        if "update_manifest.json" in normalized_map:
            manifest_raw = zf.read(normalized_map["update_manifest.json"]).decode("utf-8")
            manifest_json = json.loads(manifest_raw)
            version = str(manifest_json.get("version", version))
            release_notes = str(manifest_json.get("release_notes", release_notes))

        payload_files = [k for k in normalized_map if k != "update_manifest.json"]
        return UpdateManifest(
            version=version,
            download_url=str(path),
            release_notes=release_notes,
            sha256=compute_sha256(path),
            source_kind="usb_zip",
            file_count=len(payload_files),
            files=sorted(payload_files),
        )


def inspect_update_folder(folder_path: Path | str) -> UpdateManifest:
    """Validate an unzipped update folder (e.g., copied directly onto a USB drive)."""
    folder = Path(folder_path)
    if not folder.is_dir():
        raise FileNotFoundError(f"Update folder not found: {folder}")

    files: list[str] = []
    for f in sorted(folder.rglob("*")):
        if f.is_file():
            rel = f.relative_to(folder)
            if not _is_protected_path(rel.parts):
                files.append(rel.as_posix())

    if "main.py" not in files and not any(k.startswith("app/") or k.endswith(".exe") for k in files):
        raise ValueError("Selected folder does not contain 'main.py', 'app/', or executable files.")

    version = "USB Folder"
    release_notes = "Local / USB folder update"
    manifest_file = folder / "update_manifest.json"
    if manifest_file.is_file():
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        version = str(data.get("version", version))
        release_notes = str(data.get("release_notes", release_notes))

    payload_files = [k for k in files if k != "update_manifest.json"]
    return UpdateManifest(
        version=version,
        download_url=str(folder),
        release_notes=release_notes,
        source_kind="usb_folder",
        file_count=len(payload_files),
        files=payload_files,
    )


def _get_ssl_context() -> ssl.SSLContext:
    """Use Windows system CA store augmented with certifi CA roots for maximum compatibility."""
    ctx = ssl.create_default_context()
    if certifi is not None:
        ctx.load_verify_locations(cafile=certifi.where())
    return ctx


def check_online_update(
    manifest_url: str,
    timeout: float = 25.0,
    token: str = "",
) -> UpdateManifest:
    """Fetch update metadata from a JSON manifest URL, GitHub Release API, or direct ZIP URL."""
    url = (manifest_url or "").strip()
    if not url:
        raise ValueError("Please enter an Update Manifest URL or GitHub Releases URL.")
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Update URL must start with http:// or https://")

    if url.lower().split("?")[0].endswith(".zip"):
        return UpdateManifest(
            version="Direct ZIP",
            download_url=url,
            release_notes="Direct ZIP update package URL.",
            source_kind="online",
        )

    headers = {
        "User-Agent": "SS-Auto-Spare-Parts-Updater/1.0",
        "Accept": "application/json",
    }
    if token.strip() and _is_trusted_github_host(url):
        headers["Authorization"] = f"Bearer {token.strip()}"

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    # GitHub Releases API format
    if "tag_name" in payload:
        version = str(payload.get("tag_name", "")).lstrip("vV") or "0.0.0"
        notes = str(payload.get("body") or "GitHub release update")
        zip_url = ""
        sha256_hex = ""
        for asset in (payload.get("assets") or []):
            name = str(asset.get("name", "")).lower()
            if name.endswith(".zip"):
                # Private repos require the API asset URL + Accept: application/octet-stream
                zip_url = (
                    str(asset.get("url") or asset.get("browser_download_url", ""))
                    if token.strip()
                    else str(asset.get("browser_download_url", ""))
                )
                digest = str(asset.get("digest") or "")
                if digest.lower().startswith("sha256:"):
                    sha256_hex = digest.split(":", 1)[1].strip().lower()
                break

        if not zip_url:
            if getattr(sys, "frozen", False):
                raise ValueError(
                    f"GitHub release v{version} does not have a compiled .zip update package attached yet."
                )
            zip_url = str(payload.get("zipball_url", ""))
        if not zip_url:
            raise ValueError("GitHub release does not provide a downloadable .zip asset.")
        return UpdateManifest(
            version=version,
            download_url=zip_url,
            release_notes=notes,
            sha256=sha256_hex,
            source_kind="online",
        )

    # Standard update_manifest.json format
    version = str(payload.get("version", "")).strip()
    download_url = str(payload.get("download_url", "")).strip()
    if not version or not download_url:
        raise ValueError("Manifest JSON must contain 'version' and 'download_url'.")
    if not download_url.lower().startswith(("http://", "https://")):
        raise ValueError("Manifest 'download_url' must start with http:// or https://")
    return UpdateManifest(
        version=version,
        download_url=download_url,
        release_notes=str(payload.get("release_notes", "")),
        sha256=str(payload.get("sha256", "")).strip().lower(),
        source_kind="online",
    )


def _is_trusted_github_host(url: str) -> bool:
    parsed = urllib.parse.urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return False
    return host in ("github.com", "api.github.com") or host.endswith(
        (".github.com", ".githubusercontent.com")
    )


def download_update_file(
    url: str,
    dest_path: Path | str,
    expected_sha256: str = "",
    progress_cb: Callable[[int, int], None] | None = None,
    timeout: float = 60.0,
    token: str = "",
) -> Path:
    """Download an update ZIP from the internet and verify optional SHA-256."""
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "SS-Auto-Spare-Parts-Updater/1.0"}
    if token.strip() and _is_trusted_github_host(url):
        headers["Authorization"] = f"Bearer {token.strip()}"
        headers["Accept"] = "application/octet-stream"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp, dest.open("wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            fh.write(chunk)
            downloaded += len(chunk)
            if progress_cb is not None:
                progress_cb(downloaded, total)

    if expected_sha256:
        actual = compute_sha256(dest).lower()
        if actual != expected_sha256.lower():
            dest.unlink(missing_ok=True)
            raise ValueError(
                f"SHA-256 verification failed! Expected {expected_sha256}, got {actual}."
            )
    return dest


def _backup_current_app_files(app_root: Path, backup_dir: Path) -> Path:
    """Create a rollback snapshot of current application code/files (source or frozen)."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    for folder_name in ("app", "assets", "_internal"):
        sub_dir = app_root / folder_name
        if sub_dir.is_dir():
            shutil.copytree(
                sub_dir,
                backup_dir / folder_name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                dirs_exist_ok=True,
            )
    for fname in PACKAGE_TOP_FILES:
        src = app_root / fname
        if src.is_file():
            shutil.copy2(src, backup_dir / fname)
    for exe_file in sorted(app_root.glob("*.exe")):
        if exe_file.is_file() and not _is_protected_path((exe_file.name,)):
            shutil.copy2(exe_file, backup_dir / exe_file.name)
    return backup_dir


def _stage_source_into_dir(source: Path, staging_dir: Path) -> tuple[UpdateManifest, int]:
    """Extract or copy validated update payload into a staging directory."""
    if source.is_file():
        manifest = inspect_update_zip(source)
        with zipfile.ZipFile(source, "r") as zf:
            raw_members = [info for info in zf.infolist() if not info.is_dir()]
            valid_paths = [_safe_relpath(i.filename) for i in raw_members]
            clean_paths = [p for p in valid_paths if p is not None]
            wrapper = _strip_single_root(clean_paths)
            count = 0
            for info, rel in zip(raw_members, clean_paths):
                trimmed = PurePosixPath(*rel.parts[1:]) if wrapper else rel
                if not trimmed.parts or _is_protected_path(trimmed.parts):
                    continue
                if trimmed.as_posix() == "update_manifest.json":
                    continue
                target = staging_dir.joinpath(*trimmed.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_f, target.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                count += 1
        return manifest, count

    if source.is_dir():
        manifest = inspect_update_folder(source)
        count = 0
        for rel_str in manifest.files:
            src_file = source / rel_str
            if not src_file.is_file():
                continue
            target = staging_dir / rel_str
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, target)
            count += 1
        return manifest, count

    raise FileNotFoundError(f"Update source not found: {source}")


def apply_update_from_source(
    source: Path | str,
    db: DatabaseManager,
    app_root: Path | None = None,
    source_type: str = "usb",
) -> UpdateResult:
    """
    Backup DB + app files and apply an update from a ZIP file or USB folder.

    Never overwrites store_data/, .venv/, or SQLite database files.
    """
    src_path = Path(source)
    target_root = Path(app_root) if app_root else get_app_root()
    work_data_dir = db.db_path.parent
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 1. Backup database & current app files before modifying anything
    db_backup = db.backup_database(work_data_dir / "backups")
    app_backup = _backup_current_app_files(
        target_root,
        work_data_dir / "update_backups" / f"app_backup_{stamp}",
    )

    staging_dir = work_data_dir / "update_staging" / f"stage_{stamp}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    manifest, file_count = _stage_source_into_dir(src_path, staging_dir)

    frozen = getattr(sys, "frozen", False)
    if frozen and any(staging_dir.rglob("*.exe")):
        # Running frozen EXE cannot overwrite itself in-place; prepare post-exit swap script
        swap_bat = work_data_dir / "update_staging" / f"apply_swap_{stamp}.bat"
        pending_json = work_data_dir / "update_staging" / "pending_update.json"
        applied_json = work_data_dir / "pending_update_applied.json"
        pending_json.write_text(
            json.dumps(
                {
                    "from_version": APP_VERSION,
                    "to_version": manifest.version,
                    "source_type": source_type,
                    "source_detail": str(src_path),
                    "backup_path": str(db_backup),
                }
            ),
            encoding="utf-8",
        )
        exe_path = Path(sys.executable).resolve()
        pid = os.getpid()
        swap_bat.write_text(
            f'@echo off\n'
            f':waitloop\n'
            f'tasklist /FI "PID eq {pid}" | find "{pid}" >nul\n'
            f'if not errorlevel 1 (\n'
            f'  ping -n 2 127.0.0.1 >nul\n'
            f'  goto waitloop\n'
            f')\n'
            f'xcopy "{staging_dir}\\*" "{target_root}\\" /E /Y /I >nul\n'
            f'if errorlevel 1 exit /b 1\n'
            f'copy /Y "{pending_json}" "{applied_json}" >nul 2>&1\n'
            f'del "{pending_json}" >nul 2>&1\n'
            f'rmdir /S /Q "{staging_dir}" >nul 2>&1\n'
            f'start "" "{exe_path}"\n'
            f'del "%~f0"\n',
            encoding="utf-8",
        )
        return UpdateResult(
            from_version=APP_VERSION,
            to_version=manifest.version,
            backup_db_path=str(db_backup),
            backup_app_path=str(app_backup),
            files_updated=file_count,
            restart_required=True,
            pending_frozen_swap=True,
            swap_script_path=str(swap_bat),
        )

    # Apply staged files directly to target_root
    copied = 0
    for staged_file in staging_dir.rglob("*"):
        if staged_file.is_file():
            rel = staged_file.relative_to(staging_dir)
            if _is_protected_path(rel.parts):
                continue
            dest = target_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staged_file, dest)
            copied += 1

    shutil.rmtree(staging_dir, ignore_errors=True)
    db.record_update_history(
        from_version=APP_VERSION,
        to_version=manifest.version,
        source_type=source_type,
        source_detail=str(src_path),
        backup_path=str(db_backup),
    )

    return UpdateResult(
        from_version=APP_VERSION,
        to_version=manifest.version,
        backup_db_path=str(db_backup),
        backup_app_path=str(app_backup),
        files_updated=copied,
        restart_required=True,
    )


def finalize_pending_update_history(db: DatabaseManager) -> bool:
    """Record pending update history written by a frozen swap batch script on restart."""
    marker = db.db_path.parent / "pending_update_applied.json"
    if not marker.is_file():
        return False
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        db.record_update_history(
            from_version=str(data.get("from_version", APP_VERSION)),
            to_version=str(data.get("to_version", APP_VERSION)),
            source_type=str(data.get("source_type", "online")),
            source_detail=str(data.get("source_detail", "")),
            backup_path=str(data.get("backup_path", "")),
        )
        marker.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def launch_restart(swap_script_path: str = "") -> None:
    """Spawn a fresh instance of the app (or run frozen swap script on Windows)."""
    if swap_script_path and Path(swap_script_path).is_file():
        subprocess.Popen(["cmd", "/c", swap_script_path], close_fds=True)
        return
    if getattr(sys, "frozen", False):
        subprocess.Popen([sys.executable], close_fds=True)
    else:
        app_root = get_app_root()
        subprocess.Popen([sys.executable, str(app_root / "main.py")], cwd=str(app_root), close_fds=True)
