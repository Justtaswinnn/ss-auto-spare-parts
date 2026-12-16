"""Security regression tests for billing validation, XSS escaping, path traversal, and token protection."""

from __future__ import annotations

import io
import json
from pathlib import Path
import urllib.request

import pytest

from app.cloud_sync import SYNC_GIST_FILENAME, fetch_gist_snapshot_conditional
from app.database import DatabaseManager
from app.models import CartItem, Invoice, InvoiceItem, Part
from app.receipt_printer import build_receipt_html, safe_filename_part
from app.updater import download_update_file


def test_invoice_validation_blocks_price_discount_and_duplicate_stock_abuse(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "sec_billing.db")
    pid = db.add_part(
        Part(
            barcode="SEC-10",
            name="Timing Belt",
            cost_price=300.0,
            mrp=600.0,
            selling_price=500.0,
            quantity=3,
        )
    )

    with pytest.raises(ValueError, match="negative"):
        db.create_invoice(
            [CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=-100.0, quantity=1)]
        )

    with pytest.raises(ValueError, match="Item discount"):
        db.create_invoice(
            [CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=500.0, quantity=1, discount_percent=150.0)]
        )

    with pytest.raises(ValueError, match="Item discount"):
        db.create_invoice(
            [CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=500.0, quantity=1, discount_percent=-10.0)]
        )

    with pytest.raises(ValueError, match="Tax percentage"):
        db.create_invoice(
            [CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=500.0, quantity=1)],
            tax_percent=-5.0,
        )

    with pytest.raises(ValueError, match="Overall discount"):
        db.create_invoice(
            [CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=500.0, quantity=1)],
            overall_discount_amount=-50.0,
        )

    with pytest.raises(ValueError, match="cannot exceed MRP"):
        db.create_invoice(
            [CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=750.0, quantity=1)]
        )

    # Duplicate lines referencing the same part must aggregate requested stock
    with pytest.raises(ValueError, match="Insufficient stock"):
        db.create_invoice(
            [
                CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=500.0, quantity=2),
                CartItem(pid, "SEC-10", "", "Timing Belt", unit_price=500.0, quantity=2),
            ]
        )
    assert db.get_part_by_id(pid).quantity == 3


def test_part_validation_rejects_negative_and_above_mrp_values(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "sec_parts.db")
    with pytest.raises(ValueError, match="Cost price"):
        db.add_part(Part(name="Bad Cost", cost_price=-1.0, selling_price=10.0, quantity=1))
    with pytest.raises(ValueError, match="MRP cannot be negative"):
        db.add_part(Part(name="Bad MRP", cost_price=5.0, mrp=-10.0, selling_price=10.0, quantity=1))
    with pytest.raises(ValueError, match="Selling price"):
        db.add_part(Part(name="Bad Sell", cost_price=10.0, selling_price=-5.0, quantity=1))
    with pytest.raises(ValueError, match="cannot exceed MRP"):
        db.add_part(Part(name="Above MRP", cost_price=10.0, mrp=50.0, selling_price=60.0, quantity=1))
    with pytest.raises(ValueError, match="Stock quantity"):
        db.add_part(Part(name="Bad Qty", cost_price=10.0, selling_price=20.0, quantity=-2))


def test_receipt_html_escapes_xss_and_filename_sanitizes_traversal() -> None:
    xss = "<script>alert('xss')</script>"
    inv = Invoice(
        id=1,
        invoice_number="../../evil\\inv:1",
        customer_name=xss,
        vehicle_info="<img src=x onerror=alert(1)>",
        notes=xss,
        subtotal=100.0,
        grand_total=100.0,
        created_at="2026-12-16 12:00:00",
        items=[
            InvoiceItem(
                id=1,
                invoice_id=1,
                part_id=1,
                barcode=xss,
                part_number="PN<1>",
                part_name=f"Pad {xss}",
                quantity=1,
                unit_price=100.0,
                discount_percent=0.0,
                line_total=100.0,
                cost_price=50.0,
            )
        ],
    )
    html_out = build_receipt_html(inv, {"store_name": xss, "receipt_terms": xss})
    assert "<script>" not in html_out
    assert "<img src=x" not in html_out
    assert "&lt;script&gt;" in html_out

    safe_name = safe_filename_part(inv.invoice_number)
    assert ".." not in safe_name
    assert "/" not in safe_name
    assert "\\" not in safe_name
    assert ":" not in safe_name


def test_cloud_sync_blocks_untrusted_raw_url_and_updater_protects_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gist_payload = json.dumps(
        {
            "id": "g1",
            "public": False,
            "updated_at": "2026-12-16T00:00:00Z",
            "files": {
                SYNC_GIST_FILENAME: {
                    "truncated": True,
                    "raw_url": "https://evil.example.com/steal_token",
                    "content": "{...",
                }
            },
        }
    ).encode("utf-8")

    class FakeResp(io.BytesIO):
        headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=25.0, **kwargs: FakeResp(gist_payload),
    )
    with pytest.raises(ValueError, match="Blocked unsafe remote Gist raw_url"):
        fetch_gist_snapshot_conditional("ghp_secret", "g1")

    seen_headers: dict[str, str] = {}

    def fake_dl(req, timeout=60.0, **kwargs):
        seen_headers.clear()
        seen_headers.update({k.lower(): v for k, v in req.header_items()})
        return FakeResp(b"zipbytes")

    monkeypatch.setattr(urllib.request, "urlopen", fake_dl)
    download_update_file(
        "https://thirdparty.example.com/update.zip",
        tmp_path / "u.zip",
        token="ghp_secret_should_not_leak",
    )
    assert "authorization" not in seen_headers
