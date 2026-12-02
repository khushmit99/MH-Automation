"""
Excel report generation.

Two writer modes:
  - LiveExcelWriter : crash-safe, appends one row at a time and saves immediately.
  - ExcelReportWriter / BatchExcelWriter / create_fir_excel_report : legacy batch API,
    kept fully intact for backward-compatibility.
"""
import logging
import re
import time
import traceback
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
from openpyxl import load_workbook, Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from mp_extractor.calculations import calculate_delay_days, format_date_for_excel
from mp_extractor.config import EXCEL_COLUMNS, EXCEL_OUTPUT_FILE
from mp_extractor.pdf_namer import generate_pdf_name

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers (shared by both live and batch writers)
# ---------------------------------------------------------------------------

def _safe_string(data: Dict, key: str) -> str:
    value = data.get(key, "")
    return "" if value is None else str(value).strip()


def _excel_fir_no(fir_data: Dict) -> str:
    fir_no = _safe_string(fir_data, "fir_no")
    if "/" in fir_no:
        return fir_no

    fir_number = _safe_string(fir_data, "fir_number") or fir_no
    year = _safe_string(fir_data, "year")
    if fir_number and year:
        return f"{fir_number}/{year}"
    return fir_number


def _build_row_dict(fir_data: Dict, source_link: str, row_number: int) -> Dict:
    """Build the Excel row dictionary from FIR data. Pure data — no workbook IO."""
    fir_date = _safe_string(fir_data, "fir_date")
    accident_date = _safe_string(fir_data, "accident_date")
    delay_days = calculate_delay_days(fir_date, accident_date)

    contents = _safe_string(fir_data, "first_information_contents")
    if contents:
        contents = re.sub(r"\s*\n\s*", " ", contents)
        contents = re.sub(r"\s{2,}", " ", contents)
        contents = contents.strip()

    # Extract all detected vehicle numbers while preserving order and primary vehicle
    all_vehicles = fir_data.get("all_vehicle_numbers") or []
    clean_vehicles = []
    seen = set()
    for v in all_vehicles:
        v_str = str(v).strip()
        if v_str and v_str.upper() not in ("", "NA", "NONE") and v_str.upper() not in seen:
            seen.add(v_str.upper())
            clean_vehicles.append(v_str)

    primary_vehicle = _safe_string(fir_data, "vehicle_number")

    if clean_vehicles:
        if primary_vehicle and primary_vehicle.upper() not in ("", "NA", "NONE"):
            for i, cv in enumerate(clean_vehicles):
                if cv.upper() == primary_vehicle.upper():
                    clean_vehicles.pop(i)
                    break
            clean_vehicles.insert(0, primary_vehicle)

        v1 = clean_vehicles[0] if len(clean_vehicles) > 0 else (primary_vehicle or "NA")
        v2 = clean_vehicles[1] if len(clean_vehicles) > 1 else ""
        v3 = clean_vehicles[2] if len(clean_vehicles) > 2 else ""
    else:
        v1 = primary_vehicle or "NA"
        v2 = ""
        v3 = ""

    return {
        "No.": row_number,
        "Court Name": _safe_string(fir_data, "court_name"),
        "Police Station Name": _safe_string(fir_data, "police_station_name"),
        "FIR No.": _excel_fir_no(fir_data),
        "Vehicle Number": v1,
        "Vehicle Number 2": v2,
        "Vehicle Number 3": v3,
        "IPC Under Section": _safe_string(fir_data, "ipc_section"),
        "FIR Date": format_date_for_excel(fir_date),
        "accident date": format_date_for_excel(accident_date),
        "Delay Day": delay_days if delay_days is not None else "",
        "Hyper Link": source_link or "",
        "PDF Name (auto)": fir_data.get("auto_name") or generate_pdf_name(fir_data),
        "thana": _safe_string(fir_data, "police_station_name"),
        "dist": _safe_string(fir_data, "court_name"),
        "First Information Contents": contents,
        "IO Name": _safe_string(fir_data, "io_name"),
        "IO Rank": _safe_string(fir_data, "io_rank"),
        "IO Badge No": _safe_string(fir_data, "io_badge_no"),
    }


# ---------------------------------------------------------------------------
# Formatting helpers (applied once when workbook is first created)
# ---------------------------------------------------------------------------

