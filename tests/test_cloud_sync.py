"""Tests for multi-PC database smart merge and Private GitHub Gist Cloud Sync."""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any
import urllib.error

from PySide6.QtWidgets import QApplication
import pytest

from app.cloud_sync import (
    SYNC_GIST_FILENAME,
    fetch_gist_snapshot,
    snapshot_digest,
    sync_database_with_gist,
)
from app.database import DatabaseManager
from app.models import CartItem, Part
from app.ui.main_window import MainWindow


class _FakeGistBackend:
    """In-memory mock of GitHub Secret Gist REST endpoints."""

    def __init__(self) -> None:
        self.gists: dict[str, dict[str, Any]] = {}
        self.seq = 0
        self.raw_blobs: dict[str, str] = {}

    def handle_request(self, req) -> dict[str, Any]:
        url = req.full_url
        method = req.get_method()
        headers = {k.lower(): v for k, v in req.header_items()}
        assert headers.get("authorization", "").startswith("Bearer ")

        if url in self.raw_blobs:
            return {"_raw": self.raw_blobs[url]}

        if method == "GET" and url.startswith("https://api.github.com/gists?"):
            return list(self.gists.values())

        if method == "POST" and url == "https://api.github.com/gists":
            body = json.loads(req.data.decode("utf-8"))
            self.seq += 1
            gid = f"gist_priv_{self.seq}"
            gist = {
                "id": gid,
                "description": body.get("description", ""),
                "public": bool(body.get("public", False)),
                "updated_at": f"2026-12-02T10:00:0{self.seq}Z",
                "html_url": f"https://gist.github.com/user/{gid}",
                "files": body.get("files", {}),
            }
            self.gists[gid] = gist
            return gist

        if url.startswith("https://api.github.com/gists/"):
            gid = url.rsplit("/", 1)[-1]
            gist = self.gists.get(gid)
            if gist is None:
                raise RuntimeError("Unexpected 404 in fake backend")
            if method == "GET":
                etag = f'"etag-{gist["updated_at"]}"'
                if headers.get("if-none-match") == etag:
                    raise urllib.error.HTTPError(url, 304, "Not Modified", {}, None)
                return {"_body": gist, "_headers": {"ETag": etag}}
            if method == "PATCH":
                body = json.loads(req.data.decode("utf-8"))
                self.seq += 1
                for fname, fdata in body.get("files", {}).items():
                    gist["files"][fname] = fdata
                gist["updated_at"] = f"2026-12-02T10:00:{self.seq:02d}Z"
                etag = f'"etag-{gist["updated_at"]}"'
                return {"_body": gist, "_headers": {"ETag": etag}}

        raise AssertionError(f"Unhandled fake request: {method} {url}")


class _FakeUrlopenResp:
    def __init__(self, payload: Any) -> None:
        self.headers: dict[str, str] = {}
        if isinstance(payload, dict) and "_raw" in payload:
            self._bytes = payload["_raw"].encode("utf-8")
        elif isinstance(payload, dict) and "_body" in payload:
            self.headers = payload.get("_headers") or {}
            self._bytes = json.dumps(payload["_body"]).encode("utf-8")
        else:
            self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _install_fake_github(monkeypatch: pytest.MonkeyPatch, backend: _FakeGistBackend) -> None:
    def fake_urlopen(req, timeout=25.0, context=None):
        return _FakeUrlopenResp(backend.handle_request(req))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)


