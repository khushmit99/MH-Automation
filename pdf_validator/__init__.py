"""pdf_validator package — Dedicated BNS Section Validation System for MH-Automation."""

from pdf_validator.bns_validator import (
    BNSValidator,
    normalize_digits,
    parse_sections_with_act,
    compare_website_and_pdf,
)

__all__ = [
    "BNSValidator",
    "normalize_digits",
    "parse_sections_with_act",
    "compare_website_and_pdf",
]
