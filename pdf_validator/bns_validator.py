"""
bns_validator.py – Dedicated BNS Section Validation System for MH-Automation.

Validates FIR sections (both from PDFs and structured text) against target BNS
sections with strict Act identification:
  - Target BNS sections (default): 281, 125(a), 106(1), 324 (ANY-match)
  - BNS and IPC are NEVER treated as interchangeable.
  - A section qualifies ONLY when its Act is positively identified as BNS.
  - IPC sections (e.g. 281 IPC, 324 IPC) are rejected (INVALID / NO_MATCH).
  - Missing, unclear, or ambiguous Act -> REVIEW_REQUIRED (never guessed).
  - Missing or unreadable PDF -> FAILED.
"""
import json
import logging
import os
import re
from typing import Any

logger = logging.getLogger("mh_automation")

_DIGIT_TRANSLATION = str.maketrans("०१२३४५६७८९", "0123456789")

DEFAULT_TARGET_BNS_SECTIONS = ["281", "125(a)", "106(1)", "324"]

TARGET_SECTION_METADATA = {
    "281": {
        "name": "Rash Driving",
        "require_subsection": False,
        "pattern": r"^281$",
    },
    "125(a)": {
        "name": "Injuries",
        "require_subsection": True,
        "pattern": r"^125(?:\([aअए]\)|[aअए])$",
    },
    "106(1)": {
        "name": "Death",
        "require_subsection": True,
        "pattern": r"^106(?:\(1\)|/1|-1|\([il]\)|/[il]|-[il])$",
    },
    "324": {
        "name": "Property Damage",
        "require_subsection": False,
        "pattern": r"^324$",
    },
    "303(2)": {
        "name": "Theft",
        "require_subsection": True,
        "pattern": r"^303(?:\(2\)|/2|-2)$",
    },
}

# Act identification regexes (applied to normalized text)
_BNS_ACT_RE = re.compile(
    r"(?:"
    r"\bb\.?\s*n\.?\s*s\.?\b"
    r"|bharatiya\s+nyaya\s+sanhita"
    r"|bhartiya\s+nyaya\s+sanhita"
    r"|भारतीय\s*न्याय\s*संहिता"
    r"|भा[^\n]{0,8}[नÛ]याय\s*सं[^\n]{0,8}"
    r"|बी\.?\s*एन\.?\s*एस\.?"
    r"|बी\s*fन\s*fस"
    r"|भा\.?\s*न्या\.?\s*सं\.?"
    r")",
    re.IGNORECASE,
)

_IPC_ACT_RE = re.compile(
    r"(?:"
    r"\bi\.?\s*p\.?\s*c\.?\b"
    r"|indian\s+penal\s+code"
    r"|भारतीय\s*दंड\s*संहिता"
    r"|भारतीय\s*दण्ड\s*संहिता"
    r"|भा[^\n]{0,8}दंड\s*सं[^\n]{0,8}"
    r"|भा\.?\s*दं\.?\s*सं\.?"
    r"|आई\.?\s*पी\.?\s*सी\.?"
    r")",
    re.IGNORECASE,
)

_OTHER_ACT_RE = re.compile(
    r"(?:"
    r"motor\s+vehicles?\s+act"
    r"|\bm\.?\s*v\.?\s*act\b"
    r"|मोटर\s*वाहन\s*अधिनियम"
    r"|maharashtra\s+police\s+act"
    r"|महाराष्ट्र\s*पोलीस\s*अधिनियम"
    r"|arms\s+act"
    r"|शस्त्र\s*अधिनियम"
    r"|n\.?\s*d\.?\s*p\.?\s*s\.?"
    r"|pocso"
    r"|sc\s*/?\s*st\s+act"
    r"|\bact\s*,?\s*(?:18|19|20)\d{2}\b"
    r"|(?:अधिनियम|धनयम|नियम)\s*,?\s*(?:18|19|20)\d{2}"
    r")",
    re.IGNORECASE,
)

