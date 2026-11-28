# MH-Automation

**Maharashtra Police FIR Discovery Automation – Phase 1**

Independently built automation for discovering and cataloguing Published FIRs from the Maharashtra Police citizen portal.

## Important

This project is completely independent. It does **not** share code, databases, configuration, or progress files with any other state automation.

---

## Quick Start

```bash
# Install dependencies
pip install -r requirements.txt
python -m playwright install chromium

# Run controlled test (recommended first run)
python main.py --test

# Run single-FIR PDF download test (MATCH record only, headed browser)
python main.py --download-test

# Single-district / station batch run with custom date range
python main.py --pipeline --district "AHILYANAGAR" --station "AHILYANAGAR CAMP POLICE STATION" --date-from "01/08/2024" --date-to "31/08/2024"

# Run individual stages
python main.py --download --district "AHILYANAGAR" --limit 5
python main.py --validate-pdfs
python main.py --extract

# Show all CLI flags
python main.py --help
```

## Transferring to Another Windows PC

1. Copy the entire `MH-Automation\` folder to the target Windows PC (Python 3.10+ installed).
2. Double-click or run `setup.bat` (creates `.venv`, installs dependencies and Playwright Chromium, preserves any existing `data/`, `downloads/`, `output/`).
3. Run `run.bat` for the full pipeline, or `run.bat --district "AHILYANAGAR" --date-from "01/08/2024" --date-to "31/08/2024"` for a filtered batch run.

---

## Project Structure

```
MH-Automation/
├── config/
│   └── settings.json          # All selectors, URLs, timeouts, paths
├── scraper/
│   ├── __init__.py
│   ├── browser.py             # Browser lifecycle, homepage → FIR page navigation
│   ├── navigation.py          # Page verification, form reset
│   ├── dropdowns.py           # District and Police Station dropdown handling
│   ├── search.py              # Date filling, search execution, pagination
│   ├── extract_records.py     # Results table parsing and record extraction
│   ├── link_identifier.py     # PDF download link/action identification
│   ├── section_filter.py      # BNS/IPC section-based FIR filtering
│   └── pdf_downloader.py      # Single-click slow PDF download & validation
├── database/
│   ├── __init__.py
│   ├── database.py            # SQLite operations (FIR records + search log)
│   ├── models.py              # Data model definitions
│   └── progress.py            # JSON-based progress tracking and resume
├── data/
│   ├── mh_firs.db             # SQLite database (auto-created)
│   └── scraper_progress.json  # Progress file (auto-created, never deleted)
├── logs/                      # Timestamped log files (auto-created)
├── screenshots/               # Failure screenshots (auto-created)
├── main.py                    # Entry point
├── requirements.txt
└── README.md
```

---

## Website Details

**Homepage:** https://citizen.mahapolice.gov.in/Citizen/MH/index.aspx  
**FIR Search:** https://citizen.mahapolice.gov.in/Citizen/MH/PublishedFIRs.aspx

**Navigation:** The Published FIR tile opens in a `target="_blank"` new tab. The automation correctly intercepts this new page using Playwright's `context.expect_page()`.

**Form fields (confirmed IDs from live inspection):**

| Field | Element ID |
|-------|-----------|
| District | `ContentPlaceHolder1_ddlDistrict` |
| Police Station | `ContentPlaceHolder1_ddlPoliceStation` |
| Date From | `ContentPlaceHolder1_txtDateOfRegistrationFrom` |
| Date To | `ContentPlaceHolder1_txtDateOfRegistrationTo` |
| FIR Number (optional) | `ContentPlaceHolder1_txtFirno` |
| View Record | `ContentPlaceHolder1_ucRecordView_ddlPageSize` |
| Search | `ContentPlaceHolder1_btnSearch` |
| Page Number | `ContentPlaceHolder1_ucGridRecordView_txtPageNumber` |
| Go (page nav) | `ContentPlaceHolder1_ucGridRecordView_btnPageNumber` |

**Districts:** 50 districts available (all loaded at page open).  
**Police Stations:** Loaded dynamically via ASP.NET postback after district selection.

---

## Configuration

Edit `config/settings.json` to change:
- `scraping.search_date_from` / `scraping.search_date_to` – date range to scrape
- `browser.headless` – `false` by default (visible browser); set `keep_open_after_completion: true` to leave window open
- `download.start_timeout_ms` – timeout waiting for slow server PDF generation (default `180000` ms)
- `form_constraints.max_date_range_days` – 60 days per the website restriction

---

## Duplicate Protection

Each FIR gets a stable UID: `DISTRICT|POLICE_STATION|YEAR|FIR_NUMBER`  
Serial numbers (Sr. No.) are **not** used as identifiers since they change between searches.

---

## Progress / Resume

Progress is saved to `data/scraper_progress.json` after every completed search.  
If interrupted, restart with `python main.py` and it will resume automatically.  
**Progress is never deleted or reset automatically.**

---

## Phase 2 (Future)

PDF bulk download – not implemented in Phase 1.
