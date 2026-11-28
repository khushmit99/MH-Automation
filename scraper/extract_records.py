"""
extract_records.py – FIR results table extraction for MH-Automation.

CONFIRMED from live inspection (search: AHILYANAGAR + AHILYANAGAR CAMP PS, Jan 2024):

Table ID  : ContentPlaceHolder1_gdvDeadBody  (class="GridTable")
  - First tbody row is a HEADER ROW (contains <th> elements) — skip it
  - Data rows start from tbody row index 1

Confirmed columns (10 columns):
  0: Sr. No.           → span id: gdvDeadBody_lblSrNo_{idx}
  1: State             → span id: gdvDeadBody_Label1_{idx}
  2: District          → span id: gdvDeadBody_Label2_{idx}
  3: Police Station    → span id: gdvDeadBody_Label4_{idx}
  4: Year              → span id: gdvDeadBody_lblRegYear_{idx}
  5: FIR No.           → span id: gdvDeadBody_Label7_{idx}       (numeric only, e.g. "86")
  6: Registration Date → span id: gdvDeadBody_Label6_{idx}       (DD/MM/YYYY HH:MM:SS)
  7: FIR No (formatted)→ span id: gdvDeadBody_lblFirSrNoYear_{idx} (e.g. "0086/2024")
  8: Sections          → span id: gdvDeadBody_lblseccd_{idx}     (Hindi text preserved)
  9: Download          → input[type='submit'] id: gdvDeadBody_btnDownload_{idx}

Row alternation: class="alternateRow" on every other data row (cosmetic only).
Sections are in Hindi (Devanagari) — preserved as-is.
"""
import logging
from datetime import datetime
from playwright.async_api import Page

logger = logging.getLogger("mh_automation")

# Confirmed table selector from live inspection
RESULTS_TABLE_ID = "ContentPlaceHolder1_gdvDeadBody"
RESULTS_TABLE_SEL = f"#{RESULTS_TABLE_ID}"


async def extract_fir_records(page: Page, settings: dict) -> list[dict]:
    """
    Extract all FIR records from the current results page.
    Returns a list of dicts, one per FIR row.

    Uses the confirmed table ID #ContentPlaceHolder1_gdvDeadBody.
    The first tbody row is a header row (th elements) — always skipped.
    """
    # Verify table is present
    tbl_sel = settings.get("scraping", {}).get("results_table", RESULTS_TABLE_SEL)
    cnt = await page.locator(tbl_sel).count()
    if cnt == 0:
        # Fallback: look for the table by class
        cnt = await page.locator("table.GridTable").count()
        if cnt > 0:
            tbl_sel = "table.GridTable"
            logger.info(f"Results table found via class: {tbl_sel}")
        else:
            logger.warning(f"Results table not found: {tbl_sel}")
            return []

    logger.info(f"Extracting from table: {tbl_sel}")

    # Count rows in tbody
    all_rows = await page.locator(f"{tbl_sel} tbody tr").all()
    logger.info(f"Total tbody rows (including header row): {len(all_rows)}")

    records = []
    data_idx = 0  # 0-based index for the confirmed span ID pattern

    for row_num, row in enumerate(all_rows):
        # Skip the first row — it's the header row (contains <th> not <td>)
        th_count = await row.locator("th").count()
        if th_count > 0:
            logger.debug(f"Row[{row_num}] is header row — skipping")
            continue

        td_count = await row.locator("td").count()
        if td_count == 0:
            continue  # Empty or separator row

        try:
            record = await _extract_row(page, row, tbl_sel, data_idx)
            if record:
                records.append(record)
            data_idx += 1

        except Exception as ex:
            logger.warning(f"Error extracting row[{row_num}]: {ex}")
            data_idx += 1
            continue

    logger.info(f"Records extracted from page: {len(records)}")
    return records