def test_two_pc_smart_merge_parts_invoices_stock_and_profit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    store_db = DatabaseManager(tmp_path / "store_pc.db")
    home_db = DatabaseManager(tmp_path / "home_pc.db")

    # Store PC adds parts & sells 2 units
    p1_id = store_db.add_part(
        Part(
            barcode="SS000101",
            part_number="BP-101",
            name="Front Brake Pad Set",
            category="Brakes",
            brand="Bosch",
            cost_price=400.0,
            selling_price=650.0,
            quantity=10,
        )
    )
    store_db.add_part(
        Part(
            barcode="SS000102",
            part_number="OF-202",
            name="Engine Oil Filter",
            category="Filters",
            cost_price=120.0,
            selling_price=210.0,
            quantity=6,
        )
    )
    store_db.create_invoice(
        [CartItem(p1_id, "SS000101", "BP-101", "Front Brake Pad Set", 650.0, quantity=2)],
        customer_name="Ramesh Auto Garage",
    )

    # First-time setup from Store PC creates a Private Gist
    res_store = sync_database_with_gist(
        store_db, token="ghp_testtoken123", create_if_missing=True
    )
    assert res_store.pushed is True
    assert backend.gists[res_store.gist_id]["public"] is False

    # Home PC auto-finds & syncs without knowing gist_id in advance
    res_home = sync_database_with_gist(home_db, token="ghp_testtoken123", create_if_missing=False)
    assert res_home.gist_id == res_store.gist_id
    assert res_home.pulled_changes is True
    assert res_home.pushed is False  # Already matches Store PC cleanly
    assert res_home.stats["parts_added"] == 2
    assert res_home.stats["invoices_added"] == 1

    home_parts = {p.barcode: p for p in home_db.list_parts()}
    assert home_parts["SS000101"].quantity == 8
    assert home_parts["SS000102"].name == "Engine Oil Filter"
    home_summary = home_db.get_dashboard_summary()
    store_summary = store_db.get_dashboard_summary()
    assert home_summary["today_sales"] == store_summary["today_sales"]
    assert home_summary["today_profit"] == store_summary["today_profit"]

    # Wait briefly so Home PC addition gets newer/distinct timestamp & both PCs converge
    time.sleep(1.05)
    home_db.add_part(
        Part(
            barcode="SS000103",
            part_number="SP-303",
            name="Iridium Spark Plug",
            category="Engine",
            cost_price=150.0,
            selling_price=240.0,
            quantity=12,
        )
    )
    res_home_push = sync_database_with_gist(home_db, token="ghp_testtoken123", gist_id=res_home.gist_id)
    assert res_home_push.pushed is True

    res_store_pull = sync_database_with_gist(store_db, token="ghp_testtoken123", gist_id=res_store.gist_id)
    assert res_store_pull.pulled_changes is True
    store_barcodes = {p.barcode for p in store_db.list_parts()}
    assert "SS000103" in store_barcodes


def test_sync_tombstone_deletes_part_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    pc1 = DatabaseManager(tmp_path / "pc1.db")
    pc2 = DatabaseManager(tmp_path / "pc2.db")

    pid = pc1.add_part(Part(barcode="DEL-1", name="Temp Gasket", quantity=3))
    out1 = sync_database_with_gist(pc1, token="ghp_abc", create_if_missing=True)
    out2 = sync_database_with_gist(pc2, token="ghp_abc", gist_id=out1.gist_id)
    assert out2.stats["parts_added"] == 1

    # Idempotent repeat check produces zero push/pull
    idle_check = sync_database_with_gist(pc2, token="ghp_abc", gist_id=out1.gist_id)
    assert idle_check.pushed is False
    assert idle_check.pulled_changes is False
    assert idle_check.summary_line == "Up to date"

    # Delete on PC1 after timestamp advances cleanly -> tombstone deletes from PC2
    time.sleep(1.05)
    pc1.delete_part(pid)
    push_del = sync_database_with_gist(pc1, token="ghp_abc", gist_id=out1.gist_id)
    assert push_del.pushed is True

    pull_del = sync_database_with_gist(pc2, token="ghp_abc", gist_id=out1.gist_id)
    assert pull_del.stats["parts_deleted"] == 1
    assert pc2.list_parts() == []


def test_barcode_collision_and_invoice_number_disambiguation(tmp_path: Path) -> None:
    pc1 = DatabaseManager(tmp_path / "c1.db")
    pc2 = DatabaseManager(tmp_path / "c2.db")

    p1_id = pc1.add_part(Part(barcode="SAME-99", name="Old Rotor", selling_price=500.0, quantity=4))
    pc1.create_invoice([CartItem(p1_id, "SAME-99", "", "Old Rotor", 500.0, quantity=1)])

    time.sleep(1.05)
    p2_id = pc2.add_part(Part(barcode="SAME-99", name="Updated Ceramic Rotor", selling_price=750.0, quantity=9))
    pc2.create_invoice([CartItem(p2_id, "SAME-99", "", "Updated Ceramic Rotor", 750.0, quantity=1)])

    snap_pc2 = pc2.export_sync_snapshot()
    stats = pc1.merge_sync_snapshot(snap_pc2, create_backup=True)

    assert stats["parts_updated"] == 1
    assert stats["invoices_added"] == 1
    merged_part = pc1.get_part_by_barcode("SAME-99")
    assert merged_part is not None
    assert merged_part.name == "Updated Ceramic Rotor"
    assert len(pc1.list_invoices()) == 2


