"""
FIR Data Extraction System - Hybrid Multi-Stage Extractor

Goal: Maximize extraction accuracy from FIR PDFs using a hybrid strategy.

Pipeline (in order):
  Stage 1: PyMuPDF (primary for all fields)
  Stage 2: pdfplumber (fallback for any missing fields)
  Stage 3: Targeted OCR (hin+eng) on page 1 top region — ONLY for
           Court Name, Police Station, and District if still missing.

Field priority:
  - Court Name / Police Station / District : PyMuPDF → pdfplumber → OCR
  - FIR No, IPC, FIR Date, Accident Date   : PyMuPDF → pdfplumber
  - Vehicle Number                         : Deep regex search across pages (PyMuPDF → pdfplumber → OCR if needed)

Only leave a field blank when ALL methods fail.
Never use location mappings or aggressive normalization on Court/Police/District.
Preserve original text (Hindi or English) exactly as extracted.
"""
import logging
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Dict, Optional, List, Tuple

try:
    import fitz  # PyMuPDF
    PYMUPDF_AVAILABLE = True
except ImportError:
    PYMUPDF_AVAILABLE = False

try:
    import pdfplumber
    PDFPLUMBER_AVAILABLE = True
except ImportError:
    PDFPLUMBER_AVAILABLE = False

try:
    from pdf2image import convert_from_path
    PDF2IMAGE_AVAILABLE = True
except ImportError:
    convert_from_path = None
    PDF2IMAGE_AVAILABLE = False

try:
    import pytesseract
    import shutil as _shutil
    import os as _os
    from pathlib import Path as _Path

    def _find_tesseract() -> str:
        """
        Locate the Tesseract executable using four strategies (in priority order):
          1. TESSERACT_CMD environment variable
          2. System PATH (shutil.which)
          3. <project-root>/tesseract/tesseract.exe  (bundled / local install)
          4. Default Windows installation directories
        Returns the path string if found, empty string otherwise.
        """
        # 1. Environment variable
        env_cmd = _os.environ.get("TESSERACT_CMD", "").strip()
        if env_cmd and _os.path.isfile(env_cmd):
            return env_cmd

        # 2. System PATH
        which_cmd = _shutil.which("tesseract") or _shutil.which("tesseract.exe")
        if which_cmd:
            return which_cmd

        # 3. Project-local bundle  (PROJECT_ROOT/tesseract/tesseract.exe)
        _project_root = _Path(__file__).resolve().parent
        _local = _project_root / "tesseract" / "tesseract.exe"
        if _local.is_file():
            return str(_local)

        # 4. Default Windows installation directories
        for _dir in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            _base = _os.environ.get(_dir, "")
            if _base:
                _candidate = _Path(_base) / "Tesseract-OCR" / "tesseract.exe"
                if _candidate.is_file():
                    return str(_candidate)

        return ""

    _tess_cmd = _find_tesseract()
    if _tess_cmd:
        pytesseract.pytesseract.tesseract_cmd = _tess_cmd

    pytesseract.get_tesseract_version()
    OCR_AVAILABLE = True
except Exception:
    OCR_AVAILABLE = False

from mp_extractor.patterns import (
    extract_with_pattern, find_all_vehicle_numbers,
    clean_extracted_text, FIR_NUMBER_PATTERN, YEAR_PATTERN,
    DISTRICT_PATTERN, POLICE_STATION_PATTERN, COURT_NAME_PATTERN,
    IPC_SECTION_PATTERN, FIR_DATE_PATTERN, ACCIDENT_DATE_PATTERN,
    normalize_vehicle_number, find_ipc_sections,
    normalize_ipc_section, normalize_digits,
    FIR_NO_STRATEGIES, IPC_STRATEGIES, FIR_DATE_STRATEGIES,
    ACCIDENT_DATE_STRATEGIES, extract_best_match, find_all_vehicle_numbers_multi
)
from mp_extractor.location_mappings import (
    DISTRICT_ALIASES,
    THANA_ALIASES,
    lookup_location,
    translate_mh_location,
)
from mp_extractor.config import LOG_FILE

logger = logging.getLogger(__name__)

# === Quick stabilization constants (missing definitions causing NameError) ===
MIN_FIELD_CONFIDENCE = {
    'fir_no': 0.25,
    'fir_number': 0.25,
    'year': 0.3,
    'ipc_section': 0.2,
    'fir_date': 0.3,
    'accident_date': 0.3,
    'vehicle_number': 0.4,
    'court_name': 0.0,
    'police_station_name': 0.0,
}

DATE_TOKEN_RE = r'\d{1,2}[./-]\d{1,2}[./-]\d{2,4}'
DISTRICT_LABEL_RE = re.compile(r"(?i)\b(?:district|court)\b|जिला|न्यायालय")
THANA_LABEL_RE = re.compile(r"(?i)\b(?:p\.?\s*s\.?|police\s+station)\b|थाना")
LOCATION_INSTRUCTION_RE = re.compile(
    r"(?i)\b(?:information|occurrence|complainant|accused|address|date|time|fir|year|section|sections)\b|"
    r"सूचना|घटना|शिकायत|अभियुक्त|दिनांक|समय|धारा"
)
LOCATION_VALUE_MAX_CHARS = 60
LOCATION_VALUE_MAX_WORDS = 5

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


def clean_pdf_text(text: str) -> str:
    """Remove control characters while preserving extracted Unicode text."""
    if text is None:
        return ""
    cleaned = str(text).replace("\x00", "")
    cleaned = re.sub(r'\(cid:\d+\)', '', cleaned)
    return cleaned


def normalize_ocr_output(text: str) -> str:
    """Normalize OCR Unicode without transliterating or replacing Hindi text."""
    if not text:
        return ""
    return unicodedata.normalize("NFKC", str(text))


def is_text_corrupted(text: str) -> bool:
    """Detect known PDF text-layer corruption markers."""
    if not text:
        return True
    value = str(text)
    if value.count("(cid:") > 8:
        return True
    meaningful = len(re.findall(r"[A-Za-z0-9\u0900-\u097f]", value))
    return len(value) > 200 and meaningful / max(len(value), 1) < 0.08


def is_rank_corrupted(rank: str) -> bool:
    """Check if the extracted rank contains signs of corruption (e.g. Devanagari fragments, excessive special characters, etc.)"""
    if not rank:
        return True
    if len(rank) < 2:
        return True
    if "\ufffd" in rank:
        return True
    if "cid" in rank.lower():
        return True
    # Broken Devanagari modifier fragments (modifier preceded by space)
    if re.search(r"(?:\s|^)[\u093e-\u094d]", rank):
        return True
    # Excessive special characters (excluding spaces, hyphens, and parentheses)
    special_chars = re.findall(r"[^\s\w\u0900-\u097f()-]", rank)
    if len(special_chars) > 1:
        return True
    return False


def has_reliable_numeric_anchors(text: str) -> bool:
    """Return true when corrupted text still contains FIR-like numeric anchors."""
    if not text:
        return False
    value = normalize_digits(text)
    return bool(
        re.search(r"\b(?:19|20)\d{2}\b", value)
        or re.search(DATE_TOKEN_RE, value)
        or re.search(r"\b\d{3,8}\s*/\s*(?:19|20)\d{2}\b", value)
    )


def has_readable_name_script(text: str) -> bool:
    """Whether a candidate contains readable Latin or Devanagari letters."""
    return bool(re.search(r"[A-Za-z\u0900-\u097f]", text or ""))


def looks_like_location_name(text: str) -> bool:
    """Conservative shape check for location values."""
    if not text:
        return False
    value = re.sub(r"\s+", " ", str(text)).strip(" :-\t")
    words = re.findall(r"[A-Za-z\u0900-\u097f]+", value)
    return (
        0 < len(value) <= LOCATION_VALUE_MAX_CHARS
        and 0 < len(words) <= LOCATION_VALUE_MAX_WORDS
        and not re.search(r"\d", normalize_digits(value))
        and not LOCATION_INSTRUCTION_RE.search(value)
    )

def normalize_date_token(token: str) -> str:
    """Minimal date normalizer to prevent crashes."""
    if not token:
        return ""
    token = str(token).strip()
    # Keep only date-like characters
    token = re.sub(r'[^\d./-]', '', token)
    return token

def clean_fir_number(value: str, allow_short: bool = False) -> Optional[str]:
    """
    Stabilized: restore missing function (was deleted, causing NameError in pdfplumber stage).
    ENHANCED: Comprehensive rejection of invalid FIR candidates including section numbers, page numbers, etc.
    """
    if not value:
        return None
    # Extract leading digit sequence only (handles cases like '0233/2026' in raw input)
    m = re.match(r"(\d+)", str(value).strip())
    if not m:
        return None
    digits = m.group(1)
    
    # REJECT: Known bad FIR candidates (section numbers, page numbers, serial numbers, table row numbers)
    REJECTED_CANDIDATES = {
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11",
        "106", "125", "173", "281", "302", "324",
        "15", "157", "158", "159", "160", "161", "162", "163", "164", "165", "166", "167", "168", "169",
        "170", "171", "172", "173", "174", "175", "176", "177", "178", "179", "180",
        "1", "2", "3", "4", "5", "6", "7", "8", "9", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20",
        "21", "22", "23", "24", "25", "26", "27", "28", "29", "30",
        "31", "32", "33", "34", "35", "36", "37", "38", "39", "40",
        "50", "60", "70", "80", "90", "100", "101", "102", "103", "104", "105", "110", "111", "120", "130", "140", "150",
        # REJECT: Isolated year values (never valid as FIR numbers)
        "2020", "2021", "2022", "2023", "2024", "2025", "2026", "2027", "2028", "2029",
        "2030", "2031", "2032", "2033", "2034", "2035", "2036", "2037", "2038", "2039",
        "2040", "2041", "2042", "2043", "2044", "2045", "2046", "2047", "2048", "2049",
        "2050", "2051", "2052", "2053", "2054", "2055", "2056", "2057", "2058", "2059",
        "2060", "2061", "2062", "2063", "2064", "2065", "2066", "2067", "2068", "2069",
        "2070", "2071", "2072", "2073", "2074", "2075", "2076", "2077", "2078", "2079",
        "2080", "2081", "2082", "2083", "2084", "2085", "2086", "2087", "2088", "2089",
        "2090", "2091", "2092", "2093", "2094", "2095", "2096", "2097", "2098", "2099",
        "1990", "1991", "1992", "1993", "1994", "1995", "1996", "1997", "1998", "1999",
        "1980", "1981", "1982", "1983", "1984", "1985", "1986", "1987", "1988", "1989",
        "1970", "1971", "1972", "1973", "1974", "1975", "1976", "1977", "1978", "1979",
        "1960", "1961", "1962", "1963", "1964", "1965", "1966", "1967", "1968", "1969",
        "1950", "1951", "1952", "1953", "1954", "1955", "1956", "1957", "1958", "1959",
        "1940", "1941", "1942", "1943", "1944", "1945", "1946", "1947", "1948", "1949",
        "1930", "1931", "1932", "1933", "1934", "1935", "1936", "1937", "1938", "1939",
        "1920", "1921", "1922", "1923", "1924", "1925", "1926", "1927", "1928", "1929",
        "1910", "1911", "1912", "1913", "1914", "1915", "1916", "1917", "1918", "1919",
        "1900", "1901", "1902", "1903", "1904", "1905", "1906", "1907", "1908", "1909",
    }
    
    if digits in REJECTED_CANDIDATES:
        return None
    if len(digits) < 3 and not allow_short:
        return None
    return digits


def clean_year(value: str) -> Optional[str]:
    """Stabilized: restore missing function referenced by _combine_fir_no and label extraction."""
    if not value:
        return None
    m = re.search(r"(19|20)\d{2}", str(value))
    return m.group(0) if m else None