# Section token patterns:
# 1. Contextual "106 1" immediately followed by an Act or inside section context
# 2. Standard: 281, 304A, 125(a), 125 (a), 125a, 106(1), 106 (1), 106/1, 106-1
_SECTION_TOKEN_RE = re.compile(
    r"(?<!\d)("
    r"106\s+1(?=\s*(?:B\.?\s*N\.?\s*S\.?|I\.?\s*P\.?\s*C\.?|[,;&\)\n]|$))"
    r"|\d{1,4}\s*(?:\(\s*[A-Za-z0-9अए]+\s*\)|[/\-]\s*[A-Za-z0-9]+|[A-Za-zअए](?=\b|\s|[,;]|$))?"
    r")",
    re.IGNORECASE,
)

_ACT_YEAR_RE = re.compile(r"\b(?:18|19|20)\d{2}\b")
_MALFORMED_MARKERS = {"na", "n/a", "none", "null", "-", "--", "---", "..."}


def normalize_digits(text: str | None) -> str:
    """Convert Devanagari digits (०-९) to ASCII digits (0-9)."""
    if text is None:
        return ""
    return str(text).translate(_DIGIT_TRANSLATION)


def _normalize_section_token(token: str) -> str:
    """Normalize a single extracted section token into canonical form."""
    t = normalize_digits(token).strip()
    # Contextual "106 1" -> "106(1)"
    m_space_sub = re.fullmatch(r"(106)\s+(1)", t)
    if m_space_sub:
        return "106(1)"
    # "125a" or "125 a" or "125(अ)" -> "125(a)"
    m_125a = re.fullmatch(r"125\s*(?:\(\s*([aAअए])\s*\)|([aAअए]))", t)
    if m_125a:
        return "125(a)"
    t = re.sub(r"\s*\(\s*", "(", t)
    t = re.sub(r"\s*\)\s*", ")", t)
    t = re.sub(r"\s*([/\-])\s*", r"\1", t)
    t = re.sub(r"\s+", "", t)
    # Normalize "106(i)" or "106/1" or "106-1" -> "106(1)"
    if re.fullmatch(r"106(?:\(1\)|/1|-1|\([il]\)|/[il]|-[il])", t, re.IGNORECASE):
        return "106(1)"
    # Lowercase subsection letters like 125(A) -> 125(a), keep 304A as 304A
    m_paren = re.fullmatch(r"(\d+)\(([A-Za-z0-9]+)\)", t)
    if m_paren:
        return f"{m_paren.group(1)}({m_paren.group(2).lower()})"
    return t


def _detect_act_in_text(text: str) -> str:
    """
    Identify the Act in a text snippet.
    Returns one of: 'BNS', 'IPC', 'OTHER', 'AMBIGUOUS', 'UNKNOWN'.
    """
    has_bns = bool(_BNS_ACT_RE.search(text))
    has_ipc = bool(_IPC_ACT_RE.search(text))
    has_other = bool(_OTHER_ACT_RE.search(text))

    if has_bns and has_ipc:
        return "AMBIGUOUS"
    if has_bns:
        return "BNS"
    if has_ipc:
        return "IPC"
    if has_other:
        return "OTHER"
    return "UNKNOWN"


def _strip_non_section_numbers(text: str) -> str:
    """Remove dates, times, FIR numbers, and act years so they aren't parsed as sections."""
    cleaned = text
    # Remove dates like 28/01/2024 or 28-01-2024
    cleaned = re.sub(r"\b\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}\b", " ", cleaned)
    # Remove times like 20:04:30
    cleaned = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", " ", cleaned)
    # Remove FIR/Crime/Year numbers like 0069/2024 or FIR No. 123
    cleaned = re.sub(r"\b\d{1,5}/\d{4}\b", " ", cleaned)
    cleaned = re.sub(r"(?i)\b(?:fir|crime|case)\s*(?:no\.?|number|सं\.?)\s*[:\-]?\s*\d+\b", " ", cleaned)
    # Remove Act years like 1860, 1988, 2023
    cleaned = _ACT_YEAR_RE.sub(" ", cleaned)
    return cleaned


