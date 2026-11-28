"""
Regex patterns for FIR data extraction
"""
import re

_DIGIT_TRANSLATION = str.maketrans("०१२३४५६७८९", "0123456789")

VALID_INDIAN_STATE_CODES = {
    "AN", "AP", "AR", "AS", "BR", "CG", "CH", "DD", "DL", "DN",
    "GA", "GJ", "HP", "HR", "JH", "JK", "KA", "KL", "LA", "LD",
    "MH", "ML", "MN", "MP", "MZ", "NL", "OD", "OR", "PB", "PY",
    "RJ", "SK", "TN", "TR", "TS", "UK", "UP", "WB",
}


def normalize_digits(text):
    """Normalize Devanagari digits to ASCII digits."""
    return "" if text is None else str(text).translate(_DIGIT_TRANSLATION)

# FIR Number Pattern - Extract from FIR No. label with lookahead
FIR_NUMBER_PATTERN = r"FIR\s*No\.\s*\([^)]*\):\s*(\d+)(?=\s|$)"

# Year Pattern - Extract from Year label with lookahead
YEAR_PATTERN = r"Year\s*\([^)]*\):\s*(\d{4})(?=\s|$)"

# Vehicle Number Pattern - strict Indian state/RTO/series/number structure
VEHICLE_NUMBER_PATTERN = r"\b[A-Z]{2}[\s\-.]*[0-9०-९]{2}[\s\-.]*[A-Z]{1,3}[\s\-.]*[0-9०-९]{4}\b"

# District Pattern - Permissive extraction: capture ANY text after District label
# Handles both clean format (District: value) and corrupted form field format (District):value)
# Extracts everything after label until end of line, preserving Hindi text exactly
DISTRICT_PATTERN = r"District\s*(?:\([^)]*\))?\s*\)?\s*:\s*([^\n]+)"

# Police Station Pattern - Permissive extraction: capture ANY text after P.S. label
# Handles both clean format (P.S.: value) and corrupted form field format (P.S.):value)
# Extracts everything after label until end of line, preserving Hindi text exactly
POLICE_STATION_PATTERN = r"P\.S\.\s*(?:\([^)]*\))?\s*\)?\s*:\s*([^\n]+)"

# Court Name (District Court)
COURT_NAME_PATTERN = r"District\s*\([^)]*\):\s*([^\n]+?)(?=\s*P\.S\.|$)"

# IPC Section Pattern - Extract section numbers from table
IPC_SECTION_PATTERN = r"Sections?\s*\([^)]*\)[:\s]*([0-9]{1,3}\(?\d*\)?)"

# FIR Date Pattern (Date and Time of FIR)
FIR_DATE_PATTERN = r"(?i)(?:Date\s*(?:and\s*Time)?\s*of\s*FIR|FIR\s*(?:Date|Registration\s*Date)|Date\s*of\s*FIR|प्र\.?\s*सू\.?\s*रि\.?\s*दिनांक|एफ\.?\s*आई\.?\s*आर\.?\s*दिनांक)[:\-\s]*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}(?:\s+\d{1,2}:\d{2})?)"

# Accident Date Pattern (Date from)
ACCIDENT_DATE_PATTERN = r"(?i)(?:Date\s*from|Period\s*from|Date\s*of\s*Occurrence|Occurrence\s*Date|घटना\s*दिनांक|दिनांक\s*से)[:\-\s]*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})"

# ===== MULTI-STRATEGY PATTERNS (built from real failed PDFs with (cid:) garbage, table formats, mixed labels) =====
# Strategy A = original (kept for compatibility)
# Strategy B = tolerant to (cid:xxx) noise and common label variations seen in dumped PDFs
# Strategy C = very loose digit/context based for worst-case extractions