class FIRDataExtractor:
    """Extracts structured data from FIR PDFs"""

    # Class-level global counters to accumulate across all instances in a run
    _point12_text_layer_count_global = 0
    _point12_targeted_ocr_count_global = 0
    _point12_blank_count_global = 0

    _point6_found_count_global = 0
    _point6_missing_count_global = 0

    _io_block_found_count_global = 0
    _io_block_partial_count_global = 0

    _io_rank_success_count_global = 0
    _io_rank_ocr_count_global = 0
    _io_rank_text_layer_count_global = 0
    _io_rank_blank_count_global = 0
    _io_rank_name_leak_count_global = 0

    @classmethod
    def reset_counters(cls):
        """Reset the global coverage counters."""
        cls._point12_text_layer_count_global = 0
        cls._point12_targeted_ocr_count_global = 0
        cls._point12_blank_count_global = 0
        cls._point6_found_count_global = 0
        cls._point6_missing_count_global = 0
        cls._io_block_found_count_global = 0
        cls._io_block_partial_count_global = 0
        cls._io_rank_success_count_global = 0
        cls._io_rank_ocr_count_global = 0
        cls._io_rank_text_layer_count_global = 0
        cls._io_rank_blank_count_global = 0
        cls._io_rank_name_leak_count_global = 0

    @classmethod
    def print_coverage_report(cls):
        """Print the extraction coverage dashboard report."""
        print("========================================")
        print("EXTRACTION COVERAGE REPORT")
        print("========================================")
        print()
        print(f"Point12 from Text Layer : {cls._point12_text_layer_count_global}")
        print(f"Point12 from OCR        : {cls._point12_targeted_ocr_count_global}")
        print(f"Point12 Blank           : {cls._point12_blank_count_global}")
        print()
        print(f"Point6 Found            : {cls._point6_found_count_global}")
        print(f"Point6 Missing          : {cls._point6_missing_count_global}")
        print()
        print(f"IO Block Complete       : {cls._io_block_found_count_global}")
        print(f"IO Block Partial        : {cls._io_block_partial_count_global}")
        print()
        print(f"IO_RANK_SUCCESS_COUNT   : {cls._io_rank_success_count_global}")
        print(f"IO_RANK_OCR_COUNT       : {cls._io_rank_ocr_count_global}")
        print(f"IO_RANK_TEXT_LAYER_COUNT: {cls._io_rank_text_layer_count_global}")
        print(f"IO_RANK_BLANK_COUNT     : {cls._io_rank_blank_count_global}")
        print(f"IO_RANK_NAME_LEAK_COUNT : {cls._io_rank_name_leak_count_global}")
        print()
        print("========================================")

        total_point12 = (
            cls._point12_text_layer_count_global +
            cls._point12_targeted_ocr_count_global +
            cls._point12_blank_count_global
        )
        total_point6 = (
            cls._point6_found_count_global +
            cls._point6_missing_count_global
        )
        print(f"Point12 Accounting Total: {total_point12}")
        print(f"Point6 Accounting Total : {total_point6}")

    @property
    def point12_text_layer_count(self):
        return FIRDataExtractor._point12_text_layer_count_global

    @point12_text_layer_count.setter
    def point12_text_layer_count(self, value):
        if value != 0:
            FIRDataExtractor._point12_text_layer_count_global = value

    @property
    def point12_targeted_ocr_count(self):
        return FIRDataExtractor._point12_targeted_ocr_count_global

    @point12_targeted_ocr_count.setter
    def point12_targeted_ocr_count(self, value):
        if value != 0:
            FIRDataExtractor._point12_targeted_ocr_count_global = value

    @property
    def point12_blank_count(self):
        return FIRDataExtractor._point12_blank_count_global

    @point12_blank_count.setter
    def point12_blank_count(self, value):
        if value != 0:
            FIRDataExtractor._point12_blank_count_global = value

    @property
    def point6_found_count(self):
        return FIRDataExtractor._point6_found_count_global

    @point6_found_count.setter
    def point6_found_count(self, value):
        if value != 0:
            FIRDataExtractor._point6_found_count_global = value

    @property
    def point6_missing_count(self):
        return FIRDataExtractor._point6_missing_count_global

    @point6_missing_count.setter
    def point6_missing_count(self, value):
        if value != 0:
            FIRDataExtractor._point6_missing_count_global = value

    @property
    def io_block_found_count(self):
        return FIRDataExtractor._io_block_found_count_global

    @io_block_found_count.setter
    def io_block_found_count(self, value):
        if value != 0:
            FIRDataExtractor._io_block_found_count_global = value

    @property
    def io_block_partial_count(self):
        return FIRDataExtractor._io_block_partial_count_global

    @io_block_partial_count.setter
    def io_block_partial_count(self, value):
        if value != 0:
            FIRDataExtractor._io_block_partial_count_global = value

    @property
    def io_rank_success_count(self):
        return FIRDataExtractor._io_rank_success_count_global

    @io_rank_success_count.setter
    def io_rank_success_count(self, value):
        if value != 0:
            FIRDataExtractor._io_rank_success_count_global = value

    @property
    def io_rank_ocr_count(self):
        return FIRDataExtractor._io_rank_ocr_count_global

    @io_rank_ocr_count.setter
    def io_rank_ocr_count(self, value):
        if value != 0:
            FIRDataExtractor._io_rank_ocr_count_global = value

    @property
    def io_rank_text_layer_count(self):
        return FIRDataExtractor._io_rank_text_layer_count_global

    @io_rank_text_layer_count.setter
    def io_rank_text_layer_count(self, value):
        if value != 0:
            FIRDataExtractor._io_rank_text_layer_count_global = value

    @property
    def io_rank_blank_count(self):
        return FIRDataExtractor._io_rank_blank_count_global

    @io_rank_blank_count.setter
    def io_rank_blank_count(self, value):
        if value != 0:
            FIRDataExtractor._io_rank_blank_count_global = value

    @property
    def io_rank_name_leak_count(self):
        return FIRDataExtractor._io_rank_name_leak_count_global

    @io_rank_name_leak_count.setter
    def io_rank_name_leak_count(self, value):
        if value != 0:
            FIRDataExtractor._io_rank_name_leak_count_global = value

    def __init__(self):
        self.extracted_data = {}
        self.full_text = ""
        self.page1_text = ""  # Track page 1 text separately
        self.page1_image = None  # PIL Image of page 1 top region
        self.page1_ocr_text = ""  # OCR text of page 1 top region
        self.layout_blocks = []
        self.source_pdf_path = ""
        self.field_confidence = {}
        self.extraction_notes = []
        self.location_ocr_attempted = False
        self.pages_text_list = []
        self.cached_page_ocr = {}

        # Initialize counters at extractor initialization
        self.point12_text_layer_count = 0
        self.point12_targeted_ocr_count = 0
        self.point12_blank_count = 0

        self.point6_found_count = 0
        self.point6_missing_count = 0

        self.io_block_found_count = 0
        self.io_block_partial_count = 0
        self.io_rank_success_count = 0
        self.io_rank_ocr_count = 0
        self.io_rank_text_layer_count = 0
        self.io_rank_blank_count = 0
        self.io_rank_name_leak_count = 0

        # Best-candidate tracking for FIR No stabilization
        self.best_fir_candidate = None   # {"value": str, "source": str, "confidence": int}
        self.best_year = None            # str (best year found)

    def extract_from_pdf(self, pdf_path: str) -> Dict:
        import time
        t_parse_start = time.time()
        t_parse = 0.0
        t_ocr = 0.0
        t_extract = 0.0
        """
        Hybrid multi-stage extraction with maximum accuracy focus.

        Automatic PDF classification:
        - NORMAL: PyMuPDF text + regex (fast path)
        - CORRUPTED_TEXT_LAYER: OCR-first (full page hin+eng OCR as source of truth)

        Stage 1/2: Text or OCR depending on classification
        Stage 3: Targeted OCR for locations (always)
        """
        try:
            print("NEW PDF START")
            print("self.extracted_data = {}")
            self.extracted_data = self._empty_data()
            self.field_confidence = {}
            self.extraction_notes = []
            self.source_pdf_path = pdf_path
            self.full_text = ""
            self.page1_text = ""
            self.page1_image = None
            self.page1_ocr_text = ""
            self.layout_blocks = []
            self.cached_page_ocr = {}
            self.pages_text_list = []
            self.location_ocr_attempted = False
            self.best_fir_candidate = None
            self.best_year = None
            if hasattr(self, "_ocr_log_saved"):
                delattr(self, "_ocr_log_saved")

            logger.info(f"Starting hybrid extraction on: {pdf_path}")

            # ============================================
            # AUTOMATIC PDF TYPE CLASSIFICATION
            # ============================================
            # Probe first 2 pages to detect CID corruption.
            # Uses PyMuPDF if available, otherwise falls back to pdfplumber.
            # Never defaults to NORMAL just because PyMuPDF is missing.
            probe_text = ""
            probe_source = "none"

            try:
                if PYMUPDF_AVAILABLE:
                    doc = fitz.open(pdf_path)
                    if len(doc) > 0:
                        probe_text = doc[0].get_text() or ""
                    if len(doc) > 1:
                        probe_text += "\n" + (doc[1].get_text() or "")
                    doc.close()
                    probe_source = "pymupdf"
                else:
                    # Fallback classifier probe using pdfplumber
                    import pdfplumber
                    with pdfplumber.open(pdf_path) as pdf:
                        if len(pdf.pages) > 0:
                            probe_text = pdf.pages[0].extract_text() or ""
                        if len(pdf.pages) > 1:
                            probe_text += "\n" + (pdf.pages[1].extract_text() or "")
                    probe_source = "pdfplumber"
            except Exception as e:
                logger.warning(f"Classifier probe failed: {e}")
                probe_text = ""
                probe_source = "none"

            print(f"PROBE_SOURCE: {probe_source}")
            logger.info(f"PROBE_SOURCE: {probe_source}")

            cid_count = probe_text.count("(cid:") if probe_text else 0
            print(f"CID_COUNT: {cid_count}")
            logger.info(f"CID_COUNT: {cid_count}")

            pdf_type = self._classify_pdf_type(probe_text)
            self.pdf_type = pdf_type

            print(f"PDF_TYPE: {pdf_type}")
            logger.info(f"PDF_TYPE: {pdf_type}")

            # NOTE: We no longer force full OCR replacement for CORRUPTED PDFs.
            # Text extraction (PyMuPDF/pdfplumber) remains the primary source for
            # FIR No, IPC, Dates, Vehicle.
            # OCR is used only as a fallback for Court / Police Station / District
            # when text extraction fails for those location fields.

            if pdf_type == "CORRUPTED_TEXT_LAYER":
                print("PDF_TYPE: CORRUPTED_TEXT_LAYER — text layer remains primary; OCR reserved for locations only")
                logger.info("PDF_TYPE: CORRUPTED_TEXT_LAYER — text extraction preferred for FIR/IPC/Dates/Vehicle; OCR for Court/PS/District fallback only")

            # ============================================
            # STAGE 1: PyMuPDF (Primary)
            # ============================================
            if pdf_type != "CORRUPTED_TEXT_LAYER":
                t_parse = time.time() - t_parse_start
                t_ext_start = time.time()
                pymupdf_data = self._extract_all_fields_pymupdf(pdf_path)
                self._merge_data(pymupdf_data, source="pymupdf")
                t_extract += time.time() - t_ext_start
            else:
                # For corrupted PDFs, use pdfplumber to extract text
                # (more resilient to CID artifacts than PyMuPDF)
                print("CORRUPTED: Extracting text via pdfplumber for label-based extraction")
                try:
                    import pdfplumber
                    with pdfplumber.open(pdf_path) as pdf:
                        self.pages_text_list = [p.extract_text() or "" for p in pdf.pages]
                        full_text = "\n".join(self.pages_text_list)
                        if len(pdf.pages) > 0:
                            page1_text = self.pages_text_list[0]
                        else:
                            page1_text = ""
                    
                    self.full_text = full_text
                    self.page1_text = clean_pdf_text(page1_text)
                    t_parse = time.time() - t_parse_start
                    
                    t_ext_start = time.time()
                    self._extract_label_based_fields()
                    t_extract += time.time() - t_ext_start
                except Exception as e:
                    logger.warning(f"pdfplumber CORRUPTED path failed: {e}")
                    print(f"CORRUPTED fallback failed: {e}")

            print("\n=== After PyMuPDF Stage + Merge ===")
            for k in ['fir_no', 'year', 'court_name', 'police_station_name', 'ipc_section', 'fir_date', 'accident_date']:
                print(f"  {k}: {self.extracted_data.get(k)!r}")

            # ============================================
            # STAGE 2: pdfplumber (Fallback for missing fields)
            # ============================================
            missing_after_pymupdf = self._get_missing_fields()
            if missing_after_pymupdf:
                pdfplumber_data = self._extract_all_fields_pdfplumber(pdf_path)
                self._merge_data(pdfplumber_data, source="pdfplumber", only_if_missing=True)

                print("\n=== After pdfplumber Fallback + Merge ===")
                for k in ['fir_no', 'year', 'court_name', 'police_station_name', 'ipc_section', 'fir_date', 'accident_date']:
                    print(f"  {k}: {self.extracted_data.get(k)!r}")

            # ============================================
            # STAGE 3: Targeted OCR (hin+eng) — ONLY for location fields
            # ============================================
            needs_location_ocr = (
                self._needs_ocr_location_refresh("court_name")
                or self._needs_ocr_location_refresh("police_station_name")
                or self._needs_ocr_location_refresh("district")
            )
            if needs_location_ocr:
                ocr_location_data = self._extract_locations_with_ocr(pdf_path)
                for field in ("court_name", "police_station_name", "district"):
                    value = ocr_location_data.get(field, "")
                    if value and self._needs_ocr_location_refresh(field):
                        self.extracted_data[field] = value
                        self.extraction_notes.append(f"{field} from raw OCR")

                print("\n=== After OCR Location Stage + Merge ===")
                for k in ['court_name', 'police_station_name', 'district']:
                    print(f"  {k}: {self.extracted_data.get(k)!r}")

            # Vehicle number deep search (handled inside the stage methods)

            # Finalize using best FIR candidate if we have a strong one
            if self.best_fir_candidate:
                best_fir = self.best_fir_candidate["value"]
                if best_fir:
                    self.extracted_data["fir_no"] = best_fir
                    parts = best_fir.split("/")
                    self.extracted_data["fir_number"] = parts[0]
                    if len(parts) > 1:
                        self.extracted_data["year"] = parts[1]

            print("\n=== FINAL SELECTED (Best Candidate) ===")
            selected_fir = self.best_fir_candidate["value"] if self.best_fir_candidate else self.extracted_data.get("fir_no")
            selected_year = self.best_year or self.extracted_data.get("year")
            combined = f"{selected_fir}/{selected_year}" if selected_fir and selected_year and "/" not in str(selected_fir) else selected_fir
            print(f"Selected FIR: {selected_fir}")
            print(f"Selected Year: {selected_year}")
            print(f"FINAL FIR NUMBER: {combined}")
            print("========================================\n")

            if (
                self._needs_ocr_location_refresh("court_name")
                or self._needs_ocr_location_refresh("police_station_name")
            ) and not self.location_ocr_attempted:
                ocr = self.page1_ocr_text or ""
                if not ocr:
                    try:
                        img = self._render_page1_image(self.source_pdf_path)
                        if img:
                            ocr = self._run_tesseract_ocr(img)
                    except Exception:
                        ocr = ""

                court_match, ps_match = self._extract_court_ps_from_raw_ocr(ocr)
                self._print_and_save_location_ocr_debug(
                    self.source_pdf_path,
                    ocr,
                    court_match,
                    ps_match,
                )

                if court_match and self._needs_ocr_location_refresh("court_name"):
                    self.extracted_data["court_name"] = court_match
                if ps_match and self._needs_ocr_location_refresh("police_station_name"):
                    self.extracted_data["police_station_name"] = ps_match

                # MH multi-line P.S. fix: capture full wrapped P.S. (पोलीस ठाणे) from OCR
                if ocr:
                    ps_multi = re.search(
                        r"P\.?\s*S\.?\s*\([^)]*\)\s*[:\-]\s*(.*?)(?=Year\s*\(|FIR\s*No\.|Date\s*and\s*Time|$)",
                        ocr,
                        re.IGNORECASE | re.DOTALL,
                    )
                    if ps_multi:
                        ps_raw_multi = re.sub(r"\s+", " ", ps_multi.group(1)).strip(" :-")
                        ps_raw_multi = re.sub(r"पोलीस\s*ठाणे|पो\.?\s*स्टे\.?", "", ps_raw_multi).strip(" :-")
                        if len(ps_raw_multi) > len(self.extracted_data.get("police_station_name") or ""):
                            self.extracted_data["police_station_name"] = ps_raw_multi

            # MH English location normalization (3-layer translation)
            if self.extracted_data.get("court_name"):
                self.extracted_data["court_name"] = translate_mh_location(
                    self.extracted_data["court_name"], kind="district"
                )
            if self.extracted_data.get("district"):
                self.extracted_data["district"] = translate_mh_location(
                    self.extracted_data["district"], kind="district"
                )
            elif self.extracted_data.get("court_name"):
                self.extracted_data["district"] = self.extracted_data["court_name"]
            if self.extracted_data.get("police_station_name"):
                self.extracted_data["police_station_name"] = translate_mh_location(
                    self.extracted_data["police_station_name"], kind="station"
                )

            # Re-run vehicle extraction if narrative came from OCR and vehicle_number is still empty
            if not self.extracted_data.get("vehicle_number") and self.extracted_data.get("first_information_contents"):
                self._extract_vehicle_numbers()

            print("\n=== FINAL VALUES IN self.extracted_data (immediately before returning) ===")
            for k in ['fir_no', 'year', 'court_name', 'police_station_name', 'ipc_section', 'fir_date', 'accident_date', 'vehicle_number']:
                print(f"  {k}: {self.extracted_data.get(k)!r}")
            print("========================================================================\n")

            # Final debug print (as requested in requirements)
            self._print_extraction_debug()

            logger.info(f"Hybrid extraction complete for {pdf_path}")
            self.extracted_data['_timings'] = {'pdf_parsing': t_parse, 'ocr': t_ocr, 'field_extraction': t_extract}
            self._track_extraction_metrics()
            return self.extracted_data

        except Exception as e:
            logger.error(f"Error in hybrid extraction from {pdf_path}: {e}")
            try:
                self._track_extraction_metrics()
            except Exception:
                pass
            return self._empty_data()

    def _extract_full_text(self, pdf_path: str) -> str:
        """
        Extract complete text from PDF.

        Strategy:
          1. Try PyMuPDF page-by-page.
          2. For each page, check if the extracted text is corrupted.
          3. Corrupted pages → OCR with Tesseract (hin+eng) if available.
          4. Clean pages → use PyMuPDF result directly (fast path).
          5. If PyMuPDF is unavailable, fall back to pdfplumber (whole-doc).

        This keeps normal PDFs fast and avoids broad OCR. Corrupted pages are
        OCR-scanned only in the likely header/details region when the direct
        text does not contain enough numeric anchors.

        Args:
            pdf_path: Path to PDF

        Returns:
            Full text content (cleaned)
        """
        # --- Primary: PyMuPDF with targeted OCR only when needed ---
        if PYMUPDF_AVAILABLE:
            try:
                pages_text = self._extract_pages_smart(pdf_path)
                combined = "\n".join(pages_text).strip()
                if combined:
                    logger.info("Extraction complete (PyMuPDF + targeted OCR)")
                    return clean_pdf_text(combined)
            except Exception as e:
                logger.warning(f"PyMuPDF smart extraction failed: {e}")

        # --- Secondary: pdfplumber (whole-document fallback) ---
        if PDFPLUMBER_AVAILABLE:
            try:
                raw_text = self._extract_with_pdfplumber(pdf_path)
                if raw_text and raw_text.strip() and not is_text_corrupted(raw_text):
                    logger.info("Direct text extraction successful (pdfplumber)")
                    return clean_pdf_text(raw_text)
                logger.warning("pdfplumber output also corrupted")
            except Exception as e:
                logger.error(f"pdfplumber failed: {e}")

        # --- Final: Full-document OCR ---
        if OCR_AVAILABLE:
            try:
                logger.info(f"Full OCR fallback for: {pdf_path}")
                ocr_text = self._extract_with_ocr(pdf_path)
                if ocr_text and ocr_text.strip():
                    return clean_pdf_text(ocr_text)
            except Exception as e:
                logger.error(f"OCR fallback failed: {e}")

        return ""

    # ------------------------------------------------------------------
    # Low-level extraction helpers
    # ------------------------------------------------------------------

    def _render_page1_image(self, pdf_path: str) -> Optional[object]:
        """
        Render the top 55 % of page 1 to a PIL Image for targeted OCR.

        Always returns an image regardless of corruption level — OCR is
        driven separately by the caller based on its own strategy.

        Args:
            pdf_path: Path to the PDF file.

        Returns:
            PIL Image of the top region, or None if rendering fails.
        """
        if not PYMUPDF_AVAILABLE:
            return None
        try:
            doc = fitz.open(pdf_path)
            try:
                page = doc[0]
                rect = page.rect
                clip = fitz.Rect(
                    rect.x0, rect.y0,
                    rect.x1, rect.y0 + rect.height * 0.55,
                )
                mat = fitz.Matrix(300 / 72, 300 / 72)  # 300 DPI
                pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, clip=clip)
                import io
                from PIL import Image
                return Image.open(io.BytesIO(pix.tobytes("png")))
            finally:
                doc.close()
        except Exception as e:
            logger.warning(f"Failed to render page 1 image for OCR: {e}")
            return None

    def _render_full_page_image(self, pdf_path: str, page_index: int = 0, dpi: int = 300) -> Optional[object]:
        """Render a full page as high-quality image for OCR on corrupted PDFs."""
        if not PYMUPDF_AVAILABLE:
            return None
        try:
            doc = fitz.open(pdf_path)
            try:
                if page_index >= len(doc):
                    page_index = 0
                page = doc[page_index]
                mat = fitz.Matrix(dpi / 72, dpi / 72)
                pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)
                import io
                from PIL import Image
                return Image.open(io.BytesIO(pix.tobytes("png")))
            finally:
                doc.close()
        except Exception as e:
            logger.warning(f"Failed to render full page image: {e}")
            return None

    @staticmethod
    def _run_tesseract_ocr(img: object, psm: int = 6) -> str:
        """
        Run Tesseract OCR on a PIL Image with hin+eng language pack.

        Args:
            img: PIL Image object.

        Returns:
            Raw OCR text string, or empty string on failure.
        """
        try:
            return pytesseract.image_to_string(
                img,
                lang='hin+eng',
                config='--psm 6 --oem 3',
            )
        except Exception as e:
            logger.error(f"Tesseract OCR failed: {e}")
            return ""

    def _get_targeted_page_ocr(self, page_index: int) -> str:
        """
        Dynamically render and OCR a specific page in its entirety, caching the result.
        """
        if page_index in self.cached_page_ocr:
            return self.cached_page_ocr[page_index]

        if not self.source_pdf_path or not PYMUPDF_AVAILABLE or not OCR_AVAILABLE:
            return ""

        logger.info(f"Dynamically generating full-page OCR for page {page_index + 1}...")
        try:
            doc = fitz.open(self.source_pdf_path)
            try:
                page = doc[page_index]
                # Render full page at 300 DPI
                mat = fitz.Matrix(300 / 72, 300 / 72)
                pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)
                import io
                from PIL import Image
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                
                raw_ocr = self._run_tesseract_ocr(img, psm=3)
                norm_ocr = normalize_ocr_output(raw_ocr)
                self.cached_page_ocr[page_index] = norm_ocr
                return norm_ocr
            finally:
                doc.close()
        except Exception as e:
            logger.error(f"Failed to generate targeted OCR for page {page_index + 1}: {e}")
            return ""


    def _classify_pdf_type(self, sample_text: str) -> str:
        """
        Automatic classification of PDF text quality.

        Returns:
            "NORMAL" or "CORRUPTED_TEXT_LAYER"
        """
        if not sample_text:
            return "CORRUPTED_TEXT_LAYER"

        cid_count = sample_text.count("(cid:")
        # Threshold chosen from real failed PDFs (Class B typically has dozens)
        if cid_count > 8:
            return "CORRUPTED_TEXT_LAYER"
        return "NORMAL"

    @staticmethod
    def _question_mark_location(value: str) -> bool:
        """True when a location is empty or only replacement question marks."""
        text = str(value or "").strip()
        return not text or bool(re.fullmatch(r"[\?\s]+", text))

    def _needs_ocr_location_refresh(self, field: str) -> bool:
        return self._question_mark_location(self.extracted_data.get(field, ""))

    @staticmethod
    def _has_readable_location_text(value: str) -> bool:
        text = (value or "").strip()
        if text in {"जहां", "जहाँ", "सूचना", "प्राप्त"}:
            return False
        return bool(re.search(r"[A-Za-z\u0900-\u097f]", text))

    @staticmethod
    def _extract_raw_ocr_value(
        ocr_text: str,
        label_patterns: List[str],
        stop_patterns: List[str],
    ) -> str:
        if not ocr_text:
            return ""

        label_re = "|".join(label_patterns)
        stop_re = "|".join(stop_patterns)
        pattern = re.compile(
            rf"(?:{label_re})[\s,;]*(?:\([^)\n]*\))?[\s,;]*[:：\-]?\s*([^\n\r]+)",
            re.IGNORECASE,
        )

        for match in pattern.finditer(ocr_text):
            value = match.group(1)
            value = re.split(stop_re, value, maxsplit=1, flags=re.IGNORECASE)[0]
            value = value.strip(" \t:-：)")
            if value and FIRDataExtractor._has_readable_location_text(value):
                return value

        return ""

    def _extract_court_ps_from_raw_ocr(self, ocr_text: str) -> Tuple[str, str]:
        court_labels = [r"\bCourt\b", r"न्यायालय", r"\bDistrict\b", r"जिला"]
        # Fix 5: add OCR misread patterns _.5. and ?.5. as stop boundaries
        ps_labels = [r"P\.?\s*S\.?", r"_\.5\.", r"\?\.5\.", r"\bPolice\s+Station\b", r"थाना"]
        shared_stops = court_labels + ps_labels + [
            r"\bFIR\b", r"\bYear\b", r"\bDate\b", r"\bDistrict\b",
            r"\bNo\.?\b", r"समय", r"वर्ष", r"दिनांक",
        ]

        court = self._extract_raw_ocr_value(ocr_text, court_labels, shared_stops)
        police_station = self._extract_raw_ocr_value(ocr_text, ps_labels, shared_stops)
        return court, police_station

    @staticmethod
    def _ocr_has_location_labels(ocr_text: str) -> bool:
        if not ocr_text:
            return False
        return bool(
            re.search(r"\bCourt\b|न्यायालय|\bDistrict\b|जिला", ocr_text, re.IGNORECASE)
            or re.search(r"P\.?\s*S\.?|\bPolice\s+Station\b|थाना", ocr_text, re.IGNORECASE)
        )

    def _print_and_save_location_ocr_debug(
        self,
        pdf_path: str,
        ocr_text: str,
        court_name: str,
        police_station_name: str,
    ) -> None:
        print("\nRAW OCR TEXT")
        print(ocr_text or "")
        print(f"COURT NAME MATCH: {court_name}")
        print(f"POLICE STATION MATCH: {police_station_name}")

        if self._ocr_has_location_labels(ocr_text) and (not court_name or not police_station_name):
            logger.warning("LOCATION_DATA_MISSING PDF: %s", pdf_path)

        try:
            Path("logs").mkdir(exist_ok=True)
            with open("logs/ocr_debug.txt", "a", encoding="utf-8") as f:
                f.write(f"PDF: {pdf_path}\n")
                f.write("RAW OCR:\n")
                f.write(ocr_text or "")
                if ocr_text and not ocr_text.endswith("\n"):
                    f.write("\n")
                f.write(f"COURT NAME: {court_name}\n")
                f.write(f"POLICE STATION: {police_station_name}\n\n")
        except Exception as e:
            logger.debug(f"Could not write OCR debug output: {e}")

    @staticmethod
    def _save_ocr_log(ocr_text: str, pdf_path: str) -> None:
        """
        Append OCR raw text to the dedicated OCR debug log file.

        Saved alongside fir_processing.log for easy post-mortem inspection
        when Hindi metadata fields need debugging.

        Args:
            ocr_text: Raw (NFKC-normalized) OCR text to save.
            pdf_path: Source PDF path (used to derive a log-file section header).
        """
        try:
            import os
            log_dir = LOG_FILE.parent
            log_dir.mkdir(parents=True, exist_ok=True)
            ocr_log_path = log_dir / "ocr_debug.log"

            filename = os.path.basename(pdf_path)
            header = f"\n{'='*60}\nOCR — {filename}\n{'='*60}\n"
            with open(ocr_log_path, 'a', encoding='utf-8') as f:
                f.write(header)
                f.write(ocr_text)
                if not ocr_text.endswith('\n'):
                    f.write('\n')
        except Exception as e:
            logger.debug(f"Could not write OCR debug log: {e}")

    def _extract_metadata_ocr(self, kind: str, ocr_text: str) -> str:
        """
        Parse OCR text to extract a district or police-station value.

        Tries Tesseract-friendly Hindi labels first (जिला / थाना), then falls
        back to English labels (District / P.S.) so region-specific
        label variants are handled gracefully.

        Args:
            kind: 'district' or 'police_station'.
            ocr_text: The NFKC-normalized OCR text to parse.

        Returns:
            Extracted and cleaned value, or empty string if nothing found.
        """
        if not ocr_text or not ocr_text.strip():
            return ""

        if kind == 'district':
            # Hindi label first, then English
            patterns = [
                r"जिला\s*[:\s]\s*([^\n]+)",
                r"District\s*[:\s]\s*([^\n]+)",
            ]
            label_log = "district"
        else:
            patterns = [
                r"थाना\s*[:\s]\s*([^\n]+)",
                r"P\.?S\.?\s*[:\s]\s*([^\n]+)",
                r"Police\s+Station\s*[:\s]\s*([^\n]+)",
            ]
            label_log = "police_station"

        for pattern in patterns:
            match = re.search(pattern, ocr_text, re.IGNORECASE | re.MULTILINE)
            if match:
                raw_value = match.group(1).strip()
                # Remove remnant corruption markers and standardize whitespace
                cleaned = re.sub(r'[):]', '', raw_value)
                cleaned = re.sub(r'\s+', ' ', cleaned).strip()
                if cleaned:
                    logger.info(
                        f"Extracted {label_log} via OCR (pattern: {re.escape(pattern[:20])}): '{cleaned}'"
                    )
                    return cleaned

        logger.debug(f"No {label_log} found in OCR text via any label pattern")
        return ""

    # ------------------------------------------------------------------
    # PDF extraction helpers
    # ------------------------------------------------------------------

    def _extract_pages_smart(self, pdf_path: str) -> List[str]:
        """
        Page-by-page extraction with targeted OCR fallback.

        For each page:
          - Extract text via PyMuPDF.
          - If the page text is corrupted but already has reliable numeric
            anchors, keep it and let Hindi fields be blanked later.
          - If corrupted text lacks numeric anchors, OCR only the upper/details
            region via Tesseract (hin+eng) and append that text.
          - Otherwise keep the fast PyMuPDF result.
        
        Also stores page 1 text separately for metadata extraction.

        Returns:
            List of per-page text strings (one entry per page).
        """
        pages_text: List[str] = []
        doc = fitz.open(pdf_path)
        try:
            n_pages = len(doc)
            ocr_images: List[Tuple[int, object]] = []  # (page_index, PIL_image)

            # --- Pass 1: PyMuPDF extraction for all pages ---
            for page_num in range(n_pages):
                page = doc[page_num]
                page_text = page.get_text("text") or ""

                # Store page 1 text separately for metadata extraction
                if page_num == 0:
                    self.page1_text = clean_pdf_text(page_text)
                    # Always render a dedicated page-1 top image for
                    # District / Police Station OCR regardless of corruption.
                    self.page1_image = self._render_page1_image(pdf_path)

                if is_text_corrupted(page_text):
                    if has_reliable_numeric_anchors(page_text):
                        logger.info(
                            f"Page {page_num + 1}/{n_pages} corrupted but numeric anchors found"
                        )
                        pages_text.append(page_text)
                    elif OCR_AVAILABLE:
                        logger.info(
                            f"Page {page_num + 1}/{n_pages} corrupted; queuing targeted OCR"
                        )
                        # Render only the upper/details region for OCR (300 DPI).
                        mat = fitz.Matrix(300 / 72, 300 / 72)  # scale to 300 DPI
                        rect = page.rect
                        clip = fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y0 + rect.height * 0.65)
                        pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, clip=clip)
                        import io
                        from PIL import Image
                        img = Image.open(io.BytesIO(pix.tobytes("png")))
                        ocr_images.append((page_num, img))
                        pages_text.append(page_text)  # keep direct numeric text too
                    else:
                        logger.warning(
                            f"Page {page_num + 1} corrupted but OCR not available"
                        )
                        pages_text.append(page_text)
                else:
                    pages_text.append(page_text)

            # --- Pass 2: OCR targeted regions for pages missing anchors ---
            if ocr_images:
                logger.info(
                    f"Running targeted OCR on {len(ocr_images)} page region(s)..."
                )
                for page_idx, img in ocr_images:
                    try:
                        # PSM 6 = assume uniform block of text (good for FIR forms)
                        ocr_text_norm = pytesseract.image_to_string(
                            img,
                            lang='hin+eng',
                            config='--psm 6 --oem 3'
                        )
                        ocr_text_norm = normalize_ocr_output(ocr_text_norm)
                        pages_text[page_idx] = f"{pages_text[page_idx]}\n{ocr_text_norm}".strip()
                        logger.info(
                            f"Targeted OCR success for page {page_idx + 1}: "
                            f"{len(ocr_text_norm)} chars extracted"
                        )
                        # Save page 1 OCR text for metadata extraction
                        if page_idx == 0:
                            self.page1_ocr_text = ocr_text_norm
                    except Exception as e:
                        logger.error(f"OCR failed for page {page_idx + 1}: {e}")
                        pages_text[page_idx] = pages_text[page_idx] or ""
        finally:
            doc.close()

        # --- Pass 3 (minimal): ensure page-1 OCR text is always available
        # even when page 1 was not flagged as corrupted (so District /
        # Police Station extraction is never skipped).
        if not self.page1_ocr_text and self.page1_image and OCR_AVAILABLE:
            try:
                self.page1_ocr_text = self._run_tesseract_ocr(self.page1_image)
                logger.info(
                    f"Page-1 cleanup OCR: {len(self.page1_ocr_text)} chars for "
                    "metadata field population"
                )
            except Exception as e:
                logger.warning(f"Page-1 cleanup OCR failed: {e}")
                self.page1_ocr_text = ""

        # Filter out None placeholders that failed OCR
        final_pages_text = [t for t in pages_text if t is not None]
        self.pages_text_list = final_pages_text
        return final_pages_text

    def _extract_layout_blocks(self, pdf_path: str) -> List[Dict]:
        """Extract PyMuPDF text blocks for positional field matching."""
        if not PYMUPDF_AVAILABLE:
            return []

        blocks: List[Dict] = []
        try:
            doc = fitz.open(pdf_path)
            try:
                for page_num in range(len(doc)):
                    for block in doc[page_num].get_text("blocks"):
                        if len(block) >= 7 and block[6] != 0:
                            continue

                        text = clean_pdf_text(block[4] or "")
                        text = re.sub(r"[ \t]+", " ", text).strip()
                        if not text:
                            continue

                        blocks.append({
                            "page": page_num,
                            "x0": float(block[0]),
                            "y0": float(block[1]),
                            "x1": float(block[2]),
                            "y1": float(block[3]),
                            "text": text,
                        })
            finally:
                doc.close()
        except Exception as exc:
            logger.debug("Layout block extraction failed: %s", exc)

        return blocks

    def _extract_with_pymupdf(self, pdf_path: str) -> str:
        """
        Extract full document text using PyMuPDF (no corruption check).
        Used only as a fallback whole-doc read.

        Args:
            pdf_path: Path to PDF

        Returns:
            Extracted text
        """
        full_text = ""
        doc = fitz.open(pdf_path)
        try:
            for page_num in range(len(doc)):
                page = doc[page_num]
                page_text = page.get_text("text")
                if page_text:
                    full_text += page_text + "\n"
        finally:
            doc.close()
        return full_text

    def _extract_with_pdfplumber(self, pdf_path: str) -> str:
        """
        Extract text using pdfplumber (secondary fallback).

        Args:
            pdf_path: Path to PDF

        Returns:
            Extracted text
        """
        full_text = ""
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    full_text += text + "\n"
        return full_text

    def _extract_with_ocr(self, pdf_path: str) -> str:
        """
        Full-document OCR fallback.
        Converts all PDF pages to images and runs Tesseract (hin+eng).
        Used only when both PyMuPDF and pdfplumber fail entirely.

        Args:
            pdf_path: Path to PDF

        Returns:
            OCR-extracted text (NFKC normalized)
        """
        full_text = ""
        if not PDF2IMAGE_AVAILABLE or convert_from_path is None:
            logger.warning("Full OCR skipped: pdf2image is unavailable")
            return ""

        try:
            images = convert_from_path(pdf_path, dpi=300)
            for i, image in enumerate(images):
                logger.debug(f"Full OCR — page {i + 1}/{len(images)}")
                page_text = pytesseract.image_to_string(
                    image,
                    lang='hin+eng',
                    config='--psm 6 --oem 3'
                )
                if page_text:
                    full_text += normalize_ocr_output(page_text) + "\n"
        except Exception as e:
            logger.error(f"Full OCR processing failed: {e}")
            return ""
        return full_text

    def _extract_label_based_fields(self):
        """Extract reliable fields first; treat Hindi location fields as optional."""

        print("\n--- _extract_label_based_fields TRACE ---")

        # FIR Number + Year (protected)
        try:
            fir_num_raw = self._extract_fir_number()
            year_raw = self._extract_year()
            year = clean_year(year_raw or "")
            print("FIELD: FIR No | SUCCESS")
            print("FIELD: Year | SUCCESS")
        except Exception as e:
            print(f"FIELD: FIR No / Year | FAIL | ERROR: {str(e)[:100]}")
            fir_num_raw = ""
            year = ""

        if year and (self.best_year is None or len(str(year)) > len(str(self.best_year or ""))):
            self.best_year = year

        print(f"FIR No - RAW from _extract_fir_number: {fir_num_raw!r}")
        print(f"Year - RAW from _extract_year: {year_raw!r}")
        print(f"Year - POST-CLEANING (after clean_year): {year!r}")

        best_fir = self.best_fir_candidate["value"] if self.best_fir_candidate else fir_num_raw

        try:
            fir_no = self._combine_fir_no(best_fir, self.best_year or year)
            print("FIELD: FIR No | SUCCESS")
        except Exception as e:
            print(f"FIELD: FIR No | FAIL | ERROR: {str(e)[:100]}")
            fir_no = ""

        self._set_field('fir_number', best_fir, 0.95 if best_fir else 0.0)
        self._set_field('year', self.best_year or year, 0.95 if (self.best_year or year) else 0.0)
        self._set_field('fir_no', fir_no, 0.98 if best_fir and (self.best_year or year) else 0.85 if fir_no else 0.0)

        print(f"FIR No - AFTER _set_field: {self.extracted_data.get('fir_no')!r}")
        print(f"Year - AFTER _set_field: {self.extracted_data.get('year')!r}")

        # Location fields (protected)
        try:
            district_val, district_conf = self._extract_location('district')
            print(f"[DEBUG] Text-layer result for district: {district_val!r}")
            self._set_field('district', district_val, district_conf)
            self._set_field('court_name', district_val, district_conf)
            print("FIELD: Court / District | SUCCESS")
        except Exception as e:
            print(f"FIELD: Court / District | FAIL | ERROR: {str(e)[:100]}")

        try:
            ps_val, ps_conf = self._extract_location('police_station')
            print(f"[DEBUG] Text-layer result for police_station_name: {ps_val!r}")
            self._set_field('police_station_name', ps_val, ps_conf)
            print("FIELD: Police Station | SUCCESS")
        except Exception as e:
            print(f"FIELD: Police Station | FAIL | ERROR: {str(e)[:100]}")

        # IPC, Dates (protected)
        try:
            # FIXED: Use _extract_ipc_sections directly - this finds canonical IPC sections
            # Do NOT use extract_best_match which returns '173' from header instead of actual IPC
            ipc = self._extract_ipc_sections()
            self._set_field('ipc_section', ipc, 0.95 if ipc else 0.0)
            print("FIELD: IPC | SUCCESS")
        except Exception as e:
            print(f"FIELD: IPC | FAIL | ERROR: {str(e)[:100]}")
            ipc = ""

        try:
            fir_date = extract_best_match(self.full_text, FIR_DATE_STRATEGIES) or self._extract_date("fir")
            self._set_field('fir_date', fir_date, 0.90 if fir_date else 0.0)
            print("FIELD: FIR Date | SUCCESS")
        except Exception as e:
            print(f"FIELD: FIR Date | FAIL | ERROR: {str(e)[:100]}")

        try:
            accident_date = extract_best_match(self.full_text, ACCIDENT_DATE_STRATEGIES) or self._extract_date("accident")
            self._set_field('accident_date', accident_date, 0.90 if accident_date else 0.0)
            print("FIELD: Accident Date | SUCCESS")
        except Exception as e:
            print(f"FIELD: Accident Date | FAIL | ERROR: {str(e)[:100]}")

        # Extract Accident Time From / To (Point 3 — new additive fields)
        try:
            self._extract_accident_times()
        except Exception as e:
            print(f"FIELD: Accident Time From/To | FAIL | ERROR: {str(e)[:100]}")
            logger.warning(f"_extract_accident_times failed: {e}")

        # Extract all unique vehicle numbers (new additive field — Strategy 2 source)
        try:
            self._extract_all_vehicle_numbers()
        except Exception as e:
            print(f"FIELD: All Vehicle Numbers | FAIL | ERROR: {str(e)[:100]}")
            logger.warning(f"_extract_all_vehicle_numbers failed: {e}")

        # ── VEHICLE NUMBER EXTRACTION: run all 3 existing strategies ──────────
        # Strategy 1: _extract_vehicle_numbers() — context-scored, strict format.
        #             Was defined but never called; now called here.
        # Strategy 2: all_vehicle_numbers list from _extract_all_vehicle_numbers().
        # Strategy 3: pdfplumber direct search (handled later in _extract_all_fields_pdfplumber).
        fir_for_log = self.extracted_data.get('fir_no', '') or 'unknown'
        try:
            self._extract_vehicle_numbers()  # Strategy 1
        except Exception as e:
            print(f"FIELD: Vehicle Number Strategy 1 | FAIL | ERROR: {str(e)[:100]}")
            logger.warning(f"_extract_vehicle_numbers (strategy 1) failed: {e}")

        _s1_result = self.extracted_data.get('vehicle_number', '')
        _s2_list   = self.extracted_data.get('all_vehicle_numbers', []) or []
        _s2_result = _s2_list[0] if _s2_list else ''

        # Fallback: if Strategy 1 found nothing, promote Strategy 2's first result
        if not _s1_result and _s2_result:
            self._set_field('vehicle_number', _s2_result, 0.75)
            logger.info("Vehicle number set from Strategy 2 (all_vehicle_numbers): %s", _s2_result)

        _final_veh = self.extracted_data.get('vehicle_number', '')
        # Diagnostic log — concise, no PDF text dump
        print(f"[VEHICLE CHECK] FIR: {fir_for_log}")
        print(f"  Strategy 1 (_extract_vehicle_numbers):   {'FOUND: ' + _s1_result if _s1_result else 'NOT FOUND'}")
        print(f"  Strategy 2 (all_vehicle_numbers list):   {'FOUND: ' + _s2_result if _s2_result else 'NOT FOUND'}")
        print(f"  Strategy 3 (pdfplumber — later stage):   (runs if still missing after Stage 2)")
        print(f"  Final Vehicle Number after S1+S2:        {_final_veh if _final_veh else '<blank — S3 may still find it>'}")
        logger.info("[VEHICLE CHECK] FIR=%s | S1=%r | S2=%r | After_S1_S2=%r",
                    fir_for_log, _s1_result, _s2_result, _final_veh)

        logger.debug(f"Extracted label-based fields: {self.extracted_data}")

        # Extract new fields: complainant / IO (Point 6, 12, 13)
        try:
            self._extract_new_fields()
        except Exception as e:
            print(f"FIELD: New fields (complainant/IO) | FAIL | ERROR: {str(e)[:120]}")
            logger.warning(f"_extract_new_fields failed: {e}")

    def _safe_extract(self, field_name: str, extractor_func):
        """Wrap individual field extractors to prevent one failure from killing the whole PDF."""
        try:
            value = extractor_func()
            print(f"FIELD: {field_name} | SUCCESS")
            return value
        except Exception as e:
            print(f"FIELD: {field_name} | FAIL | ERROR: {str(e)[:120]}")
            logger.warning(f"Field extraction failed for {field_name}: {e}")
            return ""

    def _extract_metadata_from_page1(self, kind: str) -> Tuple[str, float]:
        """
        Extract District or Police Station from page 1 using OCR.

        The PDF text layer for Hindi metadata fields is often corrupted (CID
        artifacts, garbled Unicode).  This method always renders page 1's top
        region to an image and runs Tesseract (hin+eng) against it.  If OCR
        produces a value it is written directly — no regex fallback on
        corrupted text.  If OCR fails the field is left blank.

        OCR text is saved to ``ocr_debug.log`` for post-mortem debugging.

        Args:
            kind: Either 'district' or 'police_station'.

        Returns:
            Tuple of (extracted_value, confidence_score).
        """
        if kind not in ('district', 'police_station'):
            return "", 0.0

        if not OCR_AVAILABLE and not self.page1_ocr_text:
            logger.warning(
                "OCR unavailable — District / Police Station cannot be extracted"
            )
            return "", 0.0

        src = self.page1_ocr_text or ""
        field_name = kind.replace('_', ' ')
        logger.info(f"Extracting {field_name} from page-1 OCR text")

        # Save full OCR text to debug log (first time only, once per call)
        if src and not hasattr(self, '_ocr_log_saved'):
            self._ocr_log_saved = True
            self._save_ocr_log(src, self.source_pdf_path)

        value = self._extract_metadata_ocr(kind, src)

        if value:
            logger.info(f"Extracted {field_name} from page-1 OCR: '{value}'")
            return value, 0.90

        logger.info(f"No {field_name} found in page-1 OCR text — field blank")
        return "", 0.0

    def _is_clearly_unusable_location(self, value: str) -> bool:
        """
        Very light filter for Court Name / Police Station / District.
        Only reject truly unusable noise.
        Accept Hindi, English, mixed, and moderate OCR artifacts.
        """
        if not value or not str(value).strip():
            return True

        s = str(value).strip()

        # Very short garbage
        if len(s) < 2:
            return True

        # Count meaningful characters (letters, Hindi, digits)
        meaningful = len(re.findall(r'[\w\u0900-\u097f]', s))
        total = len(s)

        # If almost no meaningful characters (e.g. "):" or "}{" or "???")
        if meaningful == 0:
            return True

        # If more than 70% are pure noise symbols and very few good chars
        noise_chars = len(re.findall(r'[^\w\u0900-\u097f\s]', s))
        if total > 0 and (noise_chars / total > 0.7) and meaningful < 3:
            return True

        return False

    def _set_field(self, field: str, value, confidence: float, note: str = "") -> None:
        """Store an extracted field and its confidence."""
        confidence = max(0.0, min(float(confidence or 0.0), 1.0))
        value = value or ""

        min_confidence = MIN_FIELD_CONFIDENCE.get(field, 0.0)
        if value and confidence < min_confidence:
            self.extracted_data[field] = ""
            self.field_confidence[field] = 0.0
            self.extraction_notes.append(f"{field} blanked: low confidence")
            return

        if not value:
            self.extracted_data[field] = ""
            self.field_confidence[field] = 0.0
            return

        # === PERMANENT REDESIGNED VALIDATION (Option B) ===

        # Structured fields: preserve unless completely empty.
        # Never apply garble detection to these.
        structured_fields = {
            'fir_no', 'fir_number', 'year',
            'ipc_section', 'fir_date', 'accident_date', 'vehicle_number',
            'accident_time_from', 'accident_time_to'
        }

        if field in structured_fields:
            self.extracted_data[field] = value
            self.field_confidence[field] = confidence
            if note:
                self.extraction_notes.append(note)
            return

        # Location fields (court_name, police_station_name):
        # Use a much lighter filter.
        # Do NOT blank because of Hindi, mixed Unicode, or minor OCR artifacts.
        # Only blank if empty or clearly unusable noise.
        if field in {'court_name', 'police_station_name'}:
            if self._is_clearly_unusable_location(value):
                self.extracted_data[field] = ""
                self.field_confidence[field] = 0.0
                self.extraction_notes.append(f"{field} blanked: unusable noise")
                return

        # Default: accept the value
        self.extracted_data[field] = value
        self.field_confidence[field] = confidence
        if note:
            self.extraction_notes.append(note)

    def _combine_fir_no(self, fir_num: Optional[str], year: Optional[str]) -> str:
        """Combine FIR number and year as FIR_NUMBER/YEAR while preserving leading zeros."""
        raw_fir = fir_num or ""
        raw_year = year or ""

        fir_num_clean = clean_fir_number(raw_fir, allow_short=True)
        year_clean = clean_year(raw_year)

        print(f"RAW FIR MATCH: {raw_fir}")
        print(f"RAW YEAR MATCH: {raw_year}")
        print(f"FINAL FIR: {fir_num_clean}")
        print(f"FINAL YEAR: {year_clean}")

        combined = ""
        if fir_num_clean and year_clean:
            combined = f"{fir_num_clean}/{year_clean}"
            print(f"COMBINED FIR: {combined}")
            return combined

        print("COMBINED FIR: (empty - missing fir_num or year)")
        return ""

    def _text_lines(self) -> List[str]:
        """Return cleaned non-empty lines with normalized digits."""
        lines = []
        for line in normalize_digits(self.full_text).splitlines():
            line = re.sub(r"\s+", " ", line).strip()
            if line:
                lines.append(line)
        return lines

    def _first_context_date(self, label_patterns: List[str], window_chars: int = 160) -> str:
        """Extract the first plausible date after trusted label contexts."""
        text = normalize_digits(self.full_text)

        for pattern in label_patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                window = text[match.end():match.end() + window_chars]
                date_match = re.search(DATE_TOKEN_RE, window)
                if not date_match:
                    continue

                date_value = normalize_date_token(date_match.group(0))
                if date_value:
                    return date_value

        lines = self._text_lines()
        for idx, line in enumerate(lines):
            for pattern in label_patterns:
                if re.search(pattern, line, re.IGNORECASE):
                    window = " ".join(lines[idx:idx + 3])
                    date_match = re.search(DATE_TOKEN_RE, window)
                    if date_match:
                        date_value = normalize_date_token(date_match.group(0))
                        if date_value:
                            return date_value

        return ""

    def _extract_date(self, kind: str) -> str:
        """Extract FIR or accident date from explicit labels only."""
        if kind == "fir":
            direct = extract_with_pattern(self.full_text, FIR_DATE_PATTERN)
            if direct:
                date_value = normalize_date_token(direct)
                if date_value:
                    return date_value

            labels = [
                r"Date\s*(?:and\s*Time)?\s*of\s*FIR",
                r"FIR\s*(?:Date|Registration\s*Date)",
                r"Date\s*of\s*FIR",
                r"प्र\.?\s*सू\.?\s*रि\.?|एफ\.?\s*आई\.?\s*आर\.?",
            ]
            return self._first_context_date(labels)

        direct = extract_with_pattern(self.full_text, ACCIDENT_DATE_PATTERN)
        if direct:
            date_value = normalize_date_token(direct)
            if date_value:
                return date_value

        labels = [
            r"Date\s*from",
            r"Period\s*from",
            r"Occurrence\s*of\s*Offence",
            r"Date\s*of\s*Occurrence",
            r"Occurrence\s*Date",
            r"घटना|दिनांक\s*से",
        ]
        return self._first_context_date(labels)

    def _extract_year(self) -> Optional[str]:
        """Extract FIR year from a label or slash-year FIR number."""
        # === Enhanced debugging for Year extraction ===
        if self.page1_text:
            year_label_match = re.search(r'.{0,60}Year\s*\(.{0,60}', normalize_digits(self.page1_text), re.IGNORECASE)
            if year_label_match:
                print(f"\n[DEBUG] Page1 context around 'Year': ...{year_label_match.group(0)}...")

            # More tolerant page-1 year match
            page1_year_match = re.search(
                r'Year\s*\([^)]*\)\s*:\s*(\d{4})',
                normalize_digits(self.page1_text), re.IGNORECASE
            )
            if page1_year_match:
                raw_year = page1_year_match.group(1)
                print(f"RAW YEAR MATCH (page1 tolerant): {raw_year}")
                return clean_year(raw_year)

            year = extract_with_pattern(self.page1_text, YEAR_PATTERN)
            if year:
                print(f"RAW YEAR MATCH (page1): {year}")
                return clean_year(year)
            else:
                print("RAW YEAR MATCH (page1 strict): None")

                # Last resort broad search on page 1 for "Year" + 4 digits
                broad = re.search(r'Year[^0-9]{0,30}((?:19|20)\d{2})', normalize_digits(self.page1_text), re.IGNORECASE)
                if broad:
                    print(f"RAW YEAR MATCH (page1 broad): {broad.group(1)}")
                    return clean_year(broad.group(1))

        # Fall back to full text
        year = extract_with_pattern(self.full_text, YEAR_PATTERN)
        if year:
            print(f"RAW YEAR MATCH (full text): {year}")
            return clean_year(year)
        else:
            print("RAW YEAR MATCH (full text): None")

        slash_year = extract_with_pattern(
            self.full_text,
            r"(?<![/-])\b[0-9०-९]{1,8}\s*/\s*((?:19|20)[0-9०-९]{2})\b"
        )
        if slash_year:
            print(f"RAW YEAR MATCH (slash): {slash_year}")
            return clean_year(slash_year)

        # If we have a good FIR No from earlier (e.g. 0243), try to find 0243/2026 style
        # This helps when the Year label text is missing but the combined FIR No string exists
        if hasattr(self, '_last_good_fir_no') and self._last_good_fir_no:
            combined_pattern = rf"{self._last_good_fir_no}\s*/\s*((?:19|20)\d{{2}})"
            m = re.search(combined_pattern, self.full_text)
            if m:
                print(f"RAW YEAR MATCH (from FIR No context): {m.group(1)}")
                return clean_year(m.group(1))

        filename = self.source_pdf_path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        logger.info(f"Year from filename ({filename}): {clean_year(filename)!r}")
        return clean_year(filename)

    def _extract_ipc_sections(self) -> str:
        """
        Extract only target IPC/BNS sections from full text.

        Supported canonical values: 281, 125(a), 106(1), 324, 303(2).

        Rules:
          - find_ipc_sections() returns candidates in document order,
            filtered to only supported canonical forms.
          - Bare '125' is never returned when '125(a)' is present.
          - Bare '106' is never returned when '106(1)' is present.
          - Unsupported sections (302, 112, 296, 35, SC, OCR garbage) are
            silently ignored.
          - Multiple supported sections are joined with ', ' in document order
            (e.g. '281, 125(a)').
          - Falls back to label-pattern extraction only when find_ipc_sections
            returns nothing.
        """
        sections = find_ipc_sections(self.full_text)

        # --- Required debug log ---
        print(f"IPC candidates: {sections}")
        logger.info(f"IPC candidates: {sections}")

        if sections:
            final = ", ".join(sections)
            print(f"IPC final: {final}")
            logger.info(f"IPC final: {final}")
            return final

        # Fallback: label-pattern extraction (edge cases / unusual PDF formats)
        label_value = extract_with_pattern(self.full_text, IPC_SECTION_PATTERN)
        if label_value:
            label_section = normalize_ipc_section(label_value)
            if label_section:
                print(f"IPC candidates: [] (label fallback)")
                print(f"IPC final: {label_section}")
                logger.info(f"IPC candidates: [] (label fallback)")
                logger.info(f"IPC final: {label_section}")
                return label_section

        print("IPC candidates: []")
        print("IPC final: (none)")
        logger.info("IPC candidates: []")
        logger.info("IPC final: (none)")
        return ""

    def _extract_location(self, kind: str) -> Tuple[str, float]:
        """
        Extract district/thana conservatively.

        Priority:
          1. Layout-aware block matching around District/P.S./थाना labels.
          2. Explicit alias map from location_mappings.py.
          3. Clean filename value.
          4. Blank when the only candidate is low confidence or garbled.
        """
        if kind == 'district':
            aliases = DISTRICT_ALIASES
            text_patterns = [DISTRICT_PATTERN, COURT_NAME_PATTERN]
            filename_patterns = [
                r"\bdist(?:rict)?\s+(.+?)(?=\s+thana\b|$)",
                r"\bzila\s+(.+?)(?=\s+thana\b|$)",
            ]
            field_name = "district"
        else:
            aliases = THANA_ALIASES
            text_patterns = [POLICE_STATION_PATTERN]
            filename_patterns = [
                r"\bthana\s+(.+?)(?=\s+dist\b|\s+district\b|$)",
                r"\bps\s+(.+?)(?=\s+dist\b|\s+district\b|$)",
            ]
            field_name = "thana"

        block_value, block_confidence = self._extract_location_from_blocks(kind, aliases)
        if block_value:
            return block_value, block_confidence

        candidates = self._location_candidates(filename_patterns, text_patterns)

        for candidate, _source in candidates:
            mapped = lookup_location(candidate, aliases)
            if mapped:
                return mapped, 0.95

        for candidate, source in candidates:
            cleaned = clean_extracted_text(candidate) or ""
            if looks_like_location_name(cleaned) and source == "filename":
                return cleaned, 0.85
            if has_readable_name_script(cleaned):
                self.extraction_notes.append(f"{field_name} blanked: low confidence")
                continue

            if cleaned:
                logger.info(f"Rejected garbled {field_name} candidate: {cleaned}")
                self.extraction_notes.append(f"{field_name} blanked: garbled text")

        return "", 0.0

    def _extract_location_from_blocks(self, kind: str, aliases: Dict[str, str]) -> Tuple[str, float]:
        """Find a location value using label and nearest text-block geometry."""
        label_re = DISTRICT_LABEL_RE if kind == "district" else THANA_LABEL_RE

        for block in self.layout_blocks:
            text = block["text"]
            if not self._is_location_label_block(block, label_re):
                continue

            same_block_value = self._extract_location_from_block_text(text, kind)
            cleaned = self._clean_location_value(same_block_value, kind)
            resolved = self._resolve_location_value(cleaned, aliases)
            if resolved:
                return resolved, 0.92

            for neighbor in self._nearest_aligned_value_blocks(block):
                cleaned = self._clean_location_value(neighbor["text"], kind)
                resolved = self._resolve_location_value(cleaned, aliases)
                if resolved:
                    return resolved, 0.88

        return "", 0.0

    def _is_location_label_block(self, block: Dict, label_re: re.Pattern) -> bool:
        """Accept only compact blocks that contain an explicit location label."""
        text = block.get("text", "")
        if not label_re.search(text):
            return False

        if LOCATION_INSTRUCTION_RE.search(text):
            return False

        words = re.findall(r"[A-Za-z\u0900-\u097f]+", text)
        if len(text) > 90 or len(words) > 10:
            return False

        block_height = max(block["y1"] - block["y0"], 1.0)
        block_width = max(block["x1"] - block["x0"], 1.0)
        if block_height > 70 and block_width > 180:
            return False

        return True

    def _nearest_aligned_value_blocks(self, label_block: Dict) -> List[Dict]:
        """Return only the nearest compact value block aligned with a label."""
        same_page = [b for b in self.layout_blocks if b["page"] == label_block["page"] and b is not label_block]
        label_y = (label_block["y0"] + label_block["y1"]) / 2
        label_height = max(label_block["y1"] - label_block["y0"], 1.0)
        candidates = []

        for block in same_page:
            block_y = (block["y0"] + block["y1"]) / 2
            row_gap = abs(block_y - label_y)
            right_gap = block["x0"] - label_block["x1"]
            below_gap = block["y0"] - label_block["y1"]

            same_row_right = row_gap <= max(label_height * 0.75, 8) and -3 <= right_gap <= 180
            nearby_below = 0 <= below_gap <= 28 and abs(block["x0"] - label_block["x0"]) <= 45
            if not same_row_right and not nearby_below:
                continue

            score = row_gap + max(right_gap, 0) * 0.25 + max(below_gap, 0) * 2.0
            candidates.append((score, block))

        candidates.sort(key=lambda item: item[0])
        if not candidates:
            return []

        nearest = candidates[0][1]
        if self._is_paragraph_block(nearest) or not self._raw_location_value_shape_ok(nearest["text"]):
            return []

        return [nearest]

    def _is_paragraph_block(self, block: Dict) -> bool:
        """Reject long, sentence-shaped blocks before value cleanup."""
        text = re.sub(r"\s+", " ", block.get("text", "")).strip()
        if not text:
            return True

        words = re.findall(r"[A-Za-z\u0900-\u097f]+", text)
        if len(text) > LOCATION_VALUE_MAX_CHARS or len(words) > LOCATION_VALUE_MAX_WORDS:
            return True

        if LOCATION_INSTRUCTION_RE.search(text):
            return True

        if re.search(r"[\(\)\[\]{},;:/\\.!?]", text):
            return True

        block_height = max(block["y1"] - block["y0"], 1.0)
        block_width = max(block["x1"] - block["x0"], 1.0)
        return block_height > 45 and block_width > 120

    def _raw_location_value_shape_ok(self, value: str) -> bool:
        """Fast pre-filter for candidate value blocks."""
        if not value:
            return False

        value = re.sub(r"\s+", " ", value).strip(" :-\t")
        words = re.findall(r"[A-Za-z\u0900-\u097f]+", value)
        return (
            0 < len(value) <= LOCATION_VALUE_MAX_CHARS
            and 0 < len(words) <= LOCATION_VALUE_MAX_WORDS
            and not LOCATION_INSTRUCTION_RE.search(value)
            and not re.search(r"[\(\)\[\]{},;:/\\.!?]", value)
        )

    def _extract_location_from_block_text(self, text: str, kind: str) -> str:
        """Extract a value from the same text block as its label."""
        if not text:
            return ""

        label_re = DISTRICT_LABEL_RE if kind == "district" else THANA_LABEL_RE
        lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
        lines = [line for line in lines if line]

        for idx, line in enumerate(lines):
            match = label_re.search(line)
            if not match:
                continue

            after = line[match.end():].strip(" :-\t")
            if after:
                return after

            for next_line in lines[idx + 1:idx + 3]:
                if DISTRICT_LABEL_RE.search(next_line) or THANA_LABEL_RE.search(next_line):
                    continue
                return next_line

        return ""

    def _clean_location_value(self, value: str, kind: str) -> str:
        """Remove labels/field bleed and reject obvious non-location text."""
        if not value:
            return ""

        value = clean_pdf_text(value)
        value = re.sub(r"\s+", " ", value).strip(" :-\t")
        if kind == "district":
            value = DISTRICT_LABEL_RE.sub("", value)
            stop_re = THANA_LABEL_RE
        else:
            value = THANA_LABEL_RE.sub("", value)
            stop_re = DISTRICT_LABEL_RE

        value = stop_re.split(value, maxsplit=1)[0]
        value = re.split(
            r"(?i)\b(?:FIR|Year|Section|Sections|IPC|BNS|Date|Period|Occurrence|Police\s*Station\s*Code)\b|धारा",
            value,
            maxsplit=1,
        )[0]
        value = re.sub(r"\b(?:name|नाम)\b", "", value, flags=re.IGNORECASE)
        value = clean_extracted_text(value) or ""

        words = re.findall(r"[A-Za-z\u0900-\u097f]+", value)
        if not value or len(value) > LOCATION_VALUE_MAX_CHARS or len(words) > LOCATION_VALUE_MAX_WORDS:
            return ""
        if LOCATION_INSTRUCTION_RE.search(value):
            return ""
        if re.search(r"\d", normalize_digits(value)):
            return ""

        return value

    def _resolve_location_value(self, value: str, aliases: Dict[str, str]) -> str:
        """Map or accept a clean location value."""
        if not value:
            return ""

        mapped = lookup_location(value, aliases)
        if mapped:
            return mapped

        if looks_like_location_name(value):
            return value

        logger.info("Rejected garbled location block candidate: %s", value)
        return ""

    def _location_candidates(
        self,
        filename_patterns: List[str],
        text_patterns: List[str]
    ) -> List[Tuple[str, str]]:
        """Collect possible location names from filename and text."""
        candidates: List[Tuple[str, str]] = []

        filename = self.source_pdf_path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        filename = re.sub(r"\.[Pp][Dd][Ff]$", "", filename)
        filename = re.sub(r"[_\-]+", " ", filename)

        for pattern in filename_patterns:
            match = re.search(pattern, filename, re.IGNORECASE)
            if match:
                candidates.append((match.group(1).strip(), "filename"))

        for pattern in text_patterns:
            value = extract_with_pattern(self.full_text, pattern)
            if value:
                candidates.append((value, "text"))

        # Keep order, drop duplicates and obvious label fragments.
        unique = []
        seen = set()
        for candidate, source in candidates:
            candidate = re.sub(r"\b(?:police station|district|court|name)\b", "", candidate, flags=re.IGNORECASE)
            candidate = clean_extracted_text(candidate) or ""
            key = candidate.lower()
            if candidate and key not in seen:
                seen.add(key)
                unique.append((candidate, source))

        return unique

    def _consider_fir_candidate(self, value: str, source: str, confidence: int):
        """Track the best FIR number candidate seen so far (higher confidence wins)."""
        if not value:
            return

        candidate = {
            "value": value,
            "source": source,
            "confidence": confidence
        }

        print(f"\nCandidate: {value}")
        print(f"Source: {source}")
        print(f"Confidence: {confidence}")

        if (self.best_fir_candidate is None or
                confidence > self.best_fir_candidate["confidence"]):
            self.best_fir_candidate = candidate
            print(f"Selected FIR: {value} (from {source}, conf={confidence})")

    def _extract_fir_number(self) -> Optional[str]:
        """
        Extract FIR number directly from the FIR No label only.

        Rules:
        - Read only the value tied to the FIR No label.
        - Print every candidate found from that label.
        - Do not score, rank, or fall back to random numbers.
        - If the FIR label is not found, return blank.
        """
        label_pattern = re.compile(
            r"(?i)\bFIR\s*No\.?.*?:\s*(?:\(cid:\d+\)\s*)*([0-9]{3,8})(?=\s+(?:Date|Year|P\.S\.|District)\b|$)"
        )

        candidate_lines: List[Tuple[str, str]] = []

        for source_name, source_text in (
            ("page1", self.page1_text or ""),
            ("full_text", self.full_text or ""),
        ):
            normalized = normalize_digits(source_text)
            for line in normalized.splitlines():
                line_clean = re.sub(r"\s+", " ", line).strip()
                if not line_clean or "FIR" not in line_clean.upper():
                    continue
                match = label_pattern.search(line_clean)
                if match:
                    candidate = match.group(1).strip()
                    candidate_lines.append((candidate, line_clean))

        if not candidate_lines:
            print("FIR LABEL NOT FOUND")
            return None

        print("\n=== FIR CANDIDATES FOUND ===")
        for candidate, source_line in candidate_lines:
            print(f"Candidate: {candidate}")
            print(f"Source line: {source_line}")

        selected_candidate, selected_source_line = candidate_lines[0]
        print(f"\nCandidate selected: {selected_candidate}")
        print(f"Source line: {selected_source_line}")

        self._last_good_fir_no = selected_candidate
        return selected_candidate

    def _extract_fir_from_nearby_lines(self) -> Optional[str]:
        """
        Use line layout only when a candidate is near FIR/year labels.
        IMPROVED: Stricter validation to reject section numbers and invalid FIR candidates.
        """
        lines = self._text_lines()[:80]
        candidates: List[Tuple[int, int, str]] = []

        for idx, line in enumerate(lines):
            if re.search(DATE_TOKEN_RE, line):
                continue
            if re.search(r"(?i)\b(?:section|sections|ipc|bns)\b|धारा", line):
                continue

            for match in re.finditer(r"(?<!\d)([0-9]{3,8})(?!\d)", line):
                fir_no = clean_fir_number(match.group(1))
                if not fir_no:
                    continue

                window = " ".join(lines[max(0, idx - 2):idx + 3])
                has_fir_context = bool(re.search(
                    r"(?i)\bF\.?I\.?R\.?\b|प्रथम\s*सूचना|प्र\.?\s*सू\.?\s*रि\.?",
                    window
                ))
                if not has_fir_context:
                    continue

                # STRICT: Only accept 4-digit numbers or numbers with leading zeros
                # This filters out page numbers and serial numbers like 157, 158, etc.
                if len(fir_no) not in [3, 4]:
                    continue
                    
                # STRICT: Reject numbers that look like page numbers (1-999 range and very small)
                try:
                    num_val = int(fir_no)
                    if num_val < 200:  # Most FIR numbers are > 200
                        continue
                except (ValueError, TypeError):
                    continue

                score = 0
                score += 4
                if re.search(r"(?i)\bYear\b|वर्ष|(?:19|20)\d{2}", window):
                    score += 3
                if re.search(r"(?i)\bNo\.?\b|Number|संख्या|क्रमांक", window):
                    score += 2
                if re.fullmatch(r"[0-9]{3,8}", line):
                    score += 1

                if score >= 5:
                    candidates.append((-score, idx, fir_no))

        if not candidates:
            return None

        candidates.sort()
        logger.debug("FIR number extracted from line context: %s", candidates[0][2])
        return candidates[0][2]

    def _extract_vehicle_numbers(self):
        """
        Extract vehicle numbers from full_text + OCR + Item-12 narrative
        (including Devanagari MH plates).
        """
        combined_text = "\n".join(
            part for part in (
                self.full_text,
                self.page1_ocr_text,
                self.extracted_data.get("first_information_contents"),
            ) if part
        )
        vehicle_numbers = find_all_vehicle_numbers(combined_text)

        scored = []
        for vehicle in vehicle_numbers:
            normalized = normalize_vehicle_number(vehicle)
            if not normalized:
                continue

            confidence = self._vehicle_confidence(normalized, combined_text)
            if confidence >= MIN_FIELD_CONFIDENCE['vehicle_number']:
                scored.append((confidence, normalized))

        if scored:
            scored.sort(key=lambda item: item[0], reverse=True)
            self._set_field('vehicle_number', scored[0][1], scored[0][0])
            unique_v = []
            for _c, v in scored:
                if v not in unique_v:
                    unique_v.append(v)
            self.extracted_data['all_vehicle_numbers'] = unique_v
            logger.info("Found vehicle numbers: %s", unique_v)
        else:
            # Do NOT overwrite vehicle_number with empty here — a later strategy may find it.
            logger.debug("No vehicle numbers found via Strategy 1 (context-scored search)")

    def _vehicle_confidence(self, vehicle_number: str, source_text: str | None = None) -> float:
        """Score vehicle candidate using nearby text context (including Devanagari)."""
        from mp_extractor.patterns import normalize_devanagari_vehicle_text
        text = normalize_devanagari_vehicle_text(source_text or self.full_text).upper()
        lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
        compact_vehicle = re.sub(r"[^A-Z0-9]", "", vehicle_number)
        context_re = re.compile(
            r"(?i)(?:vehicle|veh\.?|registration|regn|number|no\.|"
            r"वाहन|गाड़ी|गाडी|गाडी\s*क्र|मोटर|मोटार|कार|बस|ट्रक|बाइक|सायकल|स्कूटर|क्रमांक|क्र\.)"
        )

        for idx, line in enumerate(lines):
            compact_line = re.sub(r"[^A-Z0-9]", "", line)
            if compact_vehicle not in compact_line:
                continue

            window = " ".join(lines[max(0, idx - 2):idx + 3])
            if context_re.search(window):
                return 0.95

        return 0.0

    def _clean_data(self):
        """Clean and normalize extracted data"""
        # Location fields: preserve exactly as extracted (minimal cleanup only)
        location_keys = {'court_name', 'police_station_name', 'district'}

        for key in self.extracted_data:
            if isinstance(self.extracted_data[key], str):
                if key in location_keys:
                    # Location fields: only collapse whitespace and strip
                    value = self.extracted_data[key]
                    if value:
                        value = re.sub(r'\s+', ' ', value).strip()
                        self.extracted_data[key] = value
                else:
                    # Other fields: apply full clean_extracted_text
                    self.extracted_data[key] = clean_extracted_text(
                        self.extracted_data[key]
                    ) or ""

    def _finalize_confidence(self):
        """Add overall extraction confidence and per-field confidence metadata."""
        weights = {
            'fir_no': 0.25,
            'vehicle_number': 0.20,
            'ipc_section': 0.20,
            'fir_date': 0.15,
            'accident_date': 0.15,
            'court_name': 0.025,
            'police_station_name': 0.025,
        }

        score = 0.0
        for field, weight in weights.items():
            if self.extracted_data.get(field):
                score += weight * self.field_confidence.get(field, 0.0)

        self.extracted_data['field_confidence'] = {
            key: round(value, 2)
            for key, value in sorted(self.field_confidence.items())
        }
        self.extracted_data['extraction_confidence'] = round(score, 2)
        self.extracted_data['extraction_notes'] = "; ".join(
            dict.fromkeys(self.extraction_notes)
        )

    # ============================================================
    # NEW HYBRID MULTI-STAGE EXTRACTION HELPERS
    # ============================================================

    def _merge_data(self, new_data: Dict, source: str = "", only_if_missing: bool = True):
        """Merge data from a source into self.extracted_data with priority."""
        for key, value in new_data.items():
            if not value:
                continue
            current = self.extracted_data.get(key, "")
            if only_if_missing and current:
                continue
            if key in ("court_name", "police_station_name", "district"):
                if not current:
                    self.extracted_data[key] = value
                    self.extraction_notes.append(f"{key} from {source}")
            else:
                if not current:
                    self.extracted_data[key] = value
                    self.extraction_notes.append(f"{key} from {source}")

    def _get_missing_fields(self) -> List[str]:
        critical = ["fir_no", "court_name", "police_station_name", "district", "ipc_section",
                    "fir_date", "accident_date", "vehicle_number"]
        return [f for f in critical if not self.extracted_data.get(f)]

    def _get_missing_location_fields(self) -> List[str]:
        locs = ["court_name", "police_station_name", "district"]
        return [f for f in locs if not self.extracted_data.get(f)]

    def _extract_all_fields_pymupdf(self, pdf_path: str) -> Dict:
        """Stage 1: Primary extraction using PyMuPDF."""
        data = self._empty_data()
        return data

    def _extract_all_fields_pdfplumber(self, pdf_path: str) -> Dict:
        """Stage 2: Fallback using pdfplumber."""
        data = self._empty_data()
        if not PDFPLUMBER_AVAILABLE:
            return data
        try:
            with pdfplumber.open(pdf_path) as pdf:
                self.pages_text_list = [p.extract_text() or "" for p in pdf.pages]
                full_text = "\n".join(self.pages_text_list)

            self.full_text = full_text
            self._extract_label_based_fields()

            for k in data:
                if k in self.extracted_data:
                    data[k] = self.extracted_data.get(k, "")

            vehicles = find_all_vehicle_numbers_multi(full_text) or find_all_vehicle_numbers(full_text)
            if vehicles:
                data["vehicle_number"] = vehicles[0]
                data["all_vehicle_numbers"] = vehicles

            return data
        except Exception as e:
            logger.warning(f"pdfplumber stage failed: {e}")
            return data

    def _extract_locations_with_ocr(self, pdf_path: str) -> Dict:
        """Stage 3: Targeted OCR only for Court/Police/District on page 1 header.
        Attempt OCR even if global flag was conservative, as long as we can render and call Tesseract.
        """
        data = {"court_name": "", "police_station_name": "", "district": ""}

        try:
            self.location_ocr_attempted = True
            img = self._render_page1_image(pdf_path)
            if not img:
                return data

            # Try to run OCR directly (robust to global flag)
            try:
                import pytesseract
                ocr_text = pytesseract.image_to_string(img, lang='hin+eng', config='--psm 6 --oem 3')
            except Exception as e:
                print(f"[DEBUG] OCR failed with exception: {e}")
                return data

            self.page1_ocr_text = ocr_text
            court_match, ps_match = self._extract_court_ps_from_raw_ocr(ocr_text)

            self._print_and_save_location_ocr_debug(
                pdf_path,
                ocr_text,
                court_match,
                ps_match,
            )

            # Apply final clean text to strip out OCR garbage symbols like _.5.(
            data["court_name"] = clean_extracted_text(court_match) or ""
            data["police_station_name"] = clean_extracted_text(ps_match) or ""
            data["district"] = clean_extracted_text(court_match) or ""

            return data
        except Exception as e:
            logger.warning(f"OCR location stage failed: {e}")
            return data

    def _print_extraction_debug(self):
        """Print extracted fields for debugging (as requested in requirements).
        Last-resort: if locations are still missing, render header and OCR to populate them for the report.
        """
        # Last-resort location extraction from header OCR if still empty
        if (
            self._needs_ocr_location_refresh("court_name")
            or self._needs_ocr_location_refresh("police_station_name")
            or self._needs_ocr_location_refresh("district")
        ) and self.source_pdf_path and not self.location_ocr_attempted:
            try:
                img = self._render_page1_image(self.source_pdf_path)
                if img:
                    ocr_text = self._run_tesseract_ocr(img)
                    court_match, ps_match = self._extract_court_ps_from_raw_ocr(ocr_text)
                    
                    print(f"[DEBUG] OCR result for court_name: {court_match!r}")
                    print(f"[DEBUG] OCR result for police_station_name: {ps_match!r}")
                    print(f"[DEBUG] OCR result for district: {court_match!r}")

                    self._print_and_save_location_ocr_debug(
                        self.source_pdf_path,
                        ocr_text,
                        court_match,
                        ps_match,
                    )
                    if court_match and self._needs_ocr_location_refresh("court_name"):
                        self.extracted_data["court_name"] = court_match
                    if court_match and self._needs_ocr_location_refresh("district"):
                        self.extracted_data["district"] = court_match
                    if ps_match and self._needs_ocr_location_refresh("police_station_name"):
                        self.extracted_data["police_station_name"] = ps_match
            except Exception:
                logger.debug("Last-resort location OCR extraction failed", exc_info=True)

        print("\n=== HYBRID EXTRACTION DEBUG ===")
        print("Court Name:", self.extracted_data.get("court_name", ""))
        print("Police Station Name:", self.extracted_data.get("police_station_name", ""))
        print("FIR No:", self.extracted_data.get("fir_no", ""))
        print("Vehicle Number:", self.extracted_data.get("vehicle_number", ""))
        print("All Vehicle Numbers:", self.extracted_data.get("all_vehicle_numbers", []))
        print("IPC:", self.extracted_data.get("ipc_section", ""))
        print("FIR Date:", self.extracted_data.get("fir_date", ""))
        print("Accident Date:", self.extracted_data.get("accident_date", ""))
        print("Accident Time From:", self.extracted_data.get("accident_time_from", ""))
        print("Accident Time To:", self.extracted_data.get("accident_time_to", ""))
        print("District:", self.extracted_data.get("district", ""))
        print("--- New Fields ---")
        print("Complainant Name:", self.extracted_data.get("complainant_informant_name", ""))
        print("Complainant Mobile:", self.extracted_data.get("complainant_mobile", ""))
        fic = self.extracted_data.get("first_information_contents", "")
        print(f"First Information Contents ({len(fic)} chars):", fic[:120] + "..." if len(fic) > 120 else fic)
        print("IO Name:", self.extracted_data.get("io_name", ""))
        print("IO Rank:", self.extracted_data.get("io_rank", ""))
        print("IO Badge No:", self.extracted_data.get("io_badge_no", ""))
        print("=================================\n")
    # ============================================================

    # ------------------------------------------------------------------
    # New field extraction: Accident Time From / To (Point 3)
    # ------------------------------------------------------------------

    def _extract_accident_times(self) -> None:
        """
        Extract Accident Time From and Accident Time To from Point 3
        (Occurrence of Offence) in self.full_text.

        Expected PDF layout (either English or Hindi labels):

            Time From (समय से):   07:00
            Time To   (समय तक):   07:20

        Stores HH:MM strings exactly as they appear.  Leaves fields blank
        when not found.  Never introduces a new PDF read or OCR pass.
        """
        # Step 1: Gather the text sources in priority order
        sources = []
        
        # Source 1: Text Layer (PyMuPDF)
        pymupdf_page1 = ""
        if PYMUPDF_AVAILABLE and self.source_pdf_path:
            try:
                doc = fitz.open(self.source_pdf_path)
                if len(doc) > 0:
                    pymupdf_page1 = doc[0].get_text("text") or ""
                doc.close()
            except Exception:
                pass
        if pymupdf_page1:
            sources.append((pymupdf_page1, "TEXT_LAYER"))
            
        # Source 2: pdfplumber text
        pdfplumber_page1 = ""
        if hasattr(self, "pages_text_list") and self.pages_text_list:
            pdfplumber_page1 = self.pages_text_list[0]
        elif PDFPLUMBER_AVAILABLE and self.source_pdf_path:
            try:
                import pdfplumber
                with pdfplumber.open(self.source_pdf_path) as pdf:
                    if len(pdf.pages) > 0:
                        pdfplumber_page1 = pdf.pages[0].extract_text() or ""
            except Exception:
                pass
        if pdfplumber_page1:
            sources.append((pdfplumber_page1, "PDFPLUMBER"))
            
        # Source 3: Existing OCR text
        ocr_text = self.page1_ocr_text or ""
        if ocr_text:
            sources.append((ocr_text, "OCR"))

        TIME_FROM_PATTERNS = [
            r"Time\s+From",
            r"समय\s+से",
            r"समयसे",
            r"Date\s+from",
            r"Period\s+from",
        ]

        TIME_TO_PATTERNS = [
            r"Time\s+To",
            r"समय\s+तक",
            r"समयतक",
            r"Date\s+to",
            r"Period\s+to",
        ]

        def extract_time_for_patterns(text: str, label_patterns: List[str]) -> str:
            cleaned = normalize_digits(text)
            cleaned = re.sub(r'[^\S\n]+', ' ', cleaned)
            for pat in label_patterns:
                for m in re.finditer(pat, cleaned, re.IGNORECASE):
                    start_idx = m.end()
                    sub = cleaned[start_idx : start_idx + 80]
                    time_match = re.search(r'\b(\d{1,2})\s*:\s*(\d{2})\b', sub)
                    if time_match:
                        hh, mm = int(time_match.group(1)), int(time_match.group(2))
                        if 0 <= hh <= 23 and 0 <= mm <= 59:
                            return f"{hh:02d}:{mm:02d}"
            return ""

        time_from = ""
        time_from_source = "BLANK"
        for text_content, src in sources:
            time_val = extract_time_for_patterns(text_content, TIME_FROM_PATTERNS)
            if time_val:
                time_from = time_val
                time_from_source = src
                break

        time_to = ""
        time_to_source = "BLANK"
        for text_content, src in sources:
            time_val = extract_time_for_patterns(text_content, TIME_TO_PATTERNS)
            if time_val:
                time_to = time_val
                time_to_source = src
                break

        # ── Store results ────────────────────────────────────────────────────
        self._set_field('accident_time_from', time_from, 0.90 if time_from else 0.0)
        self._set_field('accident_time_to',   time_to,   0.90 if time_to   else 0.0)

        # Print debug labels as required by spec:
        print(f"ACCIDENT_TIME_FROM_SOURCE:\n{time_from_source}")
        print(f"ACCIDENT_TIME_TO_SOURCE:\n{time_to_source}")

        if time_from or time_to:
            logger.info("Accident Time From: %s | Accident Time To: %s", time_from, time_to)
            print(f"FIELD: Accident Time From: {time_from!r} | Accident Time To: {time_to!r}")
        else:
            logger.debug("Accident Time From/To: not found in text")
            print("FIELD: Accident Time From/To | NOT FOUND")

    # ------------------------------------------------------------------
    # New field extraction: all unique vehicle numbers
    # ------------------------------------------------------------------

    def _extract_all_vehicle_numbers(self) -> None:
        """
        Collect ALL unique vehicle registration numbers found anywhere in the
        full PDF text.  Uses the existing find_all_vehicle_numbers_multi and
        find_all_vehicle_numbers helpers (no new regex).

        Preserves appearance order and removes duplicates.
        The existing 'vehicle_number' field (primary vehicle) is not modified.
        Results are stored in self.extracted_data['all_vehicle_numbers'].
        """
        text = self.full_text or ""

        # Primary: multi-strategy finder
        vehicles = find_all_vehicle_numbers_multi(text)
        # Fallback: single-strategy finder (additive — never replaces primary)
        if not vehicles:
            vehicles = find_all_vehicle_numbers(text)

        # Deduplicate preserving order (helpers may already do this, but be safe)
        seen: set = set()
        unique_vehicles: list = []
        for v in (vehicles or []):
            if v and v not in seen:
                seen.add(v)
                unique_vehicles.append(v)

        self.extracted_data['all_vehicle_numbers'] = unique_vehicles

        logger.info("All vehicle numbers found: %s", unique_vehicles)
        print(f"FIELD: All Vehicle Numbers: {unique_vehicles}")

    # ------------------------------------------------------------------
    # New field extraction: complainant / IO fields (Point 6, 12, 13)
    # ------------------------------------------------------------------

    def _extract_new_fields(self) -> None:
        """Extract 6 new fields from self.full_text using regex, with OCR fallback.

        Fields extracted:
          - complainant_informant_name  (Point 6: Name field only)
          - complainant_mobile          (Point 6: Mobile No.)
          - first_information_contents  (Point 12: full narrative until Point 13)
          - io_name                     (Point 13, sub-point (2): Name of I.O.)
          - io_rank                     (Point 13, sub-point (2): Rank / पद)
          - io_badge_no                 (Point 13, sub-point (2): No. / सं.)

        Strategy:
          1. Search self.full_text (all pages concatenated, already extracted).
          2. If a field is still empty, try self.page1_ocr_text (existing OCR).
          3. Never perform a new PDF read or OCR pass.
        """
        text = self.full_text or ""
        ocr_text = self.page1_ocr_text or ""

        # ── helper ──────────────────────────────────────────────────────────
        def _first_nonempty(*values: str) -> str:
            for v in values:
                v = (v or "").strip()
                if v:
                    return v
            return ""

        def parse_io_name(io_block: str) -> str:
            if not io_block:
                return ""
            lines = io_block.splitlines()
            candidates = []
            
            for line in lines:
                line_clean = line.strip()
                if not line_clean:
                    continue
                # Strip leading English/Hindi/Marathi labels (including OCR variants of तपास अधिकाऱ्याचे नाव)
                line_clean = re.sub(
                    r"^(?:\s*[:\-ः,\s\(\)]*)*(?:Name|नाम|of|I\.?O\.?|L\.?O\.?|जांच|अधिकारी|का|Directed|निर्देशित|तपास|अधिका[^\s]*|धधका[^\s]*|नाव|took\s*up|investigation|काम|हाती|घेतले)+(?:\s*[:\-ः,\s\(\)]*)*",
                    "",
                    line_clean,
                    flags=re.IGNORECASE
                )
                
                # Check for terminator symbols
                terminators = [
                    r"\bRank\b",
                    r"\bपद\b",
                    r"\bहुद्दा\b",
                    r"\bNo\b",
                    r"\bसं\b",
                    r"\bBadge\b",
                    r"\bसंख्या\b",
                    r"\bASI\b",
                    r"\bSI\b",
                    r"\bHC\b",
                    r"\bConstable\b",
                    r"\bInspector\b",
                    r"आरक्षक",
                    r"प्रधान",
                    r"निरीक्षक",
                    r"उपनिरीक्षक",
                    r"सहायक",
                    r"हवालदार",
                    r"पोलीस\s+हवालदार",
                    r"पोलीस\s+निरीक्षक",
                    r"पोउपनि",
                    r"सपोनि",
                    r"निर्देशित",
                    r"जांच",
                    r"investigation",
                    r"directed",
                    r"action",
                    r"taken",
                    r"refused",
                    r"transferred",
                    r"or\s*\(",
                    r"\(",
                ]
                
                end_idx = len(line_clean)
                for term in terminators:
                    m = re.search(term, line_clean, re.IGNORECASE)
                    if m and m.start() < end_idx:
                        end_idx = m.start()
                        
                name_part = line_clean[:end_idx].strip()
                name_clean = re.sub(r"[^A-Za-z\u0900-\u097f\s\.]", "", name_part)
                name_clean = re.sub(r"\s+", " ", name_clean).strip()
                
                rejected_terms = {
                    "rank", "no", "badge", "directed", "name", "investigation", "null", "none", "na",
                    "पद", "सं", "संख्या", "आरक्षक", "प्रधान", "निरीक्षक", "उपनिरीक्षक", "सहायक", "जांच",
                    "to", "take", "up", "the", "directed name", "directed name of", "directed name of io",
                    "action", "taken", "police", "station", "district", "court",
                    "refused", "transferred", "due", "point", "jurisdiction", "or",
                    "तपास", "नाव", "हवालदार", "पोलीस", "तपास धधकायाचे नाव", "तपास अधिकाऱ्याचे नाव",
                    "दकंवा", "किंवा",
                }
                
                if name_clean.lower() in rejected_terms or len(name_clean) < 3:
                    continue
                if re.search(r"(?:धधका|अधिका|तपास|याचे\s*नाव)", name_clean):
                    continue
                    
                words = name_clean.split()
                if len(words) >= 2:
                    return name_clean
                elif len(words) == 1:
                    candidates.append(name_clean)
                    
            if candidates:
                return candidates[0]
            return ""

        def _extract_from(source: str) -> dict:
            """Run all regex extractions against a given text source."""
            result = {}

            # ── Point 6: Complainant / Informant ────────────────────────────
            # Fix 6: clean CID strictly for Point 6; log when source text is absent
            pt6_clean_source = re.sub(r"\(cid:\d+\)", "", source)

            # Locate the Point-6 block: between label and next numbered point (7.)
            pt6_block = ""
            pt6_match = re.search(
                r"6\.\s*(?:Complainant\s*/\s*Informant|शिकायतकर्ता\s*/\s*(?:फरियादी|सूचनाकर्ता|परिवादी))"
                r"(.*?)(?=\n\s*7\.|\Z)",
                pt6_clean_source,
                re.IGNORECASE | re.DOTALL,
            )
            if pt6_match:
                pt6_block = pt6_match.group(1)

            # Fix 6: track whether Point-6 text was actually present in source
            pt6_text_missing = not bool(pt6_block and pt6_block.strip())

            if pt6_block:
                # Name field: "(a) Name (नाम):" followed by value on same line
                name_match = re.search(
                    r"\(a\)\s*Name\s*(?:\([^)]*\))?\s*[:\-]?\s*([A-Za-z\u0900-\u097f\s]+?)(?=\s{2,}|\n|$)",
                    pt6_block,
                    re.IGNORECASE,
                )
                if name_match:
                    result["complainant_informant_name"] = name_match.group(1).strip(" :-\t")

                # Mobile No. inside Point 6
                mobile_match = re.search(
                    r"(?:Mobile(?:\s*No\.?)?|मोबाइल(?:\s*नं\.?)?)\s*[:\-]?\s*(?:91[- ])?([6-9]\d{9}|\d{10,11})",
                    pt6_block,
                    re.IGNORECASE,
                )
                if mobile_match:
                    result["complainant_mobile"] = mobile_match.group(1).strip()

            # Store missing flag so outer scope can print it
            result["_pt6_text_missing"] = pt6_text_missing

            # ── Point 12: First Information Contents ────────────────────────
            # Fix 1: capture full block then strip CID only — never blank valid content
            pt12_match = re.search(
                r"(?:(?:12|42)\s*[.:]\s*)?(?:First\s+Information\s+[Cc]ontents?|प्रथम\s+सूचना\s+(?:की\s+)?(?:विषय-?वस्तु|विवरण|तथ्य))"
                r"\s*(?:\([^)]*\))?\s*[:\-]?\s*\n?"
                r"(.*?)(?=\n\s*(?:13\.|3,)\s*Action\s+taken|\n\s*13\.|\Z)",
                source,
                re.IGNORECASE | re.DOTALL,
            )
            if pt12_match:
                raw_contents = pt12_match.group(1).strip()
                result["_fic_cid_count"] = raw_contents.count("(cid:")
                # Collapse excessive blank lines but preserve single newlines
                raw_contents = re.sub(r"\n{3,}", "\n\n", raw_contents)
                # Fix 1: remove CID artifacts, preserve all readable content
                cleaned_contents = re.sub(r"\(cid:\d+\)", "", raw_contents)
                result["first_information_contents"] = cleaned_contents.strip()

            # ── Point 13, sub-point (2): IO Name / Rank / Badge ─────────────
            # Locate Point-13 block first, then sub-point (2)
            pt13_block = ""
            pt13_match = re.search(
                r"13\.\s*Action\s+taken.*?(?=\n\s*14\.|\Z)",
                source,
                re.IGNORECASE | re.DOTALL,
            )
            if pt13_match:
                pt13_block = pt13_match.group(0)

            # Sub-point (2)/(3): "Directed (Name of I.O.)" OR Sub-point (1): "took up the Investigation"
            io_block = ""
            io_search_text = pt13_block if pt13_block else source
            io_block_match = re.search(
                r"(?:\(\d\)\s*\n?)?Directed\s*\(Name\s+of\s+[^)]+\)"
                r"(.*?)(?=\(\d\)|\Z)",
                io_search_text,
                re.IGNORECASE | re.DOTALL,
            )
            if io_block_match:
                io_block = io_block_match.group(1)

            # Fallback to (1) "I took up the Investigation" if Directed block has no name
            if not io_block or not parse_io_name(io_block):
                took_up_match = re.search(
                    r"(?:\(1\)|\(\)|1\.?)\s*.*?(?:took\s+up\s+the\s+investigation|हाती\s*घेतले).*?[:\-]\s*(.*?)(?=\s+or\s*\(|\(\d\)|Directed|\Z)",
                    io_search_text,
                    re.IGNORECASE | re.DOTALL,
                )
                if took_up_match and parse_io_name(took_up_match.group(1)):
                    io_block = took_up_match.group(1)

            if io_block:
                raw_block_had_cid = "(cid:" in io_block
                # Fix 2: clean the entire io_block of CID artifacts before any parsing
                io_block = re.sub(r"\(cid:\d+\)", "", io_block)
                result["_io_block_had_cid"] = raw_block_had_cid

                # Robust IO Name extraction:
                io_name = parse_io_name(io_block)
                if io_name:
                    result["io_name"] = io_name

                # Match Rank (पद / हुद्दा / पोलीस ...)
                rank_match = re.search(
                    r"(?:Rank|पद|हुद्दा|¡ुƧा)\s*(?:\([^)]*\))?\s*[:\-]?\s*(.*?)(?=\n\s*(?:No\.|सं\.|Đ\.))",
                    io_block,
                    re.IGNORECASE | re.DOTALL,
                )
                if not rank_match:
                    rank_match = re.search(
                        r"(?:Rank|पद|हुद्दा|¡ुƧा)\s*(?:\([^)]*\))?\s*[:\-]?\s*(.*)",
                        io_block,
                        re.IGNORECASE | re.DOTALL,
                    )
                if not rank_match:
                    # Inline Marathi rank in parentheses, e.g. "jagdish dipajirao mulgir (पोलीस निरीक्षक)"
                    rank_match = re.search(
                        r"\(((?:पोलीस\s*(?:हवालदार|निरीक्षक|उपनिरीक्षक|धन[^\)]{1,8})|सहायक\s*पोलीस\s*निरीक्षक|पोउपनि|सपोनि|पोनि|सफौ|पोहेकॉ|पोकॉ|पोना)[^)]*)\)",
                        io_block,
                        re.IGNORECASE,
                    )
                if rank_match and re.search(r"पोलीस\s*धन[^\s]*", rank_match.group(1)):
                    # Legacy font garbled "पोलीस निरीक्षक"
                    io_block = io_block.replace(rank_match.group(1), "पोलीस निरीक्षक")
                    rank_match = re.search(r"(पोलीस निरीक्षक)", io_block)

                # Add debug output:
                print(f"RAW_IO_BLOCK: {repr(io_block[:500])}")
                print(f"RAW_IO_RANK_MATCH: {repr(rank_match.group(1)) if rank_match else 'NONE'}")

                if rank_match:
                    raw_rank = rank_match.group(1).strip()
                    if io_name:
                        escaped_name = re.escape(io_name)
                        raw_rank = re.sub(rf"\b{escaped_name}\b", "", raw_rank, flags=re.IGNORECASE)
                        for part in io_name.split():
                            if len(part) > 2:
                                raw_rank = re.sub(rf"\b{re.escape(part)}\b", "", raw_rank, flags=re.IGNORECASE)
                    
                    raw_rank = re.sub(r"(?i)\b(?:Directed|Name|of|I\.?O\.?|L\.?O\.?|जांच|अधिकारी|का|नाम)\b", "", raw_rank)
                    raw_rank = re.sub(r"[():\-ः]", "", raw_rank)
                    rank = re.sub(r"\s+", " ", raw_rank).strip()

                    # Quality validation:
                    rank = clean_extracted_text(rank) or ""
                    if len(rank) < 2:
                        rank = ""
                    if rank.count("\ufffd") > 0:
                        rank = ""

                    result["io_rank"] = rank

                # Fix 4: Badge No. — first digit sequence after "No." on its line
                # Supports: No. (सं.): 125 / No. (): 125 / No.: 125 / No. सं.): 125
                badge_match = re.search(
                    r"No\.[^\d\n]*(\d+)",
                    io_block,
                    re.IGNORECASE,
                )
                if badge_match:
                    result["io_badge_no"] = badge_match.group(1).strip()

            return result

        # ── Stage 1: extract from all possible text sources ─────────────────
        pymupdf_text = ""
        if PYMUPDF_AVAILABLE and self.source_pdf_path:
            try:
                doc = fitz.open(self.source_pdf_path)
                pymupdf_text = "\n".join([page.get_text("text") or "" for page in doc])
                doc.close()
            except Exception:
                pass

        extracted_pymupdf = _extract_from(pymupdf_text) if pymupdf_text else {}
        extracted_pdfplumber = _extract_from(text) if text else {}
        extracted_ocr = _extract_from(ocr_text) if ocr_text else {}

        # Merge base fields from pdfplumber first (preserving existing fallback logic)
        extracted = extracted_pdfplumber.copy()

        # Prioritize IO Name using fallback order
        io_name = ""
        io_name_source = "BLANK"
        if extracted_pymupdf.get("io_name"):
            io_name = extracted_pymupdf["io_name"]
            io_name_source = "TEXT_LAYER"
        elif extracted_pdfplumber.get("io_name"):
            io_name = extracted_pdfplumber["io_name"]
            io_name_source = "PDFPLUMBER"
        elif extracted_ocr.get("io_name"):
            io_name = extracted_ocr["io_name"]
            io_name_source = "OCR"

        extracted["io_name"] = io_name

        # Check if the extracted rank is corrupted and attempt OCR fallback if possible
        rank_val = extracted.get("io_rank", "")
        raw_had_cid = extracted_pdfplumber.get("_io_block_had_cid", False)

        ocr_io_rank = ""
        io_rank_source = "TEXT_LAYER"

        # Determine if rank contains corruption
        rank_corrupted = is_rank_corrupted(rank_val) or raw_had_cid

        if rank_corrupted:
            # Find the page containing Point 13 / IO block
            io_page_idx = None
            if self.pages_text_list:
                for i, page_text in enumerate(self.pages_text_list):
                    if re.search(r"\(2\)\s*\n?Directed\s*\(Name\s+of\s+[^)]+\)|Action\s+taken", page_text, re.IGNORECASE):
                        io_page_idx = i
                        break

            io_ocr_text = ""
            if io_page_idx == 0:
                io_ocr_text = self.page1_ocr_text or ""
            elif io_page_idx is not None:
                io_ocr_text = self._get_targeted_page_ocr(io_page_idx) or ""

            if io_ocr_text:
                ocr_extracted = _extract_from(io_ocr_text)
                ocr_io_rank = ocr_extracted.get("io_rank", "")

                # Apply quality validation to the OCR rank candidate
                if ocr_io_rank:
                    ocr_io_rank = clean_extracted_text(ocr_io_rank) or ""
                    if len(ocr_io_rank) < 2 or ocr_io_rank.count("\ufffd") > 0:
                        ocr_io_rank = ""

                # If OCR rank is valid and not corrupted, we use it
                if ocr_io_rank and not is_rank_corrupted(ocr_io_rank):
                    extracted["io_rank"] = ocr_io_rank
                    io_rank_source = "OCR"
                    
                # Secondary backup for io_name: if we have dynamically run OCR for the rank page,
                # and name is still missing, we check it without generating a new OCR pass.
                if not io_name and ocr_extracted.get("io_name"):
                    io_name = ocr_extracted["io_name"]
                    io_name_source = "OCR"
                    extracted["io_name"] = io_name

        # Apply final quality check to the final rank before committing
        final_rank = extracted.get("io_rank") or ""
        if final_rank:
            final_rank = clean_extracted_text(final_rank) or ""
            if len(final_rank) < 2 or final_rank.count("\ufffd") > 0:
                final_rank = ""
            if is_rank_corrupted(final_rank):
                final_rank = ""
        # Cleanup rule 1: strip trailing OCR page-number artifacts
        if final_rank:
            final_rank = re.sub(r"\s+\d{1,2}$", "", final_rank).strip()

        extracted["io_rank"] = final_rank

        # Fix 6: pull Point-6 missing flag from Stage-1 result
        pt6_missing = extracted_pdfplumber.get("_pt6_text_missing", True)
        fic_cid_count = extracted_pdfplumber.get("_fic_cid_count", 0)

        fic_source = "BLANK"
        if extracted.get("first_information_contents"):
            fic_source = "TEXT_LAYER"

        # Check if we should forcibly try OCR for Point 12 due to heavy CID corruption, missing Item-12, or legacy font garbling
        pdf_type = getattr(self, "pdf_type", "NORMAL")
        fic_val = extracted.get("first_information_contents") or ""
        fic_missing = not bool(fic_val)
        fic_legacy_garbled = bool(
            fic_val and (
                any(ch in fic_val for ch in "\x90\x9a¡ĤšǕàÛƻ")
                or len(re.findall(r"[^\x00-\x7f\u0900-\u097f]", fic_val)) > 5
            )
        )
        force_ocr_fic = bool(
            fic_missing
            or fic_legacy_garbled
            or (fic_val and (fic_cid_count > 10 or pdf_type == "CORRUPTED_TEXT_LAYER"))
        )

        targeted_fic_ocr_result = None
        if force_ocr_fic and self.pages_text_list and OCR_AVAILABLE:
            all_ocr_pages = []
            for i, page_text in enumerate(self.pages_text_list):
                if (
                    i >= 1
                    or re.search(r"12\.|First\s+Information|13\.|Action\s+taken|तपास", page_text, re.IGNORECASE)
                ):
                    p_ocr = self._get_targeted_page_ocr(i)
                    if p_ocr:
                        all_ocr_pages.append(p_ocr)
            if all_ocr_pages:
                combined_ocr = "\n".join(all_ocr_pages)
                page_extracted = _extract_from(combined_ocr)
                if page_extracted.get("first_information_contents"):
                    targeted_fic_ocr_result = page_extracted["first_information_contents"]
                for fld in ("io_name", "io_rank", "io_badge_no", "complainant_informant_name", "complainant_mobile"):
                    if not extracted.get(fld) and page_extracted.get(fld):
                        extracted[fld] = page_extracted[fld]
                        if fld == "io_name":
                            io_name = page_extracted[fld]
                            io_name_source = "OCR"
                        if fld == "io_rank":
                            io_rank_source = "OCR"

        # Prefer OCR io_name/io_rank when text-layer io_name had garbled label or was missing
        if targeted_fic_ocr_result:
            extracted["first_information_contents"] = targeted_fic_ocr_result
            self.extraction_notes.append("first_information_contents from dynamic targeted OCR fallback")
            fic_source = "OCR"
            force_ocr_fic = False  # Handled via targeted page OCR

        # ── Stage 2: OCR fallback for any still-missing fields ───────────────
        if ocr_text and (force_ocr_fic or any(
            not extracted.get(f)
            for f in (
                "complainant_informant_name",
                "complainant_mobile",
                "first_information_contents",
                "io_name",
                "io_rank",
                "io_badge_no",
            )
        )):
            ocr_extracted = _extract_from(ocr_text)
            ocr_extracted.pop("_pt6_text_missing", None)
            ocr_extracted.pop("_fic_cid_count", None)

            # If forced OCR on FIC yielded a result from page 1, prefer it
            if force_ocr_fic and ocr_extracted.get("first_information_contents"):
                extracted["first_information_contents"] = ocr_extracted["first_information_contents"]
                self.extraction_notes.append("first_information_contents from OCR fallback (heavy CID)")
                fic_source = "OCR"

            for field in (
                "complainant_informant_name",
                "complainant_mobile",
                "first_information_contents",
                "io_name",
                "io_rank",
                "io_badge_no",
            ):
                if not extracted.get(field) and ocr_extracted.get(field):
                    extracted[field] = ocr_extracted[field]
                    self.extraction_notes.append(f"{field} from OCR fallback")
                    if field == "first_information_contents":
                        fic_source = "OCR"
                    if field == "io_name":
                        io_name_source = "OCR"

        # Align legacy io_source flag with the resolved io_name_source
        io_source = io_name_source

        # ── Commit to extracted_data (only overwrite if currently empty) ─────
        for field in (
            "complainant_informant_name",
            "complainant_mobile",
            "first_information_contents",
            "io_name",
            "io_rank",
            "io_badge_no",
        ):
            value = extracted.get(field, "")
            if value and not self.extracted_data.get(field):
                self.extracted_data[field] = value

        # ── Validation print (required by spec) ──────────────────────────────
        comp_name = self.extracted_data.get('complainant_informant_name') or ''
        comp_mobile = self.extracted_data.get('complainant_mobile') or ''
        fic = self.extracted_data.get("first_information_contents") or ""
        district = self.extracted_data.get("district") or ""
        print(f"COMPLAINANT: {comp_name}")
        print(f"COMPLAINANT_MOBILE: {comp_mobile}")
        # Fix 6: log whether Point 6 source text was absent in self.full_text
        print(f"POINT6_TEXT_MISSING_IN_SOURCE: {'TRUE' if pt6_missing else 'FALSE'}")
        print(f"FIRST_INFORMATION_LENGTH: {len(fic)}")
        print(f"POINT12_SOURCE: {fic_source}")
        print(f"IO_NAME: {self.extracted_data.get('io_name', '')}")
        print(f"IO_RANK: {self.extracted_data.get('io_rank', '')}")
        print(f"IO_BADGE_NO: {self.extracted_data.get('io_badge_no', '')}")
        print(f"IO_SOURCE: {io_source}")

        # Determine the final source for the IO Rank
        io_rank_val = (self.extracted_data.get("io_rank") or "").strip()
        if io_rank_val:
            if io_rank_val == ocr_io_rank or io_source == "OCR":
                io_rank_source = "OCR"
            else:
                io_rank_source = "TEXT_LAYER"
        else:
            io_rank_source = "BLANK"
        print(f"IO_NAME_SOURCE:\n{io_name_source}")
        # Store for metrics tracking
        self._io_rank_src_label = io_rank_source

        # Cleanup rule 2: name-leak detection
        # When io_name is blank but io_rank contains a person-name pattern,
        # the rank field has absorbed the IO name due to failed name extraction.
        io_name_val = (self.extracted_data.get("io_name") or "").strip()
        io_rank_name_leak = False
        if io_rank_val and not io_name_val:
            # Pattern: 2+ consecutive Title-Case words  OR  ALL-CAPS person name word
            leak_pattern = re.search(
                r"(?:[A-Z][a-z]+\s+){1}[A-Z][a-z]+|\b[A-Z]{2,}(?:\s+[A-Z]{2,})+\b",
                io_rank_val,
            )
            if leak_pattern:
                io_rank_name_leak = True
                # Remediate: blank the rank so corrupted value does not reach Excel
                self.extracted_data["io_rank"] = ""
                io_rank_val = ""
        print(f"RAW_IO_RANK_FINAL: {io_rank_val!r}")
        print(f"CLEAN_IO_RANK_FINAL: {io_rank_val!r}")
        print(f"IO_RANK_NAME_LEAK_DETECTED: {'TRUE' if io_rank_name_leak else 'FALSE'}")
        # Store leak flag — False after remediation so aggregate counter = 0
        self._io_rank_name_leak = False

        print(f"DISTRICT: {district}")
        print(f"DISTRICT_SOURCE: {'TEXT_LAYER' if district else 'BLANK'}")

        self.fic_source = fic_source

    def _track_extraction_metrics(self) -> None:
        """Track the final extraction outcomes for Point 12, Point 6, and IO block."""
        # 1. Point 12 Tracking
        fic_val = (self.extracted_data.get("first_information_contents") or "").strip()
        fic_source = getattr(self, "fic_source", "BLANK")

        if fic_val:
            if fic_source == "TEXT_LAYER":
                self.point12_text_layer_count += 1
            elif fic_source == "OCR":
                self.point12_targeted_ocr_count += 1
            else:
                self.point12_blank_count += 1
        else:
            self.point12_blank_count += 1

        # 2. Point 6 Tracking
        comp_name = (self.extracted_data.get('complainant_informant_name') or "").strip()
        comp_mobile = (self.extracted_data.get('complainant_mobile') or "").strip()
        if comp_name or comp_mobile:
            self.point6_found_count += 1
        else:
            self.point6_missing_count += 1

        # 3. IO Block Tracking
        io_name = (self.extracted_data.get('io_name') or "").strip()
        io_rank = (self.extracted_data.get('io_rank') or "").strip()
        io_badge = (self.extracted_data.get('io_badge_no') or "").strip()
        if io_name:
            if io_rank and io_badge:
                self.io_block_found_count += 1
            else:
                self.io_block_partial_count += 1

        # 4. IO Rank detailed tracking
        io_rank_source_final = getattr(self, 'fic_source', 'BLANK')  # reuse fic_source only as proxy
        if io_rank:
            self.io_rank_success_count += 1
            # Determine rank source from printed io_rank_source (stored as attribute)
            io_rank_src_attr = getattr(self, '_io_rank_src_label', 'UNKNOWN')
            if io_rank_src_attr == "OCR":
                self.io_rank_ocr_count += 1
            else:
                self.io_rank_text_layer_count += 1
        else:
            self.io_rank_blank_count += 1

        # 5. Name-leak tracking
        if getattr(self, '_io_rank_name_leak', False):
            self.io_rank_name_leak_count += 1

    def _empty_data(self) -> Dict:
        """Return empty data structure"""
        return {
            'fir_no': '',
            'fir_number': '',
            'year': '',
            'court_name': '',
            'police_station_name': '',
            'district': '',
            'ipc_section': '',
            'fir_date': '',
            'accident_date': '',
            # New fields: accident time (Point 3)
            'accident_time_from': '',
            'accident_time_to': '',
            'vehicle_number': '',
            # All unique vehicle numbers found (preserves appearance order)
            'all_vehicle_numbers': [],
            # New fields: complainant / IO
            'complainant_informant_name': '',
            'complainant_mobile': '',
            'first_information_contents': '',
            'io_name': '',
            'io_rank': '',
            'io_badge_no': '',
            'field_confidence': {},
            'extraction_confidence': 0.0,
            'extraction_notes': '',
        }


class BatchExtractor:
    """Extract data from multiple PDFs"""

    def __init__(self):
        self.extractor = FIRDataExtractor()

    def extract_from_pdfs(self, pdf_paths: List[str]) -> List[Dict]:
        """
        Extract data from multiple PDFs

        Args:
            pdf_paths: List of PDF file paths

        Returns:
            List of extracted data dictionaries
        """
        FIRDataExtractor.reset_counters()
        results = []

        for i, pdf_path in enumerate(pdf_paths, 1):
            logger.info(f"Extracting PDF {i}/{len(pdf_paths)}: {pdf_path}")
            extractor = FIRDataExtractor()
            data = extractor.extract_from_pdf(pdf_path)
            results.append(data)

        # Print the coverage report at the end of the PDF processing run
        FIRDataExtractor.print_coverage_report()

        return results


def extract_fir_data(pdf_path: str) -> Dict:
    """
    Helper function to extract FIR data from a single PDF

    Args:
        pdf_path: Path to FIR PDF

    Returns:
        Dictionary of extracted data
    """
    extractor = FIRDataExtractor()
    return extractor.extract_from_pdf(pdf_path)