async def _extract_row(page: Page, row, tbl_sel: str, data_idx: int) -> dict | None:
    """Extract a single FIR row using confirmed span IDs."""
    prefix = "ContentPlaceHolder1_gdvDeadBody"

    async def span_text(span_id: str) -> str:
        """Get inner text of a span by its full ID."""
        el = page.locator(f"#{span_id}")
        cnt = await el.count()
        if cnt == 0:
            # Fallback: get from row cells
            return ""
        return (await el.inner_text()).strip()

    # Extract all cell text as fallback
    cells = await row.locator("td").all()
    cell_texts = []
    for c in cells:
        cell_texts.append((await c.inner_text()).strip())

    def cell(idx: int) -> str:
        return cell_texts[idx] if idx < len(cell_texts) else ""

    # Try span IDs first (more reliable), fall back to cell position
    sr_no             = await span_text(f"{prefix}_lblSrNo_{data_idx}")          or cell(0)
    state             = await span_text(f"{prefix}_Label1_{data_idx}")           or cell(1)
    district          = await span_text(f"{prefix}_Label2_{data_idx}")           or cell(2)
    police_station    = await span_text(f"{prefix}_Label4_{data_idx}")           or cell(3)
    year              = await span_text(f"{prefix}_lblRegYear_{data_idx}")       or cell(4)
    fir_num_raw       = await span_text(f"{prefix}_Label7_{data_idx}")           or cell(5)
    reg_date          = await span_text(f"{prefix}_Label6_{data_idx}")           or cell(6)
    fir_formatted     = await span_text(f"{prefix}_lblFirSrNoYear_{data_idx}")   or cell(7)
    sections          = await span_text(f"{prefix}_lblseccd_{data_idx}")         or cell(8)

    # Skip rows with no meaningful FIR data
    if not fir_num_raw and not fir_formatted:
        return None

    # Extract download info
    dl_info = await _extract_download_info(row, page, prefix, data_idx)

    record = {
        "sr_no":             sr_no,
        "website_row_index": data_idx,
        "state":             state,
        "district":          district,
        "police_station":    police_station,
        "year":              year,
        "fir_number":        fir_num_raw,        # Numeric only: "86"
        "fir_formatted":     fir_formatted,       # With year: "0086/2024"
        "registration_date": reg_date,            # DD/MM/YYYY HH:MM:SS
        "sections":          sections.strip(),     # Hindi text, preserved
        "download_info":     dl_info,
        "discovered_at":     datetime.now().isoformat(),
    }
    return record


async def _extract_download_info(row, page: Page, prefix: str, data_idx: int) -> dict:
    """
    Extract download button info for the row.

    Confirmed: Download = input[type='submit'] with:
      id   = ContentPlaceHolder1_gdvDeadBody_btnDownload_{data_idx}
      name = ctl00$ContentPlaceHolder1$gdvDeadBody$ctl{data_idx+2+1}$btnDownload
             (ctl numbering: ctl01=header, ctl02=row0, ctl03=row1, ...)
             Actually: ctl03 for first data row (data_idx=0)

    When clicked, this button performs an ASP.NET postback.
    The postback mechanism (new tab, download, redirect) is determined in
    link_identifier.py by actually clicking the button.
    """
    btn_id = f"{prefix}_btnDownload_{data_idx}"
    btn_el = page.locator(f"#{btn_id}")
    cnt = await btn_el.count()

    if cnt > 0:
        name = await btn_el.get_attribute("name") or ""
        return {
            "type":      "form_submit",
            "mechanism": "asp_net_postback",
            "button_id": btn_id,
            "button_name": name,
            "notes":     "ASP.NET GridView submit button — click to trigger postback download",
        }

    # Fallback: look for any submit button in the row
    submit_btns = await row.locator("input[type='submit']").all()
    if submit_btns:
        btn = submit_btns[0]
        name = await btn.get_attribute("name") or ""
        bid  = await btn.get_attribute("id") or ""
        return {
            "type":        "form_submit",
            "mechanism":   "asp_net_postback",
            "button_id":   bid,
            "button_name": name,
            "notes":       "ASP.NET GridView submit button (fallback)",
        }

    return {"type": "unknown", "mechanism": None, "button_id": None}


async def get_total_records_info(page: Page) -> dict:
    """
    Try to read pagination / total records info from the page.
    Returns {"current_page": ..., "total_pages": ..., "total_records": ...}
    """
    info = {"current_page": 1, "total_pages": 1, "total_records": 0, "raw": ""}

    # Try page number field for custom pagination
    pn_sel = "#ContentPlaceHolder1_ucGridRecordView_txtPageNumber"
    if await page.locator(pn_sel).count() > 0:
        try:
            val = await page.locator(pn_sel).input_value()
            if val.strip():
                info["current_page"] = int(val.strip())
        except Exception:
            pass

    # Try any record count label
    for sel in ["*[id*='lblTotal']", "*[id*='recordCount']", "*[id*='lblCount']",
                ".dataTables_info", "*[id*='total']"]:
        cnt = await page.locator(sel).count()
        if cnt:
            try:
                txt = (await page.locator(sel).first.inner_text()).strip()
                if txt:
                    info["raw"] = txt
                    break
            except Exception:
                pass

    return info