def test_public_gist_rejected_and_truncated_raw_url_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    db = DatabaseManager(tmp_path / "sec.db")
    db.add_part(Part(barcode="SEC-1", name="Clutch Plate", cost_price=900.0, selling_price=1250.0, quantity=5))
    snap = db.export_sync_snapshot()

    # Simulate an unsafe public gist and verify sync refuses it
    backend.gists["public_gist"] = {
        "id": "public_gist",
        "description": "Unsafe public gist",
        "public": True,
        "updated_at": "2026-12-02T12:00:00Z",
        "files": {SYNC_GIST_FILENAME: {"content": json.dumps(snap)}},
    }
    with pytest.raises(ValueError, match="Public"):
        sync_database_with_gist(db, token="ghp_test", gist_id="public_gist")

    # Simulate a large truncated private gist fetched via raw_url
    raw_url = "https://gist.githubusercontent.com/user/big_priv/raw/ss_auto_parts_sync.json"
    backend.raw_blobs[raw_url] = json.dumps(snap)
    backend.gists["big_priv"] = {
        "id": "big_priv",
        "description": "Large Private Sync",
        "public": False,
        "updated_at": "2026-12-02T12:05:00Z",
        "files": {
            SYNC_GIST_FILENAME: {
                "truncated": True,
                "raw_url": raw_url,
                "content": "{truncated...",
            }
        },
    }
    fetched, _, is_public = fetch_gist_snapshot("ghp_test", "https://gist.github.com/user/big_priv")
    assert is_public is False
    assert snapshot_digest(fetched) == snapshot_digest(snap)