def _preprocess_fir_pdf_table(norm_text: str) -> str:
    """
    If norm_text is a full FIR PDF containing the Item 2 'Acts / Sections' table,
    extract that block and pair consecutive Act + Section lines into '<Act> - <Section>'
    clauses so they parse cleanly without picking up FIR numbers or dates.
    """
    m = re.search(
        r"Acts\s*\([^)]*\)[^\n]*\n\s*Sections\s*\([^)]*\)(.*?)(?:FIRST INFORMATION REPORT|\n\s*3\.\s*\n)",
        norm_text,
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return norm_text

    block = m.group(1)
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]

    # Group lines by S.No. row markers (1, 2, 3...) when present
    rows: list[list[str]] = []
    cur_row: list[str] = []
    for ln in lines:
        if re.fullmatch(r"\d{1,2}", ln):
            if cur_row:
                rows.append(cur_row)
                cur_row = []
        else:
            cur_row.append(ln)
    if cur_row:
        rows.append(cur_row)

    paired_clauses: list[str] = []
    for rlines in rows:
        if len(rlines) >= 2:
            sec_line = rlines[-1]
            act_text = " ".join(rlines[:-1])
            paired_clauses.append(f"{act_text} - {sec_line}")
        elif rlines:
            paired_clauses.append(rlines[0])

    return " ; ".join(paired_clauses) if paired_clauses else norm_text


