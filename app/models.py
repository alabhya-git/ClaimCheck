"""Schemas exchanged with the model.

The read schema is all required strings (absent values are ""). That keeps it
inside the structured-output limits on optional and union-typed parameters,
and it means every value is the literal printed text, which is what gets
located on the page during verification.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

DOC_TYPES = ("invoice", "credit_note", "statement", "other")
TAX_TREATMENTS = ("separate", "included", "none_shown")


class LineRead(BaseModel):
    description: str = Field(description="Line description exactly as printed")
    item_code: str = Field(description="Vendor item / part / SKU code as printed, or empty")
    quantity: str = Field(description="Quantity exactly as printed")
    unit: str = Field(description="Unit of measure as printed, or empty")
    unit_price: str = Field(description="Unit price exactly as printed")
    amount: str = Field(description="Line amount exactly as printed")


class InvoiceRead(BaseModel):
    doc_type: Literal["invoice", "credit_note", "statement", "other"]
    vendor_name: str
    vendor_tax_id: str
    invoice_number: str
    invoice_date_printed: str
    invoice_date_iso: str
    date_is_ambiguous: bool
    po_reference: str
    other_references: list[str]
    currency: str
    lines: list[LineRead]
    subtotal: str
    tax_rate: str
    tax_amount: str
    freight: str
    total: str
    tax_treatment: Literal["separate", "included", "none_shown"]
    payment_terms: str
    stamps_or_notes: list[str]
    illegible_fields: list[str]

    # Enum casing is not guaranteed by structured outputs; compare case-insensitively.
    @field_validator("doc_type", mode="before")
    @classmethod
    def _doc_type(cls, v):
        s = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
        return s if s in DOC_TYPES else "other"

    @field_validator("tax_treatment", mode="before")
    @classmethod
    def _tax(cls, v):
        s = str(v or "").strip().lower().replace(" ", "_").replace("-", "_")
        return s if s in TAX_TREATMENTS else "none_shown"

    @classmethod
    def empty(cls) -> "InvoiceRead":
        return cls(
            doc_type="other", vendor_name="", vendor_tax_id="", invoice_number="",
            invoice_date_printed="", invoice_date_iso="", date_is_ambiguous=False,
            po_reference="", other_references=[], currency="", lines=[], subtotal="",
            tax_rate="", tax_amount="", freight="", total="", tax_treatment="none_shown",
            payment_terms="", stamps_or_notes=[], illegible_fields=[],
        )


class LineMapping(BaseModel):
    invoice_line: int = Field(description="0-based index of the invoice line")
    po_line_no: int = Field(description="PO line number it corresponds to, or 0 if none fits")
    reason: str = Field(description="One short phrase on why")


class LineMapResult(BaseModel):
    mappings: list[LineMapping]


class Explanation(BaseModel):
    summary: str = Field(description="Two sentences for the AP specialist")
    subject: str = Field(description="Subject line for the message to the owner")
    body: str = Field(description="Plain-text message body to the owner")