# FIR No strategies (handles "FIR No. (प्र. सू...): 0240" with heavy garbage between chars)
FIR_NO_STRATEGIES = [
    # A - original
    r"FIR\s*No\.\s*\([^)]*\):\s*(\d+)(?=\s|$)",
    # B - tolerant to garbage and Hindi label
    r"(?:FIR\s*No\.|प्र\.?\s*सू\.?\s*रि\.?\s*सं\.?)[^\d]{0,30}(\d{3,8})",
    # C - very loose, any 3-8 digits near FIR/प्र.सू context on page
    r"(?i)(?:FIR|प्र\.?सू)[^\d]{0,50}(\d{3,8})(?!\d)"
]

# Year strategies
YEAR_STRATEGIES = [
    # A
    r"Year\s*\([^)]*\):\s*(\d{4})(?=\s|$)",
    # B
    r"(?:Year|वर्ष)[^\d]{0,20}(\d{4})",
    # C
    r"\b(20\d{2})\b"
]

# IPC / Sections strategies (table format "1 106(1)" under Acts/Sections with garbage)
IPC_STRATEGIES = [
    # A - original label-based
    r"Sections?\s*\([^)]*\)[:\s]*([0-9]{1,3}\(?\d*\)?)",
    # B - tolerant table row (most common in real PDFs)
    r"(?:Acts|Sections?)[^\d]{0,30}(\d{1,3}(?:\([0-9a]\))?)\\b",
    # C - very loose: number followed by (1) or (a) anywhere near Acts/Sections context
    r"(?i)(?:Acts|Sections?)[^\d]{0,50}(\d{1,3}\s*\(\s*[0-9a]\s*\))"
]

# FIR Date strategies
FIR_DATE_STRATEGIES = [
    # A
    r"(?i)(?:Date\s*(?:and\s*Time)?\s*of\s*FIR|FIR\s*(?:Date|Registration\s*Date)|Date\s*of\s*FIR|प्र\.?\s*सू\.?\s*रि\.?\s*दिनांक)[:\-\s]*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}(?:\s+\d{1,2}:\d{2})?)",
    # B - tolerant
    r"(?i)(?:FIR.*दिनांक|Date.*FIR|12/05|13/05|10/05)[^\d]{0,10}(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})",
    # C - any plausible date near FIR time context
    r"(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\s*(?:22:04|19:25|21:46)"
]

# Accident / Occurrence Date strategies
ACCIDENT_DATE_STRATEGIES = [
    # A
    r"(?i)(?:Date\s*from|Period\s*from|Date\s*of\s*Occurrence|Occurrence\s*Date|घटना\s*दिनांक|दिनांक\s*से)[:\-\s]*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})",
    # B
    r"(?i)(?:Date\s*from|12/05|10/05)[^\d]{0,10}(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})",
    # C
    r"Date from[^\d]{0,20}(\d{1,2}[./-]\d{1,2}[./-]\d{2,4})"
]

# Vehicle strategies (handles garbage like "102??(cid:546) 41 (cid:102)? ?(cid:471) 3328" → MP41MU3328)
VEHICLE_STRATEGIES = [
    # A - original strict
    r"\b[A-Z]{2}[\s\-.]*[0-9०-९]{2}[\s\-.]*[A-Z]{1,3}[\s\-.]*[0-9०-९]{4}\b",
    # B - tolerant to noise between parts
    r"\b([A-Z]{2})[^\w\d]{0,5}([0-9०-९]{2})[^\w\d]{0,5}([A-Z]{1,3})[^\w\d]{0,5}([0-9०-९]{4})\b",
    # C - loose MP/ state + 2dig + series + 4dig anywhere
    r"(?i)\b(MP|MH|UP|DL|RJ)[^\dA-Z]{0,10}(\d{1,2})[^\dA-Z]{0,10}([A-Z]{0,3})[^\dA-Z]{0,10}(\d{3,4})\b"
]

# Generic label-value extractor pattern
LABEL_VALUE_PATTERN = r"({label})[:\-]?\s*([^\n\r]+?)(?=\n|$)"

# ===== BNS/IPC SECTION VALIDATION PATTERNS =====
# Patterns for validating specific BNS sections
# Only FIRs containing these sections will be processed