def parse_sections_with_act(raw_text: str | None) -> tuple[list[dict[str, str]], bool, str]:
    """
    Parse sections and positively identify the Act for each section.

    Returns:
      (entries, is_malformed, overall_act)
      - entries: [{"section": "281", "act": "BNS"}, ...]
      - is_malformed: True if text is missing, empty, truncated, or unparseable
      - overall_act: summary of Acts seen ("BNS", "IPC", "MIXED (BNS, IPC)", "UNKNOWN", etc.)
    """
    if not raw_text or not str(raw_text).strip():
        return [], True, "UNKNOWN"

    norm = normalize_digits(raw_text).strip()
    if norm.lower() in _MALFORMED_MARKERS or "..." in norm or "…" in norm:
        return [], True, "UNKNOWN"

    norm = _preprocess_fir_pdf_table(norm)

    # Split into clauses by ';' or newlines
    raw_clauses = [c.strip() for c in re.split(r"[;\r\n]+", norm) if c.strip()]
    if not raw_clauses:
        return [], True, "UNKNOWN"

    entries: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    acts_seen: set[str] = set()

    for clause in raw_clauses:
        clause_act = "UNKNOWN"
        section_part = clause

        # Format 1: "<Act Name> - <sections>" (standard Maharashtra website format)
        # Guard: only split on " - " / "-" as Act-vs-Sections if right side has digits
        # (otherwise right side is a description like "281 BNS - Rash Driving")
        if " - " in clause:
            left, right = clause.split(" - ", 1)
            if re.search(r"\d", right) or not re.search(r"\d", left):
                clause_act = _detect_act_in_text(left)
                if clause_act == "UNKNOWN":
                    clause_act = _detect_act_in_text(clause)
                section_part = right.strip()
            else:
                clause_act = _detect_act_in_text(clause)
                section_part = left.strip()
        elif "-" in clause and not re.match(r"^\d+-\d+$", clause):
            left, right = clause.split("-", 1)
            if re.search(r"[A-Za-z\u0900-\u097F]", left) and (re.search(r"\d", right) or not re.search(r"\d", left)):
                clause_act = _detect_act_in_text(left)
                if clause_act == "UNKNOWN":
                    clause_act = _detect_act_in_text(clause)
                section_part = right.strip()
            else:
                clause_act = _detect_act_in_text(clause)
        elif ":" in clause:
            left, right = clause.split(":", 1)
            left_act = _detect_act_in_text(left)
            if left_act != "UNKNOWN":
                clause_act = left_act
            else:
                clause_act = _detect_act_in_text(clause)
            section_part = right.strip()
        else:
            clause_act = _detect_act_in_text(clause)

        if not section_part:
            continue

        # Split comma / 'and' / '&' separated items within the clause
        items = [p.strip() for p in re.split(r"[,&]+|\band\b", section_part) if p.strip()]
        for item in items:
            # Check if this specific item has an inline Act (overrides clause_act)
            item_act = _detect_act_in_text(item)
            effective_act = item_act if item_act != "UNKNOWN" else clause_act

            cleaned_item = _strip_non_section_numbers(item)
            for m in _SECTION_TOKEN_RE.finditer(cleaned_item):
                tok = _normalize_section_token(m.group(1))
                if not tok:
                    continue
                if re.fullmatch(r"(?:18|19|20)\d{2}", tok):
                    continue
                # Check immediate trailing Act in cleaned_item if item_act was AMBIGUOUS
                if effective_act == "AMBIGUOUS":
                    tail = item[m.end():m.end() + 25]
                    tail_act = _detect_act_in_text(tail)
                    if tail_act in ("BNS", "IPC", "OTHER"):
                        effective_act = tail_act

                acts_seen.add(effective_act)
                pair = (tok, effective_act)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    entries.append({"section": tok, "act": effective_act})

    if not entries:
        return [], True, "UNKNOWN"

    concrete_acts = sorted(a for a in acts_seen if a not in ("UNKNOWN", "AMBIGUOUS"))
    if "AMBIGUOUS" in acts_seen:
        overall_act = "AMBIGUOUS"
    elif len(concrete_acts) == 1 and "UNKNOWN" not in acts_seen:
        overall_act = concrete_acts[0]
    elif len(concrete_acts) > 1:
        overall_act = f"MIXED ({', '.join(concrete_acts)})"
    elif concrete_acts and "UNKNOWN" in acts_seen:
        overall_act = f"PARTIAL ({', '.join(concrete_acts)}, UNKNOWN)"
    else:
        overall_act = "UNKNOWN"

    return entries, False, overall_act


def _match_target_section(section_tok: str, target_sections: list[str]) -> str | None:
    """Return canonical target section if section_tok matches, else None."""
    for target in target_sections:
        meta = TARGET_SECTION_METADATA.get(target)
        if meta:
            if re.fullmatch(meta["pattern"], section_tok, re.IGNORECASE):
                return target
        else:
            # Custom configured target section
            if section_tok.lower() == target.lower():
                return target
    return None


def extract_text_from_pdf(pdf_path: str) -> tuple[str, str | None]:
    """
    Extract searchable text from all pages of a PDF file.
    Returns (extracted_text, error_message_or_none).
    """
    if not pdf_path or not os.path.exists(pdf_path):
        return "", f"PDF file not found: {pdf_path}"

    if os.path.getsize(pdf_path) == 0:
        return "", f"PDF file is empty (0 bytes): {pdf_path}"

    # Verify %PDF header before parsing
    try:
        with open(pdf_path, "rb") as fh:
            if fh.read(4) != b"%PDF":
                return "", f"File is not a valid PDF (missing %PDF header): {pdf_path}"
    except OSError as exc:
        return "", f"Cannot read PDF file {pdf_path}: {exc}"

    pages_text: list[str] = []

    # Primary: PyMuPDF (fitz)
    try:
        import fitz
        with fitz.open(pdf_path) as doc:
            for page in doc:
                txt = page.get_text("text") or ""
                if txt.strip():
                    pages_text.append(txt)
        if pages_text:
            return "\n".join(pages_text), None
    except ImportError:
        pass
    except Exception as exc:
        logger.warning(f"PyMuPDF failed on {pdf_path}: {exc}")

    # Fallback: pdfplumber
    try:
        import pdfplumber
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                txt = page.extract_text() or ""
                if txt.strip():
                    pages_text.append(txt)
        if pages_text:
            return "\n".join(pages_text), None
        return "", "No searchable text found in PDF"
    except ImportError:
        return "", "Neither PyMuPDF nor pdfplumber is installed"
    except Exception as exc:
        return "", f"Unreadable PDF ({pdf_path}): {exc}"