_TARGET_WIDTHS = {
    "No.": 5,
    "Court Name": 16,
    "Police Station Name": 18,
    "FIR No.": 14,
    "Vehicle Number": 16,
    "Vehicle Number 2": 16,
    "Vehicle Number 3": 16,
    "IPC Under Section": 16,
    "FIR Date": 12,
    "accident date": 12,
    "Delay Day": 10,
    "Hyper Link": 12,
    "PDF Name (auto)": 42,
    "thana": 14,
    "dist": 14,
    "First Information Contents": 120,
    "IO Name": 24,
    "IO Rank": 18,
    "IO Badge No": 14,
}

_HEADER_FILL = PatternFill(start_color="FFF200", end_color="FFF200", fill_type="solid")
_HEADER_FONT = Font(color="000000", bold=True, size=11)
_HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)
_CELL_ALIGN = Alignment(horizontal="left", vertical="top", wrap_text=True)
_BORDER = Border(
    left=Side(style="thin"),
    right=Side(style="thin"),
    top=Side(style="thin"),
    bottom=Side(style="thin"),
)
_LINK_FONT = Font(color="0563C1", underline="single")
_LINK_ALIGN = Alignment(horizontal="center", vertical="center")


def _apply_header_formatting(worksheet, all_columns: List[str]) -> None:
    """Apply yellow header, freeze pane, column widths, auto-filter. Called once."""
    for cell in worksheet[1]:
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = _HEADER_ALIGN
        cell.border = _BORDER

    worksheet.row_dimensions[1].height = 34
    worksheet.freeze_panes = "A2"

    # Column widths
    header_vals = {cell.value: cell.column_letter for cell in worksheet[1]}
    widths = dict(_TARGET_WIDTHS)
    for col in all_columns:
        if col not in widths:
            widths[col] = 16  # default for dynamic vehicle columns
    for name, width in widths.items():
        letter = header_vals.get(name)
        if letter:
            worksheet.column_dimensions[letter].width = width

    worksheet.auto_filter.ref = worksheet.dimensions