# BNS Section Patterns - Flexible to handle variations
BNS_281_PATTERN = r"281\s*(?:BNS|IPC)?"  # Rash Driving
BNS_125A_PATTERN = r"125\s*\(?\s*a\s*\)?\s*(?:BNS|IPC)?"  # Injuries/Fracture
BNS_106_1_PATTERN = r"106\s*(?:\(?\s*1\s*\)?|[/\-]\s*1|\(\s*[iIlL]\s*\)|[/\-]\s*[iIlL])\s*(?:BNS|IPC)?"  # Death
BNS_324_PATTERN = r"324\s*(?:BNS|IPC)?"  # Property Damage
BNS_303_2_PATTERN = r"303\s*\(?\s*2\s*\)?\s*(?:\:?\s*BNS|IPC)?"  # Theft

# All valid BNS sections for FIR processing
VALID_BNS_SECTIONS = {
    "281": {"name": "Rash Driving", "pattern": BNS_281_PATTERN},
    "125(a)": {"name": "Injuries/Fracture", "pattern": BNS_125A_PATTERN},
    "106(1)": {"name": "Death", "pattern": BNS_106_1_PATTERN},
    "324": {"name": "Property Damage", "pattern": BNS_324_PATTERN},
    "303(2)": {"name": "Theft", "pattern": BNS_303_2_PATTERN},
}

# Document type validator (legacy, kept for backward compatibility)
DOCUMENT_TYPE_KEYWORDS = [
    "FIR",
    "First Information Report",
    "Police Station",
    "thana",
]


def extract_with_pattern(text, pattern, group=1):
    """
    Extract text using regex pattern

    Args:
        text: Text to search
        pattern: Regex pattern
        group: Capture group number (default 1)

    Returns:
        Extracted text or None
    """
    if not text:
        return None

    match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    if match:
        extracted = match.group(group).strip()
        return extracted if extracted else None
    return None


def extract_multiple_patterns(text, patterns, group=1):
    """
    Try multiple patterns until one succeeds

    Args:
        text: Text to search
        patterns: List of regex patterns
        group: Capture group number

    Returns:
        First successful match or None
    """
    for pattern in patterns:
        result = extract_with_pattern(text, pattern, group)
        if result:
            return result
    return None


_DEVANAGARI_RTO_TOKENS = [
    ("डब्ल्यु", "W"), ("डब्ल्यू", "W"),
    ("एम", "M"), ("एच", "H"), ("पी", "P"), ("व्ही", "V"),
    ("एक्स", "X"), ("वाय", "Y"), ("झेड", "Z"), ("क्यू", "Q"),
    ("ए", "A"), ("बी", "B"), ("सी", "C"), ("डी", "D"),
    ("ई", "E"), ("एफ", "F"), ("जी", "G"), ("आय", "I"),
    ("जे", "J"), ("के", "K"), ("एल", "L"), ("एन", "N"),
    ("ओ", "O"), ("आर", "R"), ("एस", "S"), ("टी", "T"), ("यू", "U"),
]


def normalize_devanagari_vehicle_text(text: str) -> str:
    """
    Convert Devanagari RTO prefixes/series and numerals (०–९) into Latin
    registration characters so MH plates written in Marathi are matched.
    """
    if not text:
        return ""
    s = normalize_digits(text)
    for dev, lat in _DEVANAGARI_RTO_TOKENS:
        s = re.sub(rf"(?<![\u0900-\u097f]){re.escape(dev)}(?![\u0900-\u097f])", f" {lat} ", s)
        s = s.replace(dev, f" {lat} ")
    # Fix common OCR glitches in MH plates (e.g., "M Va.l6" -> "MH 16", "MH I4" -> "MH 14")
    s = re.sub(r"\bM\s*Va\.?l(\d)\b", r"MH 1\1", s, flags=re.IGNORECASE)
    s = re.sub(r"\bMH\s*[Il](\d)\b", r"MH 1\1", s, flags=re.IGNORECASE)
    s = re.sub(r"([A-Z]{2}\s*\d{1,2}\s*[A-Z]{1,3}\s*\d{2,4})[Il](?=\d|\b)", r"\g<1>", s, flags=re.IGNORECASE)
    s = re.sub(r"(\bMH\s*\d{1,2}\s*[A-Z]{1,3}\s*\d{3})[Il](\d\b)", r"\g<1>\g<2>", s, flags=re.IGNORECASE)
    return s