class BNSValidator:
    """
    Dedicated BNS Section Validator for MH-Automation PDFs and text fixtures.
    """

    def __init__(
        self,
        target_sections: list[str] | None = None,
        mode: str = "bns",
        legacy_keyword_validation_enabled: bool = False,
        required_keywords: list[str] | None = None,
    ):
        self.target_sections = list(target_sections or DEFAULT_TARGET_BNS_SECTIONS)
        self.legacy_keyword_validation_enabled = legacy_keyword_validation_enabled
        self.required_keywords = required_keywords or [
            "FIR", "Police Station", "thana", "Date", "Section"
        ]
        # Never allow legacy keyword mode to silently override BNS validation
        if mode == "keywords" and not legacy_keyword_validation_enabled:
            logger.warning(
                "Legacy keyword validation requested but disabled by default; enforcing BNS mode"
            )
            self.mode = "bns"
        else:
            self.mode = mode or "bns"

    @classmethod
    def from_settings(cls, settings: dict) -> "BNSValidator":
        v_cfg = settings.get("validation", {})
        return cls(
            target_sections=v_cfg.get("target_bns_sections", DEFAULT_TARGET_BNS_SECTIONS),
            mode=v_cfg.get("validation_mode", "bns"),
            legacy_keyword_validation_enabled=v_cfg.get("legacy_keyword_validation_enabled", False),
            required_keywords=v_cfg.get("required_keywords"),
        )

    def validate_pdf(self, pdf_path: str) -> dict[str, Any]:
        """Extract text from a PDF and validate against target BNS sections."""
        original_text, err = extract_text_from_pdf(pdf_path)
        if err:
            return {
                "valid": False,
                "status": "FAILED",
                "mode": self.mode,
                "sections_found": [],
                "target_sections_found": [],
                "act_identified": None,
                "original_text": "",
                "normalized_text": "",
                "reason": err,
                "pdf_path": pdf_path,
            }
        return self.validate_text(original_text, pdf_path=pdf_path)

    def validate_text(self, original_text: str, pdf_path: str = "") -> dict[str, Any]:
        """Validate extracted text (or synthetic fixture text) against BNS rules."""
        normalized_text = normalize_digits(original_text)

        if self.mode == "keywords" and self.legacy_keyword_validation_enabled:
            return self._validate_keywords(original_text, normalized_text, pdf_path)

        entries, is_malformed, overall_act = parse_sections_with_act(original_text)

        if is_malformed or not entries:
            return {
                "valid": False,
                "status": "REVIEW_REQUIRED",
                "mode": "bns",
                "sections_found": [],
                "target_sections_found": [],
                "act_identified": "UNKNOWN",
                "original_text": original_text,
                "normalized_text": normalized_text,
                "reason": "Sections missing, empty, or uninterpretable in text",
                "pdf_path": pdf_path,
            }

        sections_found: list[dict[str, Any]] = []
        target_sections_found: list[str] = []
        has_unknown_or_ambiguous_target = False
        has_unknown_or_ambiguous_any = False

        for entry in entries:
            sec = entry["section"]
            act = entry["act"]
            matched_target = _match_target_section(sec, self.target_sections)
            is_bns_target = bool(matched_target and act == "BNS")

            if act in ("UNKNOWN", "AMBIGUOUS"):
                has_unknown_or_ambiguous_any = True
                if matched_target:
                    has_unknown_or_ambiguous_target = True

            meta = TARGET_SECTION_METADATA.get(matched_target or "", {})
            sections_found.append({
                "section": sec,
                "act": act,
                "is_target": is_bns_target,
                "name": meta.get("name", ""),
            })
            if is_bns_target and matched_target not in target_sections_found:
                target_sections_found.append(matched_target)

        # Positive BNS target match -> VALID
        if target_sections_found:
            return {
                "valid": True,
                "status": "VALID",
                "mode": "bns",
                "sections_found": sections_found,
                "target_sections_found": target_sections_found,
                "act_identified": overall_act,
                "original_text": original_text,
                "normalized_text": normalized_text,
                "reason": f"Contains target BNS sections: {', '.join(target_sections_found)}",
                "pdf_path": pdf_path,
            }

        # If Act could not be positively identified (especially for a target number) -> REVIEW_REQUIRED
        if has_unknown_or_ambiguous_target or has_unknown_or_ambiguous_any:
            return {
                "valid": False,
                "status": "REVIEW_REQUIRED",
                "mode": "bns",
                "sections_found": sections_found,
                "target_sections_found": [],
                "act_identified": overall_act,
                "original_text": original_text,
                "normalized_text": normalized_text,
                "reason": (
                    f"Act missing, unclear, or ambiguous ({overall_act}); "
                    "cannot confirm BNS vs IPC"
                ),
                "pdf_path": pdf_path,
            }

        # Act(s) positively identified (e.g., IPC or non-target BNS) and no target BNS section -> INVALID
        return {
            "valid": False,
            "status": "INVALID",
            "mode": "bns",
            "sections_found": sections_found,
            "target_sections_found": [],
            "act_identified": overall_act,
            "original_text": original_text,
            "normalized_text": normalized_text,
            "reason": (
                f"No target BNS sections ({', '.join(self.target_sections)}) found; "
                f"identified Act={overall_act}"
            ),
            "pdf_path": pdf_path,
        }

    def _validate_keywords(
        self, original_text: str, normalized_text: str, pdf_path: str
    ) -> dict[str, Any]:
        """Legacy keyword validation (disabled by default)."""
        lower = normalized_text.lower()
        found = [kw for kw in self.required_keywords if kw.lower() in lower]
        is_valid = len(found) == len(self.required_keywords)
        return {
            "valid": is_valid,
            "status": "VALID" if is_valid else "INVALID",
            "mode": "keywords",
            "sections_found": [{"keyword": k} for k in found],
            "target_sections_found": [],
            "act_identified": None,
            "original_text": original_text,
            "normalized_text": normalized_text,
            "reason": f"Legacy keyword check matched {len(found)}/{len(self.required_keywords)}",
            "pdf_path": pdf_path,
        }


def compare_website_and_pdf(
    website_matching_sections: list[str],
    pdf_validation_result: dict[str, Any],
) -> dict[str, Any]:
    """
    Secondary verification: compare website BNS match with PDF BNS validation.
    If PDF validation is not VALID or conflicts with website target BNS sections,
    mark REVIEW_REQUIRED so it does not proceed automatically to extraction.
    """
    if pdf_validation_result.get("status") != "VALID":
        return pdf_validation_result

    web_set = set(website_matching_sections or [])
    pdf_set = set(pdf_validation_result.get("target_sections_found") or [])

    if web_set and pdf_set and not (web_set & pdf_set):
        updated = dict(pdf_validation_result)
        updated["valid"] = False
        updated["status"] = "REVIEW_REQUIRED"
        updated["reason"] = (
            f"Conflict between website target BNS sections {sorted(web_set)} "
            f"and PDF target BNS sections {sorted(pdf_set)}"
        )
        return updated

    return pdf_validation_result
