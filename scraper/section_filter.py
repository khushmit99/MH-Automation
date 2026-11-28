"""
section_filter.py – Website-level BNS Section Parsing, Normalization, and
Classification for MH-Automation.

CRITICAL RULE:
  BNS and IPC are NEVER interchangeable.
  A section qualifies as MATCH ONLY when its Act is positively identified as BNS.
  - MATCH:           Positively identified target BNS section present -> eligible for download.
  - NO_MATCH:        Act(s) positively identified (e.g. IPC, MV Act, or non-target BNS)
                     and NO target BNS section present -> do NOT download.
  - REVIEW_REQUIRED: Sections missing, malformed, or Act missing/unclear/ambiguous ->
                     do NOT automatically download; save for manual review.
"""
import json
import logging
from typing import Any

from pdf_validator.bns_validator import (
    BNSValidator,
    DEFAULT_TARGET_BNS_SECTIONS,
    normalize_digits,
    parse_sections_with_act,
)

logger = logging.getLogger("mh_automation")


def parse_sections(raw_text: str | None) -> tuple[list[str], bool]:
    """
    Backward-compatible helper returning (normalized_section_tokens, is_malformed).
    """
    entries, is_malformed, _ = parse_sections_with_act(raw_text)
    tokens: list[str] = []
    seen: set[str] = set()
    for e in entries:
        sec = e["section"]
        if sec not in seen:
            seen.add(sec)
            tokens.append(sec)
    return tokens, is_malformed


class SectionFilter:
    """
    Website-level section classifier using strict BNS Act identification.
    """

    def __init__(self, criteria_path: str = "config/section_criteria.json"):
        with open(criteria_path, "r", encoding="utf-8") as f:
            self.criteria = json.load(f)

        targets = self.criteria.get("target_bns_sections")
        if not targets:
            targets = [
                item["canonical"]
                for item in self.criteria.get("target_sections", [])
                if item.get("canonical")
            ]
        self.target_sections = targets or list(DEFAULT_TARGET_BNS_SECTIONS)
        self.validator = BNSValidator(
            target_sections=self.target_sections,
            mode=self.criteria.get("validation_mode", "bns"),
        )

    def evaluate(self, raw_sections_text: str | None) -> dict[str, Any]:
        """
        Inspect website Sections column text BEFORE clicking Download.

        Returns:
          {
            "original_sections": str,
            "normalized_sections": list[str],
            "identified_act": str,
            "matching_sections": list[str],
            "match_status": "MATCH" | "NO_MATCH" | "REVIEW_REQUIRED",
            "download_eligible": bool,
            "match_reason": str,
          }
        """
        original = (raw_sections_text or "").strip()
        res = self.validator.validate_text(original)
        norm_tokens = [s["section"] for s in res["sections_found"] if "section" in s]
        # Deduplicate while preserving order
        seen: set[str] = set()
        unique_tokens: list[str] = []
        for tok in norm_tokens:
            if tok not in seen:
                seen.add(tok)
                unique_tokens.append(tok)

        act_id = res.get("act_identified") or "UNKNOWN"
        status = res["status"]

        if status == "VALID":
            return {
                "original_sections": original,
                "normalized_sections": unique_tokens,
                "identified_act": act_id,
                "matching_sections": res["target_sections_found"],
                "match_status": "MATCH",
                "download_eligible": True,
                "match_reason": res["reason"],
            }

        if status == "REVIEW_REQUIRED":
            return {
                "original_sections": original,
                "normalized_sections": unique_tokens,
                "identified_act": act_id,
                "matching_sections": [],
                "match_status": "REVIEW_REQUIRED",
                "download_eligible": False,
                "match_reason": res["reason"],
            }

        # status == "INVALID" -> NO_MATCH
        return {
            "original_sections": original,
            "normalized_sections": unique_tokens,
            "identified_act": act_id,
            "matching_sections": [],
            "match_status": "NO_MATCH",
            "download_eligible": False,
            "match_reason": res["reason"],
        }