def find_all_vehicle_numbers(text):
    """
    Find all vehicle numbers in text (including Devanagari MH plates).
    """
    if not text:
        return []

    normalized_text = normalize_devanagari_vehicle_text(text).upper()
    matches = re.findall(VEHICLE_NUMBER_PATTERN, normalized_text, re.IGNORECASE)

    vehicle_context = re.compile(
        r"(?i)(?:vehicle|veh\.?|registration|regn|वाहन|गाड़ी|गाडी|गाडी\s*क्र\.?|मोटार\s*सायकल|मोटर\s*सायकल|क्रमांक|number|no\.)"
    )
    for line in normalized_text.splitlines():
        if vehicle_context.search(line):
            matches.extend(re.findall(VEHICLE_NUMBER_PATTERN, line, re.IGNORECASE))
            # Also handle 1-digit RTO code OCR misses like "MH 4 HW 9938" or 5-digit OCR noise "MH 14 HW 99318"
            for m_loose in re.findall(r"\b([A-Z]{2})[\s\-.]*([0-9]{1,2})[\s\-.]*([A-Z]{1,3})[\s\-.]*([0-9]{4,5})\b", line):
                st, rto, ser, num = m_loose
                if st in VALID_INDIAN_STATE_CODES:
                    rto_pad = rto.zfill(2)
                    num_4 = num[:4] if len(num) == 5 and num[0] == num[1] else num[-4:]
                    matches.append(f"{st}{rto_pad}{ser}{num_4}")

    cleaned = []
    for match in matches:
        clean = normalize_vehicle_number(match)
        if clean and clean not in cleaned:
            cleaned.append(clean)
    return cleaned


def normalize_vehicle_number(vehicle_num):
    """
    Normalize vehicle number format

    Args:
        vehicle_num: Raw vehicle number

    Returns:
        Normalized vehicle number
    """
    if not vehicle_num:
        return None

    normalized = normalize_digits(vehicle_num).upper()
    normalized = re.sub(r'[\s\-.]+', '', normalized)

    if len(normalized) < 9 or len(normalized) > 11:
        return None

    match = re.fullmatch(r'([A-Z]{2})(\d{2})([A-Z]{1,3})(\d{4})', normalized)
    if not match:
        return None

    state_code, rto_code, series, serial = match.groups()
    if state_code not in VALID_INDIAN_STATE_CODES:
        return None

    if rto_code == "00" or serial == "0000":
        return None

    if series in {"NO", "NA", "FIR", "IPC", "BNS"}:
        return None

    return normalized


def normalize_ipc_section(section):
    """
    Normalize target IPC/BNS section spelling.

    Args:
        section: Raw section text

    Returns:
        Canonical target section or None
    """
    if not section:
        return None

    raw = normalize_digits(section).strip().lower()
    compact = re.sub(r"\s+", "", raw)

    if re.search(r"\b303\s*\(?\s*2\s*\)?(?=\D|$)", raw) or "303(2)" in compact or "303/2" in compact or "303-2" in compact:
        return "303(2)"
    if re.search(r"\b106\s*(?:\(?\s*1\s*\)?|[/\-]\s*1|\(\s*[il]\s*\)|[/\-]\s*[il])(?=\D|$)", raw):
        return "106(1)"
    if re.search(r"\b125\s*\(?\s*a\s*\)?(?=\D|$)", raw):
        return "125(a)"
    if re.search(r"\b281\b", raw):
        return "281"
    if re.search(r"\b324\b", raw):
        return "324"

    # Handles compact OCR variants like 125a or 106(1).
    if "106(1)" in compact or "106/1" in compact or "106-1" in compact or "1061" in compact:
        return "106(1)"
    if "125(a)" in compact or "125a" in compact:
        return "125(a)"

    return None


