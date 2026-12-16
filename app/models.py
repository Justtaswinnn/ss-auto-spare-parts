"""Data models for SS AUTO SPARE PARTS."""

from dataclasses import dataclass, field


@dataclass
class Part:
    """Represents an auto spare part tracked in the store inventory."""

    name: str
    id: int | None = None
    barcode: str = ""
    part_number: str = ""
    category: str = "General"
    brand: str = ""
    vehicle_compatibility: str = ""
    rack_location: str = ""
    cost_price: float = 0.0
    mrp: float = 0.0
    selling_price: float = 0.0
    quantity: int = 0
    min_stock: int = 2
    notes: str = ""
    created_at: str = ""
    updated_at: str = ""
    is_new: bool = False

    @property
    def effective_mrp(self) -> float:
        """Return printed MRP when set, otherwise fall back to selling price."""
        return round(self.mrp if self.mrp > 0 else self.selling_price, 2)

    @property
    def is_low_stock(self) -> bool:
        """Return True when quantity is at or below the minimum stock threshold."""
        return self.quantity <= self.min_stock

    @property
    def stock_value(self) -> float:
        """Return total purchase cost value of remaining units."""
        return round(self.cost_price * max(self.quantity, 0), 2)


@dataclass
class StockMovement:
    """Audit record for any stock change."""

    id: int
    part_id: int
    part_name: str
    barcode: str
    movement_type: str  # IN, OUT, SALE, ADJUST
    quantity_change: int
    quantity_after: int
    reference: str
    note: str
    created_at: str


@dataclass
class CartItem:
    """Line item in an active billing cart before checkout."""

    part_id: int
    barcode: str
    part_number: str
    name: str
    unit_price: float
    quantity: int = 1
    max_available: int = 0
    discount_percent: float = 0.0
    cost_price: float = 0.0
    mrp: float = 0.0

    @property
    def unit_mrp(self) -> float:
        """Return printed unit MRP (never leaks purchase cost if MRP is unset)."""
        return round(self.mrp if self.mrp > 0 else self.unit_price, 2)

    @property
    def mrp_total(self) -> float:
        """Compute total customer MRP amount for this cart line."""
        return round(self.unit_mrp * self.quantity, 2)

    @property
    def actual_total(self) -> float:
        """Backward-compatible alias for total customer MRP on this cart line."""
        return self.mrp_total

    @property
    def line_total(self) -> float:
        """Compute net line total after item discount."""
        gross = self.unit_price * self.quantity
        discount = gross * (self.discount_percent / 100.0)
        return round(gross - discount, 2)

    @property
    def effective_discount_percent(self) -> float:
        """Return auto-calculated discount % when MRP exceeds selling total."""
        mrp_tot = self.mrp_total
        if mrp_tot > 0 and mrp_tot > self.line_total:
            return round(((mrp_tot - self.line_total) / mrp_tot) * 100.0, 1)
        return round(self.discount_percent, 1)


@dataclass
class InvoiceItem:
    """Persisted line item belonging to an invoice."""

    id: int | None
    invoice_id: int | None
    part_id: int | None
    barcode: str
    part_number: str
    part_name: str
    quantity: int
    unit_price: float
    discount_percent: float
    line_total: float
    cost_price: float = 0.0
    mrp: float = 0.0

    @property
    def unit_mrp(self) -> float:
        """Return printed unit MRP (falls back to selling rate if MRP is unset)."""
        return round(self.mrp if self.mrp > 0 else self.unit_price, 2)

    @property
    def mrp_total(self) -> float:
        """Compute total customer MRP amount for this invoice line."""
        return round(self.unit_mrp * self.quantity, 2)

    @property
    def actual_total(self) -> float:
        """Backward-compatible alias for total customer MRP on this invoice line."""
        return self.mrp_total

    @property
    def effective_discount_percent(self) -> float:
        """Return auto-calculated discount % when MRP exceeds selling total."""
        mrp_tot = self.mrp_total
        if mrp_tot > 0 and mrp_tot > self.line_total:
            return round(((mrp_tot - self.line_total) / mrp_tot) * 100.0, 1)
        return round(self.discount_percent, 1)


@dataclass
class ProfitResetRecord:
    """Audit record for password-protected Today's Profit resets."""

    id: int
    reset_at: str
    previous_profit: float
    note: str = ""


@dataclass
class Invoice:
    """Persisted sales invoice."""

    id: int | None
    invoice_number: str
    customer_name: str = "Walk-in Customer"
    customer_phone: str = ""
    vehicle_info: str = ""
    subtotal: float = 0.0
    discount_amount: float = 0.0
    tax_percent: float = 0.0
    tax_amount: float = 0.0
    grand_total: float = 0.0
    payment_method: str = "Cash"
    notes: str = ""
    created_at: str = ""
    items: list[InvoiceItem] = field(default_factory=list)

    @property
    def actual_total(self) -> float:
        """Return total customer MRP amount across all invoice items."""
        return round(sum(item.mrp_total for item in self.items), 2)