def _style_data_row(worksheet, row_idx: int, all_columns: List[str]) -> None:
    """Apply border/alignment/hyperlink/row-height to a single data row."""
    row_cells = list(worksheet.iter_rows(min_row=row_idx, max_row=row_idx))[0]

    fic_col_idx = None
    link_col_idx = None
    for i, col_name in enumerate(all_columns):
        if col_name == "First Information Contents":
            fic_col_idx = i
        if col_name == "Hyper Link":
            link_col_idx = i

    for cell in row_cells:
        cell.border = _BORDER
        cell.alignment = _CELL_ALIGN

    # Row height based on First Information Contents length
    if fic_col_idx is not None and fic_col_idx < len(row_cells):
        fic_val = row_cells[fic_col_idx].value
        if fic_val and isinstance(fic_val, str):
            num_lines = (len(fic_val) // 120) + 1
            worksheet.row_dimensions[row_idx].height = max(15, num_lines * 15)

    # Hyperlink
    if link_col_idx is not None and link_col_idx < len(row_cells):
        link_cell = row_cells[link_col_idx]
        if link_cell.value and isinstance(link_cell.value, str):
            url = link_cell.value
            if url.startswith("http"):
                link_cell.hyperlink = url
            link_cell.value = "FIR"
            link_cell.font = _LINK_FONT
            link_cell.alignment = _LINK_ALIGN


# ---------------------------------------------------------------------------
# LiveExcelWriter — crash-safe, one-row-at-a-time writer
# ---------------------------------------------------------------------------

class LiveExcelWriter:
    """
    Crash-safe Excel writer that appends one FIR row at a time and saves
    the workbook to disk immediately after each append.

    Usage:
        writer = LiveExcelWriter(output_file)
        writer.open()                          # call once before the loop
        writer.append_fir(fir_data, link)      # call after each successful FIR
        writer.close()                         # call at end of run (optional)

    The workbook is created (with headers + formatting) the first time ``open()``
    is called on a non-existent file. If the file already exists the writer
    opens it and continues appending from where it left off.
    """

    def __init__(self, output_file: Path):
        self.output_file = Path(output_file).resolve()
        self.output_file.parent.mkdir(parents=True, exist_ok=True)
        self._wb: Optional[Workbook] = None
        self._ws = None
        self._all_columns: List[str] = []   # header order actually on disk
        self._row_count: int = 0            # data rows written this session
        self._existing_keys: set[tuple[str, str, str]] = set()
        self._existing_auto_names: set[str] = set()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def open(self) -> None:
        """Open (or create) the workbook. Call once before the processing loop."""
        if self.output_file.exists() and self.output_file.stat().st_size > 0:
            self._open_existing()
        else:
            self._create_new()

    def append_fir(self, fir_data: Dict, source_link: str) -> bool:
        """
        Build a row from *fir_data* + *source_link*, append it to the workbook,
        and save immediately.  Returns True on success, False on failure.
        """
        if self._wb is None:
            logger.error("[LIVE EXCEL] append_fir called before open()")
            return False

        t0 = time.monotonic()
        try:
            next_row_no = self._ws.max_row  # header is row 1, so max_row = data rows + 1
            row_dict = _build_row_dict(fir_data, source_link, next_row_no)
            auto_name_val = str(row_dict.get("PDF Name (auto)") or "").strip()
            fir_data["auto_name"] = auto_name_val

            dedup_key = (
                str(row_dict.get("Court Name", "")).strip().upper(),
                str(row_dict.get("Police Station Name", "")).strip().upper(),
                str(row_dict.get("FIR No.", "")).strip().upper(),
            )
            auto_key = auto_name_val.upper()
            if (dedup_key[2] and dedup_key in self._existing_keys) or (
                auto_key and auto_key in self._existing_auto_names
            ):
                logger.warning(
                    "[LIVE EXCEL] Duplicate FIR skipped (already in workbook): %s | %s",
                    row_dict.get("FIR No.", "?"),
                    auto_name_val,
                )
                return True

            # Build the values tuple in the exact column order stored in _all_columns
            values = []
            for col in self._all_columns:
                values.append(row_dict.get(col, ""))

            # Append the data row to worksheet
            self._ws.append(values)
            new_row_idx = self._ws.max_row

            # Style the new row
            _style_data_row(self._ws, new_row_idx, self._all_columns)

            # Update auto-filter to cover new dimensions
            self._ws.auto_filter.ref = self._ws.dimensions

            self._row_count += 1

            # ── Atomic-style save ────────────────────────────────────────────
            self._save_workbook()
            if dedup_key[2]:
                self._existing_keys.add(dedup_key)
            if auto_key:
                self._existing_auto_names.add(auto_key)

            elapsed = time.monotonic() - t0
            fir_no = row_dict.get("FIR No.") or fir_data.get("fir_no", "?")
            auto_name = auto_name_val or "?"
            total_rows = new_row_idx - 1  # subtract header row

            print(
                "\n" + "=" * 40 + "\n"
                "EXCEL AUTO SAVE\n"
                "----------------------------------------\n"
                f"FIR:\n{fir_no}\n\n"
                f"Auto Name:\n{auto_name}\n\n"
                f"Rows Written:\n{total_rows}\n\n"
                f"Workbook:\n{self.output_file}\n\n"
                f"Workbook Saved:\nYES\n\n"
                f"Time:\n{elapsed:.2f} sec\n"
                "=" * 40
            )
            logger.info(
                "[LIVE EXCEL] Saved FIR %s | Auto Name: %s | Rows: %d | %.2fs",
                fir_no, auto_name, total_rows, elapsed,
            )
            return True

        except Exception:
            full_tb = traceback.format_exc()
            logger.error("[LIVE EXCEL] SAVE FAILED:\n%s", full_tb)
            print(f"\n[LIVE EXCEL ERROR] Save failed — full traceback:\n{full_tb}")
            return False

    def save(self) -> None:
        """Public save/flush wrapper around atomic _save_workbook()."""
        if self._wb is not None:
            self._save_workbook()

    def close(self) -> None:
        """Finalise and release the workbook (optional – safe to skip on crash)."""
        if self._wb is not None:
            try:
                self._wb.close()
            except Exception:
                pass
            self._wb = None
            self._ws = None

    @property
    def rows_written(self) -> int:
        """Total data rows currently on disk (header row excluded)."""
        if self._ws is None:
            return 0
        return max(self._ws.max_row - 1, 0)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _create_new(self) -> None:
        """Create a brand-new workbook with headers and formatting."""
        wb = Workbook()
        ws = wb.active
        ws.title = "FIR Report"

        # Base columns (no dynamic vehicle extras at creation time)
        cols = list(EXCEL_COLUMNS)
        self._all_columns = cols

        ws.append(cols)
        _apply_header_formatting(ws, cols)

        self._wb = wb
        self._ws = ws
        self._save_workbook()
        logger.info("[LIVE EXCEL] Created new workbook: %s", self.output_file)

    def _open_existing(self) -> None:
        """Open existing workbook and read the column layout from row 1."""
        try:
            wb = load_workbook(self.output_file)
        except Exception as exc:
            full_tb = traceback.format_exc()
            logger.error("[LIVE EXCEL] Cannot open existing workbook: %s\n%s", exc, full_tb)
            raise

        ws = wb.active
        # Read header row to discover column order (may include dynamic vehicle cols)
        header = [cell.value for cell in ws[1]]
        self._all_columns = header
        self._wb = wb
        self._ws = ws

        self._existing_keys.clear()
        self._existing_auto_names.clear()
        col_idx = {str(name): idx for idx, name in enumerate(header) if name is not None}
        c_court = col_idx.get("Court Name")
        c_ps = col_idx.get("Police Station Name")
        c_fir = col_idx.get("FIR No.")
        c_auto = col_idx.get("PDF Name (auto)")
        for row_vals in ws.iter_rows(min_row=2, values_only=True):
            court = str(row_vals[c_court]).strip().upper() if c_court is not None and row_vals[c_court] else ""
            ps = str(row_vals[c_ps]).strip().upper() if c_ps is not None and row_vals[c_ps] else ""
            fir_no = str(row_vals[c_fir]).strip().upper() if c_fir is not None and row_vals[c_fir] else ""
            auto_nm = str(row_vals[c_auto]).strip().upper() if c_auto is not None and row_vals[c_auto] else ""
            if fir_no:
                self._existing_keys.add((court, ps, fir_no))
            if auto_nm:
                self._existing_auto_names.add(auto_nm)

        existing_rows = max(ws.max_row - 1, 0)
        logger.info(
            "[LIVE EXCEL] Opened existing workbook: %s | %d existing rows | cols: %s",
            self.output_file, existing_rows, len(header),
        )

    def _save_workbook(self) -> None:
        """
        Save workbook to a temp file then rename — provides atomic-style
        save on the same volume so a mid-write crash does not corrupt the file.
        """
        tmp = self.output_file.with_suffix(".tmp.xlsx")
        self._wb.save(str(tmp))
        # On Windows replace() is atomic at the filesystem level if same drive
        tmp.replace(self.output_file)


# ---------------------------------------------------------------------------
# Legacy batch API — kept 100% identical to original
# ---------------------------------------------------------------------------

class ExcelReportWriter:
    """Creates and manages Excel reports (legacy batch API)."""

    def __init__(self, output_file: Path = None):
        self.output_file = output_file or EXCEL_OUTPUT_FILE
        self.output_file.parent.mkdir(exist_ok=True)
        self.rows = []

    def add_fir_row(self, fir_data: Dict, source_link: str, row_number: int = None) -> None:
        try:
            row = _build_row_dict(fir_data, source_link, row_number or len(self.rows) + 1)
            self.rows.append(row)
            logger.info("Added FIR row: %s", fir_data.get("fir_no", "UNKNOWN"))
        except Exception as exc:
            logger.error("Error adding FIR row: %s", exc)

    def create_excel_report(self) -> bool:
        try:
            if not self.rows:
                logger.warning("No FIR data to write to Excel")
                return False

            from config import EXCEL_COLUMNS
            base_cols = list(EXCEL_COLUMNS)

            df = pd.DataFrame(self.rows)
            df = df.reindex(columns=base_cols, fill_value="")

            logger.info("Writing %d FIR records to Excel", len(self.rows))
            df.to_excel(self.output_file, sheet_name="FIR Report", index=False)
            self._format_excel(self.output_file)

            logger.info("Excel report created successfully: %s", self.output_file)
            return True
        except Exception as exc:
            full_tb = traceback.format_exc()
            logger.error("Error creating Excel report: %s\nFull traceback:\n%s", exc, full_tb)
            print(f"\n[EXCEL ERROR] Error creating Excel report: {exc}\nFull traceback:\n{full_tb}")
            return False

    def _format_excel(self, excel_file: Path) -> None:
        try:
            workbook = load_workbook(excel_file)
            worksheet = workbook.active

            header_fill = PatternFill(start_color="FFF200", end_color="FFF200", fill_type="solid")
            header_font = Font(color="000000", bold=True, size=11)
            header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell_alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            border = Border(
                left=Side(style="thin"),
                right=Side(style="thin"),
                top=Side(style="thin"),
                bottom=Side(style="thin"),
            )

            for cell in worksheet[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = header_alignment
                cell.border = border

            for row in worksheet.iter_rows(min_row=2, max_row=worksheet.max_row):
                for cell in row:
                    cell.border = border
                    cell.alignment = cell_alignment

            target_widths = dict(_TARGET_WIDTHS)

            header_vals = {cell.value: cell.column_letter for cell in worksheet[1]}

            for header_name, width in target_widths.items():
                col_letter = header_vals.get(header_name)
                if col_letter:
                    worksheet.column_dimensions[col_letter].width = width

            worksheet.row_dimensions[1].height = 34
            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions

            # Determine the column index for 'First Information Contents' dynamically
            fic_col_idx = None
            for cell in worksheet[1]:
                if cell.value == "First Information Contents":
                    fic_col_idx = cell.column - 1  # 0-based index for row tuple
                    break

            for row in worksheet.iter_rows(min_row=2, max_row=worksheet.max_row):
                # Dynamically calculate row height based on content in 'First Information Contents'
                if fic_col_idx is not None and fic_col_idx < len(row):
                    fic_cell = row[fic_col_idx]
                    if fic_cell.value and isinstance(fic_cell.value, str):
                        content_length = len(fic_cell.value)
                        # Approximate lines needed based on column width 120
                        num_lines = (content_length // 120) + 1
                        # Base height 15 points per line, add padding
                        calculated_height = max(15, num_lines * 15)
                        worksheet.row_dimensions[row[0].row].height = calculated_height

                # Hyperlink column: find 'Hyper Link' column dynamically
                if not hasattr(self, '_link_col_idx_cache'):
                    self._link_col_idx_cache = None
                    for hcell in worksheet[1]:
                        if hcell.value == "Hyper Link":
                            self._link_col_idx_cache = hcell.column - 1
                            break
                link_col_idx = self._link_col_idx_cache

                if link_col_idx is not None and link_col_idx < len(row):
                    link_cell = row[link_col_idx]
                    if link_cell.value and isinstance(link_cell.value, str):
                        if link_cell.value.startswith("http"):
                            link_cell.hyperlink = link_cell.value
                            link_cell.value = "FIR"
                            link_cell.font = Font(color="0563C1", underline="single")
                        else:
                            link_cell.value = "FIR"
                            link_cell.font = Font(color="0563C1", underline="single")
                        link_cell.alignment = Alignment(horizontal="center", vertical="center")

            workbook.save(excel_file)
            logger.info("Excel file formatted successfully")
        except Exception as exc:
            full_tb = traceback.format_exc()
            logger.error("Error formatting Excel file: %s\nFull traceback:\n%s", exc, full_tb)
            print(f"\n[EXCEL FORMAT ERROR] Error formatting Excel: {exc}\nFull traceback:\n{full_tb}")

    def get_row_count(self) -> int:
        return len(self.rows)


class BatchExcelWriter:
    """Write multiple FIR records to Excel in batch."""

    def __init__(self, output_file: Path = None):
        self.writer = ExcelReportWriter(output_file)

    def add_multiple_firs(self, fir_records: List[Dict], source_links: List[str]) -> bool:
        if len(fir_records) != len(source_links):
            logger.error("Mismatch: %d FIR records vs %d links", len(fir_records), len(source_links))
            return False

        for idx, (fir_data, link) in enumerate(zip(fir_records, source_links), 1):
            self.writer.add_fir_row(fir_data, link, idx)

        return self.writer.create_excel_report()


def create_fir_excel_report(
    fir_records: List[Dict],
    source_links: List[str],
    output_file: Path = None,
) -> bool:
    writer = BatchExcelWriter(output_file)
    return writer.add_multiple_firs(fir_records, source_links)