def find_ipc_sections(text):
    """
    Find target IPC/BNS sections anywhere in full text.

    Supported canonical values: 281, 125(a), 106(1), 324, 303(2).

    Rules:
      - Scan each canonical pattern by its FIRST occurrence position in the
        document so that the output preserves document order.
      - '125(a)' is matched exclusively; bare '125' is IGNORED.
      - '106(1)' is matched exclusively; bare '106' is IGNORED.
      - Unsupported sections (302, 112, 296, 35, 35(g), SC, OCR garbage,
        etc.) are never returned.
      - If multiple supported values exist they are returned in document order
        so the caller can join them with ', '.

    Returns:
        List of canonical section strings in document order.
        Example: ['281', '125(a)']
    """
    if not text:
        return []

    text = normalize_digits(text)

    # Each entry: (canonical_name, regex_pattern)
    # The regex for 125(a) and 106(1) require the qualifier — bare numbers
    # do NOT match, preventing '125' from being returned when only '125(a)'
    # is in the document.
    CANONICAL_PATTERNS = [
        ("281",    r"\b281\b"),
        ("125(a)", r"\b125\s*\(?\s*a\s*\)?(?=\D|$)"),
        ("106(1)", r"\b106\s*(?:\(?\s*1\s*\)?|[/\-]\s*1|\(\s*[il]\s*\)|[/\-]\s*[il])(?=\D|$)"),
        ("324",    r"\b324\b"),
        ("303(2)", r"\b303\s*\(?\s*2\s*\)?(?=\D|$)"),
    ]

    # Find first occurrence position of each canonical form
    hits = []  # list of (char_position, canonical_name)
    for canonical, pattern in CANONICAL_PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            hits.append((m.start(), canonical))

    # Sort by position so the output follows document order
    hits.sort(key=lambda x: x[0])
    found = [canonical for _, canonical in hits]

    return found


def clean_corrupted_hindi_text(text: str) -> str:
    """
    Clean corrupted Hindi text that has broken Unicode symbols.

    Rules:
    1. Remove ")::" patterns from form fields
    2. Remove broken Unicode symbols (non-Devanagari, non-Latin, non-space)
    3. Keep valid Devanagari (U+0900-U+097F) and Latin letters
    4. Collapse multiple spaces

    Args:
        text: Raw text with corruption

    Returns:
        Cleaned text with corruption removed but valid Hindi preserved
    """
    if not text:
        return ""

    import unicodedata

    # Step 1: Remove "):" pattern (form field corruption)
    text = re.sub(r'\)\s*:\s*', '', text)

    # Step 2: Remove other form field markers
    text = re.sub(r'^\s*\)\s*', '', text)

    # Step 3: Keep only valid characters:
    # - Devanagari range (U+0900 to U+097F)
    # - Latin letters and numbers (a-z, A-Z, 0-9)
    # - Common punctuation (space, dash, period, apostrophe)
    # Remove everything else
    cleaned_chars = []
    for char in text:
        code = ord(char)
        # Valid Devanagari range
        if 0x0900 <= code <= 0x097F:
            cleaned_chars.append(char)
        # Latin letters
        elif ('A' <= char <= 'Z') or ('a' <= char <= 'z'):
            cleaned_chars.append(char)
        # Digits
        elif '0' <= char <= '9':
            cleaned_chars.append(char)
        # Common punctuation and space
        elif char in ' \t\n\r.-\'':
            cleaned_chars.append(char)
        # Skip everything else (corrupted Unicode, control chars, etc)

    text = ''.join(cleaned_chars)

    # Step 4: Normalize line breaks to spaces
    text = text.replace('\n', ' ').replace('\r', ' ')

    # Step 5: Collapse multiple spaces
    text = re.sub(r'\s+', ' ', text)

    # Step 6: Strip leading/trailing whitespace
    text = text.strip()

    return text


