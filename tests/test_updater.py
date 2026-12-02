"""Tests for USB and online update packaging, validation, and safe application."""

import io
import json
from pathlib import Path
import zipfile

import pytest

from app.database import DatabaseManager
from app.models import Part
from app.updater import (
    apply_update_from_source,
    build_usb_update_package,
    check_online_update,
    inspect_update_folder,
    inspect_update_zip,
    is_newer_version,
    parse_version,
)


def test_version_comparison() -> None:
    assert parse_version("v1.2.10") == (1, 2, 10)
    assert is_newer_version("1.1.0", "1.0.0")
    assert is_newer_version("v1.0.10", "1.0.2")
    assert not is_newer_version("1.0.0", "1.0.0")


def test_usb_package_build_and_apply_preserves_store_data(tmp_path: Path) -> None:
    # Build simulated source tree
    src_root = tmp_path / "source_app"
    (src_root / "app").mkdir(parents=True)
    (src_root / "main.py").write_text("print('v2')\n", encoding="utf-8")
    (src_root / "app" / "config.py").write_text("APP_VERSION = '2.0.0'\n", encoding="utf-8")

    pkg_zip = tmp_path / "usb" / "update_v2.zip"
    build_usb_update_package(
        pkg_zip,
        version="2.0.0",
        release_notes="USB test release",
        source_root=src_root,
    )
    manifest = inspect_update_zip(pkg_zip)
    assert manifest.version == "2.0.0"
    assert "main.py" in manifest.files
    assert "app/config.py" in manifest.files

    # Simulate target PC installation with existing DB in store_data/
    target_root = tmp_path / "target_pc"
    (target_root / "app").mkdir(parents=True)
    (target_root / "main.py").write_text("print('v1')\n", encoding="utf-8")
    (target_root / "app" / "config.py").write_text("APP_VERSION = '1.0.0'\n", encoding="utf-8")

    db = DatabaseManager(target_root / "store_data" / "ss_auto_parts.db")
    db.add_part(Part(barcode="KEEP-ME", name="Original Part", quantity=5))

    result = apply_update_from_source(pkg_zip, db, app_root=target_root, source_type="usb_zip")
    assert result.to_version == "2.0.0"
    assert result.files_updated == 2
    assert Path(result.backup_db_path).exists()
    assert Path(result.backup_app_path).exists()

    # Code updated & DB preserved intact
    assert (target_root / "main.py").read_text(encoding="utf-8").strip() == "print('v2')"
    assert db.get_part_by_barcode("KEEP-ME") is not None
    assert len(db.get_update_history()) == 1


def test_usb_folder_inspect_and_zip_slip_rejected(tmp_path: Path) -> None:
    usb_dir = tmp_path / "usb_folder"
    (usb_dir / "app").mkdir(parents=True)
    (usb_dir / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (usb_dir / "update_manifest.json").write_text(
        json.dumps({"version": "1.2.0", "release_notes": "Folder release"}),
        encoding="utf-8",
    )
    folder_manifest = inspect_update_folder(usb_dir)
    assert folder_manifest.version == "1.2.0"
    assert folder_manifest.file_count == 1

    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../evil.txt", "nope")
    with pytest.raises(ValueError, match="Unsafe path"):
        inspect_update_zip(bad_zip)


def test_check_online_update_json_and_github_formats(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    # Custom manifest format
    custom_payload = json.dumps(
        {
            "version": "1.5.0",
            "download_url": "https://example.com/update.zip",
            "release_notes": "Added profit reset",
            "sha256": "abc123",
        }
    ).encode("utf-8")
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=15.0, **kwargs: FakeResp(custom_payload),
    )
    m1 = check_online_update("https://example.com/update_manifest.json")
    assert m1.version == "1.5.0"
    assert m1.download_url == "https://example.com/update.zip"

    # GitHub release API format with SHA-256 digest & optional private token
    gh_payload = json.dumps(
        {
            "tag_name": "v2.1.0",
            "body": "GitHub release",
            "assets": [
                {
                    "name": "SS_Auto_Update.zip",
                    "browser_download_url": "https://gh.test/app.zip",
                    "url": "https://api.github.com/repos/test/repo/releases/assets/99",
                    "digest": "sha256:deadbeef1234",
                }
            ],
        }
    ).encode("utf-8")

    captured_headers: dict[str, str] = {}

    def fake_open(req, timeout=15.0, **kwargs):
        captured_headers.clear()
        captured_headers.update(dict(req.header_items()))
        return FakeResp(gh_payload)

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    m2 = check_online_update("https://api.github.com/repos/test/repo/releases/latest")
    assert m2.version == "2.1.0"
    assert m2.download_url == "https://gh.test/app.zip"
    assert m2.sha256 == "deadbeef1234"
    assert "Authorization" not in captured_headers

    m3 = check_online_update(
        "https://api.github.com/repos/test/repo/releases/latest",
        token="ghp_secret123",
    )
    assert m3.download_url == "https://api.github.com/repos/test/repo/releases/assets/99"
    assert captured_headers.get("Authorization") == "Bearer ghp_secret123"
