from datetime import date
from decimal import Decimal as D

import pytest

from app.money import (digit_core, extract_po_numbers, fmt_money, fmt_num, levenshtein, norm_invoice_number,
                       parse_amount, parse_date, parse_pct, parse_qty)


@pytest.mark.parametrize("s,want", [
    ("1,050.00", D("1050.00")), ("$1,136.63", D("1136.63")), ("USD 5,033.63", D("5033.63")), ("4650.00", D("4650.00")),
    ("1.234,56", D("1234.56")), ("1 234,56", D("1234.56")), ("12,50", D("12.50")), ("(12.00)", D("-12.00")),
    ("12.00-", D("-12.00")), ("€ 99", D("99")), ("1'234.50", D("1234.50")), ("4.200", D("4.200")), ("", None),
    ("abc", None), ("1.234.567", D("1234567")), ("12.00 CR", D("-12.00")),
])
def test_parse_amount(s, want):
    assert parse_amount(s) == want


def test_parse_qty_with_units():
    assert parse_qty("250 BX") == D("250")
    assert parse_qty("1,000") == D("1000")
    assert parse_qty("12.5 kg") == D("12.5")


def test_parse_pct():
    assert parse_pct("8.25%") == D("8.25")
    assert parse_pct("0.0825") == D("8.25")


@pytest.mark.parametrize("s,want,amb", [
    ("13 Nov 2026", date(2026, 11, 13), False), ("Nov 13, 2026", date(2026, 11, 13), False),
    ("2026-11-13", date(2026, 11, 13), False), ("13/11/2026", date(2026, 11, 13), False),
    ("11/13/2026", date(2026, 11, 13), False), ("03/04/2026", date(2026, 3, 4), True),
    ("21-Oct-26", date(2026, 10, 21), False), ("November 5th 2026", date(2026, 11, 5), False),
])
def test_parse_date(s, want, amb):
    assert parse_date(s) == (want, amb)


def test_invoice_number_normalisation():
    assert norm_invoice_number("bf-20452") == "BF20452"
    assert norm_invoice_number("INV-00123") == "INV123"
    assert digit_core("CH-10058") == digit_core("10058") == "10058"
    assert levenshtein("BF20452", "BF20452A") == 1


def test_po_extraction():
    assert extract_po_numbers("PO-4471") == ["PO-4471"]
    assert extract_po_numbers("P.O. # 4471") == ["PO-4471"]
    assert extract_po_numbers("Purchase order: 4502") == ["PO-4502"]
    assert extract_po_numbers("4479") == ["PO-4479"]


def test_formatting():
    assert fmt_money(D("1136.625")) == "$1,136.63"
    assert fmt_num(D("1000.0000")) == "1,000"
    assert fmt_num(D("4.2000")) == "4.2"