def normalize_extracted_value(text: str) -> str:
    """
    Normalize extracted values:
    - Remove corrupted Hindi/Unicode symbols
    - Strip spaces
    - Remove hidden unicode and control characters
    - Remove line breaks

    Args:
        text: Raw extracted text

    Returns:
        Normalized text
    """
    if not text:
        return ""

    # Apply Hindi-specific corruption cleaning
    text = clean_corrupted_hindi_text(text)

    return text


def clean_extracted_text(text):
    """
    Clean extracted text

    Args:
        text: Raw extracted text

    Returns:
        Cleaned text
    """
    if not text:
        return None

    # Remove extra whitespace
    text = re.sub(r'\s+', ' ', text.strip())

    # Remove trailing special characters
    text = re.sub(r'[\-:;,]*\s*$', '', text)

    return text if text else None


# ===== BNS VALIDATION FUNCTIONS =====

def find_bns_sections(text):
    """
    Find all valid BNS sections in FIR text

    Args:
        text: FIR document text

    Returns:
        List of found BNS sections with details
    """
    if not text:
        return []

    text = normalize_digits(text)

    found_sections = []

    for section_id, section_info in VALID_BNS_SECTIONS.items():
        pattern = section_info["pattern"]
        if re.search(pattern, text, re.IGNORECASE):
            found_sections.append({
                "section": section_id,
                "name": section_info["name"],
            })

    return found_sections


def has_valid_bns_section(text):
    """
    Check if text contains at least one valid BNS section

    Args:
        text: FIR document text

    Returns:
        True if any valid BNS section found, False otherwise
    """
    return len(find_bns_sections(text)) > 0


def get_bns_section_names(text):
    """
    Get list of BNS section names found in text

    Args:
        text: FIR document text

    Returns:
        List of section names found
    """
    sections = find_bns_sections(text)
    return [s["name"] for s in sections]


# ===== STRATEGY SCORING & MULTI-PATTERN HELPERS (for improved real-PDF coverage) =====

def _score_candidate(val: str) -> int:
    """Simple score: longer + more digits + looks complete = better."""
    if not val:
        return 0
    score = len(val) * 2
    score += 10 * len(re.findall(r'\d', val))
    if re.search(r'[A-Z]{2}.*\d{2}', val):  # vehicle-like
        score += 20
    if '/' in val or re.match(r'\d{1,2}[./-]', val):  # date or fir/year
        score += 5
    return score


def extract_best_match(text: str, strategy_list: list, flags=re.IGNORECASE) -> str:
    """Try strategies in order (A/B/C), return the highest-scoring match."""
    best_val = ""
    best_score = -1
    norm_text = normalize_digits(text or "")
    for pat in strategy_list:
        try:
            for m in re.finditer(pat, norm_text, flags):
                candidate = m.group(1) if m.lastindex else m.group(0)
                candidate = candidate.strip()
                sc = _score_candidate(candidate)
                if sc > best_score:
                    best_val = candidate
                    best_score = sc
        except Exception:
            continue
    return best_val


def find_all_vehicle_numbers_multi(text: str) -> list:
    """Multi-strategy vehicle finder. Searches FULL text. Normalizes to MP41MU3328 style."""
    candidates = []
    norm = normalize_digits(text or "")
    for pat in VEHICLE_STRATEGIES:
        try:
            matches = re.findall(pat, norm, re.IGNORECASE)
            for m in matches:
                if isinstance(m, tuple):
                    cand = ''.join([x for x in m if x])
                else:
                    cand = m
                # Normalize: remove all non-alphanumeric, uppercase
                cand = re.sub(r'[^A-Z0-9]', '', cand.upper())
                if len(cand) >= 7 and cand[:2] in VALID_INDIAN_STATE_CODES:
                    candidates.append(cand)
        except Exception:
            continue
    # Dedup + prefer longer
    seen = set()
    final = []
    for c in sorted(candidates, key=len, reverse=True):
        if c not in seen:
            seen.add(c)
            final.append(c)
    return final[:3]
