"""CSV and Excel (.xlsx) import/export helpers for SS AUTO SPARE PARTS."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from app.database import DatabaseManager
from app.models import Invoice, Part, StockMovement

PART_COLUMNS = [
    "barcode",
    "part_number",
    "name",
    "category",
    "brand",
    "vehicle_compatibility",
    "rack_location",
    "cost_price",
    "mrp",
    "selling_price",
    "quantity",
    "min_stock",
    "notes",
]


def export_parts_csv(parts: Iterable[Part], file_path: Path | str) -> int:
    """Write parts inventory to a UTF-8 CSV file and return row count."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(PART_COLUMNS)
        for p in parts:
            writer.writerow(
                [
                    p.barcode,
                    p.part_number,
                    p.name,
                    p.category,
                    p.brand,
                    p.vehicle_compatibility,
                    p.rack_location,
                    p.cost_price,
                    p.mrp,
                    p.selling_price,
                    p.quantity,
                    p.min_stock,
                    p.notes,
                ]
            )
            count += 1
    return count


def export_parts_xlsx(parts: Iterable[Part], file_path: Path | str) -> int:
    """Write parts inventory to a styled Excel .xlsx file and return row count."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Inventory"

    headers = [col.replace("_", " ").title() for col in PART_COLUMNS]
    ws.append(headers)
    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    count = 0
    for p in parts:
        ws.append(
            [
                p.barcode,
                p.part_number,
                p.name,
                p.category,
                p.brand,
                p.vehicle_compatibility,
                p.rack_location,
                p.cost_price,
                p.mrp,
                p.selling_price,
                p.quantity,
                p.min_stock,
                p.notes,
            ]
        )
        count += 1

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

    wb.save(path)
    return count


def _normalize_header(text: object) -> str:
    return str(text or "").strip().lower().replace(" ", "_")


def _parse_float(val: object, default: float = 0.0) -> float:
    try:
        return float(val) if val not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _parse_int(val: object, default: int = 0) -> int:
    try:
        return int(float(val)) if val not in (None, "") else default
    except (TypeError, ValueError):
        return default


def import_parts_from_file(db: DatabaseManager, file_path: Path | str) -> dict[str, int]:
    """Import or update parts from a CSV or XLSX file; returns added/updated/skipped counts."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    rows: list[dict[str, object]] = []

    if suffix == ".csv":
        with path.open("r", newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                rows.append({_normalize_header(k): v for k, v in row.items()})
    elif suffix in (".xlsx", ".xlsm"):
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        iter_rows = ws.iter_rows(values_only=True)
        raw_headers = next(iter_rows, None)
        if raw_headers:
            headers = [_normalize_header(h) for h in raw_headers]
            for raw_row in iter_rows:
                row_dict = {
                    headers[idx]: raw_row[idx] if idx < len(raw_row) else ""
                    for idx in range(len(headers))
                }
                rows.append(row_dict)
        wb.close()
    else:
        raise ValueError(f"Unsupported file format: {path.suffix}. Use .csv or .xlsx.")

    added = 0
    updated = 0
    skipped = 0

    for row in rows:
        name = str(row.get("name") or row.get("part_name") or "").strip()
        if not name:
            skipped += 1
            continue

        barcode = str(row.get("barcode") or "").strip()
        part_number = str(row.get("part_number") or "").strip()
        existing = None
        if barcode:
            existing = db.get_part_by_barcode(barcode)
        elif part_number:
            existing = db.get_part_by_barcode(part_number)

        part = Part(
            id=existing.id if existing else None,
            barcode=barcode or (existing.barcode if existing else ""),
            part_number=part_number,
            name=name,
            category=str(row.get("category") or "General").strip() or "General",
            brand=str(row.get("brand") or "").strip(),
            vehicle_compatibility=str(row.get("vehicle_compatibility") or row.get("vehicle") or "").strip(),
            rack_location=str(row.get("rack_location") or row.get("rack") or "").strip(),
            cost_price=max(0.0, _parse_float(row.get("cost_price"), 0.0)),
            mrp=max(0.0, _parse_float(row.get("mrp") or row.get("mrp_price") or row.get("actual_price"), 0.0)),
            selling_price=max(0.0, _parse_float(row.get("selling_price"), 0.0)),
            quantity=max(0, _parse_int(row.get("quantity"), 0)),
            min_stock=max(0, _parse_int(row.get("min_stock"), 2)),
            notes=str(row.get("notes") or "").strip(),
        )
        if existing:
            db.update_part(part)
            updated += 1
        else:
            db.add_part(part)
            added += 1

    return {"added": added, "updated": updated, "skipped": skipped}


def export_invoices_xlsx(invoices: Iterable[Invoice], file_path: Path | str) -> int:
    """Export invoice summary list to an Excel .xlsx file."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Invoices"
    ws.append(
        [
            "Invoice No",
            "Date",
            "Customer",
            "Phone",
            "Vehicle",
            "Subtotal",
            "Discount",
            "Tax %",
            "Tax Amount",
            "Grand Total",
            "Payment Method",
        ]
    )
    count = 0
    for inv in invoices:
        ws.append(
            [
                inv.invoice_number,
                inv.created_at,
                inv.customer_name,
                inv.customer_phone,
                inv.vehicle_info,
                inv.subtotal,
                inv.discount_amount,
                inv.tax_percent,
                inv.tax_amount,
                inv.grand_total,
                inv.payment_method,
            ]
        )
        count += 1
    wb.save(path)
    return count


def export_movements_csv(movements: Iterable[StockMovement], file_path: Path | str) -> int:
    """Export stock movement audit log to CSV."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["Timestamp", "Barcode", "Part Name", "Type", "Delta", "Qty After", "Reference", "Note"]
        )
        for m in movements:
            writer.writerow(
                [
                    m.created_at,
                    m.barcode,
                    m.part_name,
                    m.movement_type,
                    m.quantity_change,
                    m.quantity_after,
                    m.reference,
                    m.note,
                ]
            )
            count += 1
    return count