def test_main_window_includes_cloud_sync_tab_offscreen(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    db = DatabaseManager(tmp_path / "ui_sync.db")
    win = MainWindow(db)
    try:
        assert win.page_count == 8
        assert win.print_tab is not None
        assert win.sync_tab is not None
        assert win.top_sync_btn.text() == "Sync"
        assert win.sync_tab.auto_sync_cb.isChecked() is True
        assert win.sync_tab.interval_combo.currentData() == 3

        pid = db.add_part(
            Part(barcode="UI-NEW-1", name="Brake Lever Kit", quantity=4, min_stock=7)
        )
        win._on_inventory_changed()
        assert win.inventory_tab.table.columnCount() == 13
        assert win.inventory_tab.table.horizontalHeaderItem(8).text() == "Buy Cost"
        assert win.inventory_tab.table.horizontalHeaderItem(9).text() == "MRP"
        assert win.inventory_tab.table.horizontalHeaderItem(10).text() == "Sell Price"
        assert win.inventory_tab.table.horizontalHeaderItem(11).text() == "Avail Qty"
        assert win.inventory_tab.table.horizontalHeaderItem(12).text() == "Min Qty"
        assert win.inventory_tab.table.item(0, 11).text() == "4"
        assert win.inventory_tab.table.item(0, 12).text() == "7"
        assert db.count_new_parts() == 1
        assert "(1)" in win._nav_buttons[1][0].text()
        assert win.inventory_tab.new_badge_btn.isHidden() is False

        win.inventory_tab.new_badge_btn.click()
        assert db.count_new_parts() == 0
        assert win._nav_buttons[1][0].text() == "Parts Catalog"
        assert win.inventory_tab.new_badge_btn.isHidden() is True
        assert db.get_part_by_id(pid).is_new is False

        win.sync_tab.device_name_edit.setText("Owner Laptop")
        win.sync_tab._save_form_settings()
        assert db.get_setting("sync_device_name") == "Owner Laptop"
    finally:
        win.close()
        app.processEvents()


def test_new_item_badge_syncs_and_etag_304_short_circuits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    pc1 = DatabaseManager(tmp_path / "pc1_new.db")
    pc2 = DatabaseManager(tmp_path / "pc2_new.db")

    pid = pc1.add_part(Part(barcode="NEW-1", part_number="PN-1", name="Clutch Lever", quantity=5))
    assert pc1.count_new_parts() == 1
    assert [p.id for p in pc1.list_parts(new_only=True)] == [pid]

    pc1.mark_parts_seen([pid])
    assert pc1.count_new_parts() == 0

    out1 = sync_database_with_gist(pc1, token="ghp_test", create_if_missing=True)
    assert out1.pushed is True

    # Remote new part appears on PC2 with is_new=True even though PC1 cleared its badge
    out2 = sync_database_with_gist(pc2, token="ghp_test", gist_id=out1.gist_id)
    assert out2.stats["parts_added"] == 1
    assert pc2.count_new_parts() == 1
    pc2_part = pc2.get_part_by_barcode("NEW-1")
    assert pc2_part is not None and pc2_part.is_new is True

    # Subsequent poll uses ETag conditional GET -> 304 Not Modified without push/pull
    not_mod = sync_database_with_gist(pc2, token="ghp_test", gist_id=out1.gist_id)
    assert not_mod.pushed is False
    assert not_mod.pulled_changes is False
    assert not_mod.summary_line == "Up to date"

    # When PC1 adds another part after timestamp advances, PC2 sees new ETag and marks only that part new
    pc2.mark_parts_seen()
    assert pc2.count_new_parts() == 0
    time.sleep(1.05)
    pc1.add_part(Part(barcode="NEW-2", part_number="PN-2", name="Brake Cable", quantity=3))
    sync_database_with_gist(pc1, token="ghp_test", gist_id=out1.gist_id)
    out2_pull = sync_database_with_gist(pc2, token="ghp_test", gist_id=out1.gist_id)
    assert out2_pull.stats["parts_added"] == 1
    assert pc2.count_new_parts() == 1
    assert [p.barcode for p in pc2.list_parts(new_only=True)] == ["NEW-2"]


def test_all_settings_and_profit_password_sync_on_single_gist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    pc1 = DatabaseManager(tmp_path / "pc1_full.db")
    pc2 = DatabaseManager(tmp_path / "pc2_full.db")

    pc1.update_settings(
        {
            "store_name": "SS MOTORS & SPARES",
            "store_address": "42 Ring Road",
            "store_phone": "9876500000",
            "store_gstin": "29ABCDE1234F1Z5",
            "currency_symbol": "Rs.",
            "tax_percent": "12.00",
            "receipt_footer": "Visit Again!",
            "wedge_global_capture": "0",
            "beep_on_scan": "0",
            "serial_baudrate": "115200",
            "auto_check_updates": "0",
            "skipped_update_version": "1.2.1",
            "sync_interval_seconds": "10",
            "sync_device_name": "Store Counter PC",
            "serial_port": "COM4",
            "serial_autoconnect": "1",
            "camera_index": "2",
            "github_token": "ghp_private_repo_secret",
        }
    )
    pc1.set_profit_reset_password("shopkey99")

    # Local tokens/secrets and per-PC hardware bindings must never be uploaded to the Gist
    snap1 = pc1.export_sync_snapshot()
    raw_json = json.dumps(snap1)
    assert "ghp_private_repo_secret" not in raw_json
    assert "COM4" not in raw_json
    assert "Store Counter PC" in raw_json  # only as source_device_name metadata

    out1 = sync_database_with_gist(pc1, token="ghp_sync_tok", create_if_missing=True)
    assert out1.pushed is True
    assert len(backend.gists) == 1

    pc2.update_settings({"sync_device_name": "Owner Laptop", "serial_port": "COM1"})
    out2 = sync_database_with_gist(pc2, token="ghp_sync_tok", gist_id=out1.gist_id)
    assert out2.pulled_changes is True
    assert out2.stats["settings_updated"] >= 10
    assert "setting(s)" in out2.summary_line

    s2 = pc2.get_settings()
    assert s2["store_name"] == "SS MOTORS & SPARES"
    assert s2["store_address"] == "42 Ring Road"
    assert s2["tax_percent"] == "12.00"
    assert s2["wedge_global_capture"] == "0"
    assert s2["beep_on_scan"] == "0"
    assert s2["serial_baudrate"] == "115200"
    assert s2["auto_check_updates"] == "0"
    assert s2["skipped_update_version"] == "1.2.1"
    assert s2["sync_interval_seconds"] == "10"
    # Per-PC values stay isolated
    assert s2["sync_device_name"] == "Owner Laptop"
    assert s2["serial_port"] == "COM1"
    assert s2["serial_autoconnect"] == "0"
    assert s2["camera_index"] == "0"
    assert s2["github_token"] == ""
    # Profit reset password works on PC2 immediately
    assert pc2.has_profit_reset_password() is True
    assert pc2.verify_profit_reset_password("shopkey99") is True

    # Independent per-key edits on both PCs merge without clobbering each other
    time.sleep(1.05)
    pc1.update_settings({"store_name": "SS MOTORS PRO", "tax_percent": "12.00"})
    pc2.update_settings({"beep_on_scan": "1"})

    sync_database_with_gist(pc1, token="ghp_sync_tok", gist_id=out1.gist_id)
    sync_database_with_gist(pc2, token="ghp_sync_tok", gist_id=out1.gist_id)
    sync_database_with_gist(pc1, token="ghp_sync_tok", gist_id=out1.gist_id)

    assert pc1.get_setting("store_name") == "SS MOTORS PRO"
    assert pc2.get_setting("store_name") == "SS MOTORS PRO"
    assert pc1.get_setting("beep_on_scan") == "1"
    assert pc2.get_setting("beep_on_scan") == "1"
    assert len(backend.gists) == 1

    # MainWindow refreshes all UI tabs when sync_data_changed fires
    app = QApplication.instance() or QApplication([])
    win = MainWindow(pc2)
    try:
        assert win.store_title_lbl.text() == "SS MOTORS PRO"
        assert win.billing_tab.tax_spin.value() == pytest.approx(12.0)
        assert win.settings_tab.beep_cb.isChecked() is True
        assert win.updates_tab.auto_check_cb.isChecked() is False

        time.sleep(1.05)
        pc1.update_settings({"store_name": "SS AUTO HUB", "tax_percent": "18.00"})
        sync_database_with_gist(pc1, token="ghp_sync_tok", gist_id=out1.gist_id)
        out_pull = sync_database_with_gist(pc2, token="ghp_sync_tok", gist_id=out1.gist_id)
        assert out_pull.pulled_changes is True
        win._on_cloud_sync_data_changed()
        assert win.store_title_lbl.text() == "SS AUTO HUB"
        assert win.billing_tab.tax_spin.value() == pytest.approx(18.0)
    finally:
        win.close()
        app.processEvents()


def test_checkbox_and_radio_indicators_have_visible_borders_and_assets() -> None:
    from PySide6.QtCore import QDir
    from app.ui.theme import APP_STYLESHEET, ensure_ui_assets

    asset_root = ensure_ui_assets()
    assert (asset_root / "checkbox_check.png").is_file()
    assert (asset_root / "radio_dot.png").is_file()
    assert str(asset_root) in QDir.searchPaths("ui")

    assert "QCheckBox::indicator" in APP_STYLESHEET
    assert "QTableWidget::indicator" in APP_STYLESHEET
    assert "QRadioButton::indicator" in APP_STYLESHEET
    assert "border: 2px solid" in APP_STYLESHEET
    assert "url(ui:checkbox_check.png)" in APP_STYLESHEET
    assert "url(ui:radio_dot.png)" in APP_STYLESHEET


def test_cloud_sync_preserves_mrp_and_migrates_legacy_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    pc1 = DatabaseManager(tmp_path / "sync_mrp_1.db")
    pc2 = DatabaseManager(tmp_path / "sync_mrp_2.db")
    pc1.add_part(
        Part(
            barcode="SM-1",
            name="Spark Plug",
            cost_price=180.0,
            mrp=350.0,
            selling_price=290.0,
            quantity=12,
        )
    )
    out = sync_database_with_gist(pc1, token="ghp_sync_tok", create_if_missing=True)
    sync_database_with_gist(pc2, token="ghp_sync_tok", gist_id=out.gist_id)
    synced = pc2.get_part_by_barcode("SM-1")
    assert synced is not None
    assert synced.cost_price == pytest.approx(180.0)
    assert synced.mrp == pytest.approx(350.0)
    assert synced.selling_price == pytest.approx(290.0)

    # Merging a legacy snapshot without "mrp" where cost_price held MRP must not create negative profit
    pc3 = DatabaseManager(tmp_path / "sync_mrp_legacy.db")
    pc3.merge_sync_snapshot(
        {
            "schema_version": 1,
            "parts": [
                {
                    "sync_uuid": "legacy-part-1",
                    "barcode": "LMRP-1",
                    "name": "Wiper Blade",
                    "cost_price": 600.0,
                    "selling_price": 450.0,
                    "quantity": 4,
                    "created_at": "2026-12-16 09:00:00",
                    "updated_at": "2026-12-16 09:00:00",
                }
            ],
            "invoices": [],
            "stock_movements": [],
            "profit_resets": [],
            "tombstones": [],
        },
        create_backup=False,
    )
    migrated = pc3.get_part_by_barcode("LMRP-1")
    assert migrated is not None
    assert migrated.mrp == pytest.approx(600.0)
    assert migrated.cost_price == pytest.approx(0.0)


def test_sync_tombstone_equal_timestamp_uuid_merge_and_convergence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.cloud_sync import _convergence_digest, fetch_gist_snapshot_conditional

    backend = _FakeGistBackend()
    _install_fake_github(monkeypatch, backend)

    pc1 = DatabaseManager(tmp_path / "tomb_eq_1.db")
    pid = pc1.add_part(Part(barcode="UUID-1", name="Clutch Plate", quantity=5))
    part = pc1.get_part_by_id(pid)
    assert part is not None
    sync_uuid = pc1.export_sync_snapshot()["parts"][0]["sync_uuid"]

    # Equal-timestamp tombstone (>=) must win over live row and prevent resurrection
    ts = part.updated_at
    res = pc1.merge_sync_snapshot(
        {
            "schema_version": 2,
            "parts": [
                {
                    "sync_uuid": sync_uuid,
                    "barcode": "UUID-1",
                    "name": "Clutch Plate",
                    "quantity": 5,
                    "created_at": ts,
                    "updated_at": ts,
                }
            ],
            "invoices": [],
            "stock_movements": [],
            "profit_resets": [],
            "tombstones": [{"entity_type": "part", "sync_uuid": sync_uuid, "deleted_at": ts}],
        },
        create_backup=False,
    )
    assert res["parts_deleted"] == 1
    assert pc1.get_part_by_barcode("UUID-1") is None

    # Reassigning a barcode via UUID update from another PC handles collision without UNIQUE constraint error
    pc_a = DatabaseManager(tmp_path / "col_a.db")
    pc_a.add_part(Part(barcode="BC-X", name="Part X", selling_price=100.0, quantity=3))
    pc_a.add_part(Part(barcode="SHARED-BC", name="Part Y", selling_price=200.0, quantity=4))
    snap_a = pc_a.export_sync_snapshot()
    part_x = next(p for p in snap_a["parts"] if p["name"] == "Part X")
    part_x_modified = dict(part_x)
    part_x_modified["barcode"] = "SHARED-BC"
    part_x_modified["updated_at"] = "2099-01-01 00:00:00"
    pc_a.merge_sync_snapshot(
        {
            "schema_version": 2,
            "parts": [part_x_modified],
            "invoices": [],
            "stock_movements": [],
            "profit_resets": [],
            "tombstones": [],
        },
        create_backup=False,
    )
    all_parts = pc_a.list_parts()
    assert len(all_parts) == 2
    winner = pc_a.get_part_by_barcode("SHARED-BC")
    assert winner is not None
    assert winner.name == "Part X"

    # Legacy profit_reset missing after_invoice_id resolves without crashing & convergence ignores -Rxxxx
    pc_a.merge_sync_snapshot(
        {
            "schema_version": 2,
            "parts": [],
            "invoices": [],
            "stock_movements": [],
            "profit_resets": [{"sync_uuid": "legacy-pr-1", "reset_at": "2026-12-16 10:00:00"}],
            "tombstones": [],
        },
        create_backup=False,
    )
    assert _convergence_digest(
        {"invoices": [{"sync_uuid": "i1", "invoice_number": "SS-20261216-0001"}]}
    ) == _convergence_digest(
        {"invoices": [{"sync_uuid": "i1", "invoice_number": "SS-20261216-0001-R9999"}]}
    )

    # Public Gist must be rejected when allow_public=False before raw_url fetch
    backend.gists["pub1"] = {
        "id": "pub1",
        "description": "Public Leak Test",
        "public": True,
        "updated_at": "2026-12-16T00:00:00Z",
        "files": {
            "ss_auto_parts_sync.json": {
                "filename": "ss_auto_parts_sync.json",
                "content": '{"parts":[]}',
                "truncated": False,
            }
        },
    }
    with pytest.raises(ValueError, match="Public"):
        fetch_gist_snapshot_conditional("ghp_sync_tok", "pub1", allow_public=False)

    # force_new with create_if_missing=True clears sync_last_etag and creates a fresh gist even if gists exist
    pc_fn = DatabaseManager(tmp_path / "force_new.db")
    pc_fn.update_settings({"sync_last_etag": '"old-etag"'})
    out_new = sync_database_with_gist(
        pc_fn, token="ghp_sync_tok", gist_id="", create_if_missing=True, force_new=True
    )
    assert out_new.gist_id.startswith("gist_priv_")
    assert pc_fn.get_setting("sync_last_etag", "") == ""
