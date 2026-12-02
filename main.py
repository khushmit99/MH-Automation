"""
main.py – MH-Automation entry point.

Phase 1: Website automation, FIR search, record discovery, BNS section
filtering, and PDF link identification (no bulk downloading).

Run with:
  python main.py --test   – controlled single-district test (Section 15)
  python main.py          – run full automation with resume support
"""
import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
from datetime import datetime

from scraper.browser         import BrowserManager
from scraper.navigation      import verify_fir_page, reset_form
from scraper.dropdowns       import (
    get_district_options,
    select_district,
    get_police_station_options,
    select_police_station,
    set_view_record,
)
from scraper.search          import (
    fill_date_range,
    fill_fir_number,
    execute_search,
    navigate_to_page,
    validate_date_range,
    generate_date_ranges,
)
from scraper.extract_records import extract_fir_records
from scraper.link_identifier import identify_download_mechanism, build_fir_id
from scraper.section_filter  import SectionFilter
from scraper.pdf_downloader  import (
    download_fir_pdf,
    download_fir_pdf_with_retry,
    DOWNLOAD_STATUS_COMPLETED,
    DOWNLOAD_STATUS_FAILED,
    DOWNLOAD_STATUS_UNAVAILABLE,
)
from scraper.pipeline        import run_pdf_validation, run_mp_extraction
from database.database       import Database
from database.progress       import ProgressTracker


def setup_logging(logs_dir: str) -> None:
    os.makedirs(logs_dir, exist_ok=True)
    ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = os.path.join(logs_dir, f"mh_automation_{ts}.log")

    fmt = "[%(levelname)s] %(asctime)s %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )
    logging.getLogger("playwright").setLevel(logging.WARNING)


def load_settings(config_path: str = "config/settings.json") -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def classify_records(records: list[dict], section_filter: SectionFilter) -> dict:
    """
    Evaluate sections on every extracted FIR record BEFORE any download action.
    Attaches `section_evaluation` to each record and returns summary counts.
    """
    counts = {"MATCH": 0, "NO_MATCH": 0, "REVIEW_REQUIRED": 0}
    for rec in records:
        ev = section_filter.evaluate(rec.get("sections"))
        rec["section_evaluation"] = ev
        status = ev["match_status"]
        counts[status] = counts.get(status, 0) + 1
    return counts


async def run_search(
    browser_mgr: BrowserManager,
    db: Database,
    progress: ProgressTracker,
    section_filter: SectionFilter,
    settings: dict,
    district: dict,
    ps: dict,
    date_from: str,
    date_to: str,
    fir_number: str | None = None,
) -> dict:
    """
    Execute a single FIR search for a given district/PS/date range.
    """
    logger    = logging.getLogger("mh_automation")
    dist_id   = district["value"]
    dist_name = district["text"]
    ps_id     = ps["value"]
    ps_name   = ps["text"]

    if progress.is_completed(dist_id, ps_id, date_from, date_to):
        logger.info(f"Skipping (already completed): {dist_name}/{ps_name} {date_from}–{date_to}")
        return {"status": "skipped"}

    log_id = db.log_search_start(dist_id, dist_name, ps_id, ps_name, date_from, date_to)
    logger.info(f"Search: {dist_name} / {ps_name}  {date_from} – {date_to}")

    try:
        page = browser_mgr.fir_page

        await reset_form(page, settings)
        await asyncio.sleep(2)

        await select_district(page, settings, dist_id, dist_name)
        await select_police_station(page, settings, ps_id, ps_name)
        await fill_date_range(page, settings, date_from, date_to)
        await fill_fir_number(page, settings, fir_number)
        await set_view_record(page, settings, 50)

        ok = await execute_search(page, settings)
        if not ok:
            raise RuntimeError("Search returned a validation error")

        total = 0
        new_cnt = 0
        dup_cnt = 0
        total_counts = {"MATCH": 0, "NO_MATCH": 0, "REVIEW_REQUIRED": 0}
        page_num = 1

        while True:
            records = await extract_fir_records(page, settings)
            logger.info(f"Records on page {page_num}: {len(records)}")
            for rec in records:
                rec["page_number"] = page_num

            # Classify and save each page to SQLite immediately before advancing
            counts = classify_records(records, section_filter)
            for k in total_counts:
                total_counts[k] += counts.get(k, 0)
            p_new, p_dup = db.insert_firs_batch(records, date_from, date_to)
            total += len(records)
            new_cnt += p_new
            dup_cnt += p_dup
            logger.info(
                f"Page {page_num} saved – MATCH: {counts['MATCH']} | "
                f"NO_MATCH: {counts['NO_MATCH']} | REVIEW_REQUIRED: {counts['REVIEW_REQUIRED']} | "
                f"New: {p_new} | Dup: {p_dup}"
            )

            if len(records) < 50:
                break

            page_num += 1
            navigated = await navigate_to_page(page, settings, page_num)
            if not navigated:
                break

        logger.info(
            f"Section classification total – MATCH: {total_counts['MATCH']} | "
            f"NO_MATCH: {total_counts['NO_MATCH']} | REVIEW_REQUIRED: {total_counts['REVIEW_REQUIRED']}"
        )
        logger.info(
            f"Records discovered: {total} | New: {new_cnt} | Duplicates skipped: {dup_cnt}"
        )

        db.log_search_complete(log_id, total, new_cnt, dup_cnt)
        progress.mark_completed(dist_id, dist_name, ps_id, ps_name, date_from, date_to, total, new_cnt)

        return {
            "status":          "completed",
            "total":           total,
            "new":             new_cnt,
            "duplicates":      dup_cnt,
            "match":           total_counts["MATCH"],
            "no_match":        total_counts["NO_MATCH"],
            "review_required": total_counts["REVIEW_REQUIRED"],
        }

    except Exception as ex:
        logger.error(f"Search failed: {dist_name}/{ps_name} {date_from}–{date_to}: {ex}")
        try:
            await browser_mgr.screenshot(f"error_{dist_id}_{ps_id}")
        except Exception:
            pass
        db.log_search_failed(log_id, str(ex))
        progress.mark_failed(dist_id, dist_name, ps_id, ps_name, date_from, date_to, str(ex))
        return {"status": "failed", "error": str(ex)}


async def run_test(settings: dict) -> None:
    logger = logging.getLogger("mh_automation")
    logger.info("=" * 60)
    logger.info("MH-Automation  –  CONTROLLED TEST MODE")
    logger.info("=" * 60)

    db             = Database(settings["paths"]["database"])
    progress       = ProgressTracker(settings["paths"]["progress"])
    section_filter = SectionFilter("config/section_criteria.json")
    browser        = BrowserManager(settings)

    try:
        # 1. Launch browser and open homepage
        await browser.launch()
        await browser.open_homepage()

        # 2. Navigate to Published FIR
        fir_page = await browser.navigate_to_fir_page()

        # 3. Verify FIR page
        verified = await verify_fir_page(fir_page, settings)
        if not verified:
            raise RuntimeError("FIR page verification failed")

        # 4. Load district options
        districts = await get_district_options(fir_page, settings)
        logger.info(f"Districts loaded: {len(districts)}")

        # 5. Select first district (AHILYANAGAR)
        district = districts[0]
        await select_district(fir_page, settings, district["value"], district["text"])

        # 6. Load PS options
        ps_list = await get_police_station_options(fir_page, settings)
        logger.info(f"Police Stations loaded: {len(ps_list)}")
        if not ps_list:
            raise RuntimeError("No Police Stations loaded for selected district")

        # 7. Select first PS
        ps = ps_list[0]
        await select_police_station(fir_page, settings, ps["value"], ps["text"])

        # 8. Set test date range
        date_from = settings["scraping"]["search_date_from"]
        date_to   = settings["scraping"]["search_date_to"]

        # 9. Fill form and search
        await fill_date_range(fir_page, settings, date_from, date_to)
        await set_view_record(fir_page, settings, 50)
        ok = await execute_search(fir_page, settings)
        if not ok:
            raise RuntimeError("Search validation failed")

        # 10. Extract records
        records = await extract_fir_records(fir_page, settings)
        logger.info(f"Records extracted: {len(records)}")

        # 11. Section-based classification BEFORE any download identification
        counts = classify_records(records, section_filter)
        logger.info(
            f"Section classification – MATCH: {counts['MATCH']} | "
            f"NO_MATCH: {counts['NO_MATCH']} | REVIEW_REQUIRED: {counts['REVIEW_REQUIRED']}"
        )
        for rec in records[:10]:
            ev = rec["section_evaluation"]
            logger.info(
                f"  FIR {rec.get('fir_formatted') or rec.get('fir_number')}: "
                f"status={ev['match_status']} eligible={ev['download_eligible']} "
                f"act={ev.get('identified_act')} matched={ev['matching_sections']} | "
                f"reason={ev.get('match_reason')} | raw={rec.get('sections')!r}"
            )

        # 12. Probe PDF download mechanism ONLY on first MATCH record
        probe_idx = next(
            (i for i, r in enumerate(records) if r["section_evaluation"]["download_eligible"]),
            None,
        )
        if probe_idx is not None:
            probe_result = await identify_download_mechanism(
                fir_page, browser.context, probe_idx, settings
            )
            logger.info(f"Download mechanism probe (row {probe_idx}): {probe_result}")
            records[probe_idx]["download_info"]["probed"] = probe_result
        else:
            logger.info("No MATCH (BNS target) records in this batch — skipping download probe")

        # 13. Save records to SQLite
        new_cnt, dup_cnt = db.insert_firs_batch(records, date_from, date_to)
        logger.info(f"Saved to DB – New: {new_cnt}, Duplicates: {dup_cnt}")

        log_id = db.log_search_start(
            district["value"], district["text"],
            ps["value"], ps["text"],
            date_from, date_to,
        )
        db.log_search_complete(log_id, len(records), new_cnt, dup_cnt)
        progress.mark_completed(
            district["value"], district["text"],
            ps["value"], ps["text"],
            date_from, date_to,
            len(records), new_cnt,
        )

        stats = db.get_stats()
        logger.info(f"DB stats: {stats}")

        # 14. Test duplicate protection (simulate repeat search)
        logger.info("--- Testing duplicate protection ---")
        new2, dup2 = db.insert_firs_batch(records, date_from, date_to)
        logger.info(f"Re-insert: New={new2} (expected 0), Duplicates={dup2} (expected {len(records)})")
        assert new2 == 0, f"Duplicate protection failed: {new2} new records on re-insert"
        logger.info("Duplicate protection: PASSED")

        # 15. Test progress resume
        progress_reloaded = ProgressTracker(settings["paths"]["progress"])
        already_done = progress_reloaded.is_completed(
            district["value"], ps["value"], date_from, date_to
        )
        logger.info(f"Progress resume after reload: completed={already_done} (expected True)")
        assert already_done, "Progress tracking failed"
        logger.info("Progress/resume: PASSED")

        logger.info("=" * 60)
        logger.info("CONTROLLED TEST COMPLETE")
        logger.info(f"  FIRs discovered : {len(records)}")
        logger.info(f"  MATCH (eligible): {counts['MATCH']}")
        logger.info(f"  NO_MATCH        : {counts['NO_MATCH']}")
        logger.info(f"  REVIEW_REQUIRED : {counts['REVIEW_REQUIRED']}")
        logger.info(f"  New records     : {new_cnt}")
        logger.info(f"  Duplicates      : {dup_cnt}")
        logger.info("=" * 60)

    except Exception as ex:
        logger.error(f"Test failed: {ex}", exc_info=True)
        try:
            await browser.screenshot("test_failure")
        except Exception:
            pass
    finally:
        await browser.close()


async def run_download_test(settings: dict) -> None:
    """
    --download-test mode: Navigate to the FIR page, run the same controlled search
    as --test (AHILYANAGAR / AHILYANAGAR CAMP PS, Jan 2024), find the first MATCH
    record, and download its PDF ONCE.

    Rules enforced:
      - Only MATCH records are downloaded.
      - The Download button is clicked exactly once per FIR.
      - If a valid PDF already exists, it is NOT downloaded again.
      - download_status in DB is checked before each attempt to prevent re-clicks.
    """
    logger = logging.getLogger("mh_automation")
    logger.info("=" * 60)
    logger.info("MH-Automation  -  DOWNLOAD TEST MODE")
    logger.info("=" * 60)

    db             = Database(settings["paths"]["database"])
    section_filter = SectionFilter("config/section_criteria.json")
    browser        = BrowserManager(settings)

    dl_cfg   = settings.get("download", {})
    save_dir = dl_cfg.get("save_dir", "downloads")

    try:
        # 1. Launch browser (headed - user can watch)
        await browser.launch()
        await browser.open_homepage()
        fir_page = await browser.navigate_to_fir_page()

        verified = await verify_fir_page(fir_page, settings)
        if not verified:
            raise RuntimeError("FIR page verification failed")

        # 2. Load districts and select AHILYANAGAR (first district)
        districts = await get_district_options(fir_page, settings)
        district  = districts[0]
        logger.info(f"Using district: {district['text']} (value={district['value']})")
        await select_district(fir_page, settings, district["value"], district["text"])

        # 3. Load PS and select first one
        ps_list = await get_police_station_options(fir_page, settings)
        if not ps_list:
            raise RuntimeError("No Police Stations loaded")
        ps = ps_list[0]
        logger.info(f"Using PS: {ps['text']} (value={ps['value']})")
        await select_police_station(fir_page, settings, ps["value"], ps["text"])

        # 4. Fill date range (Jan 2024 - same as controlled test)
        date_from = settings["scraping"]["search_date_from"]
        date_to   = settings["scraping"]["search_date_to"]
        await fill_date_range(fir_page, settings, date_from, date_to)
        await set_view_record(fir_page, settings, 50)

        # 5. Execute search
        ok = await execute_search(fir_page, settings)
        if not ok:
            raise RuntimeError("Search validation failed")

        # 6. Extract records and classify
        records = await extract_fir_records(fir_page, settings)
        logger.info(f"Records extracted: {len(records)}")

        counts = classify_records(records, section_filter)
        logger.info(
            f"Section classification - MATCH: {counts['MATCH']} | "
            f"NO_MATCH: {counts['NO_MATCH']} | REVIEW_REQUIRED: {counts['REVIEW_REQUIRED']}"
        )

        # 7. Find first MATCH record (by download_eligible flag)
        match_idx = next(
            (i for i, r in enumerate(records)
             if r["section_evaluation"]["download_eligible"]),
            None,
        )
        if match_idx is None:
            logger.warning("No MATCH records found in search results - download test cannot proceed")
            return

        match_record = records[match_idx]
        # Ensure district/PS context is on the record for fir_uid building
        if not match_record.get("district"):
            match_record["district"] = district["text"]
        if not match_record.get("police_station"):
            match_record["police_station"] = ps["text"]

        fir_uid = build_fir_id(match_record)
        match_record["fir_uid"] = fir_uid
        fir_num = match_record.get("fir_formatted") or match_record.get("fir_number", "?")

        logger.info(
            f"First MATCH record: FIR {fir_num} at table data_idx={match_idx} "
            f"(sections: {match_record.get('sections')})"
        )

        # 8. Guard: check DB download_status to avoid re-clicking
        existing_status = db.get_download_status(fir_uid)
        if existing_status == "COMPLETED":
            logger.info(
                f"[INFO] FIR {fir_num}: DB shows COMPLETED - "
                "skipping download (button NOT clicked again)"
            )
            logger.info("DOWNLOAD TEST COMPLETE (already downloaded - no re-click)")
            return
        elif existing_status is not None:
            logger.info(f"[INFO] FIR {fir_num}: Prior DB status={existing_status} - proceeding with fresh download attempt")

        # 9. Mark REQUEST_INITIATED in DB before clicking
        db.update_download_status(fir_uid, "REQUEST_INITIATED")

        # 10. Download PDF - single click, generous configurable timeout
        result = await download_fir_pdf(
            page       = fir_page,
            context    = browser.context,
            settings   = settings,
            fir_record = match_record,
            data_idx   = match_idx,
            save_dir   = save_dir,
        )

        # 11. Persist download result to DB
        db.update_download_status(
            fir_uid = fir_uid,
            status  = result["status"],
            path    = result.get("file_path"),
            size    = result.get("file_size"),
            elapsed = result.get("elapsed_ms"),
        )

        # 12. Final summary
        logger.info("=" * 60)
        logger.info("DOWNLOAD TEST RESULT")
        logger.info(f"  FIR              : {fir_num}")
        logger.info(f"  FIR UID          : {fir_uid}")
        logger.info(f"  Download status  : {result['status']}")
        logger.info(f"  File path        : {result.get('file_path') or 'N/A'}")
        logger.info(f"  File size        : {result.get('file_size') or 'N/A'} bytes")
        logger.info(f"  Elapsed (ms)     : {result.get('elapsed_ms', 0)}")
        logger.info(f"  Notes            : {result.get('notes', '')}")
        logger.info(f"  Mechanism        : ASP.NET GridView postback -> playwright_download_event")
        logger.info(f"  Button clicks    : 1 (single click enforced)")
        logger.info("=" * 60)

        if result["status"] == "COMPLETED":
            logger.info("DOWNLOAD TEST: PASSED")
        else:
            logger.error(f"DOWNLOAD TEST: FAILED - {result.get('notes')}")

    except Exception as ex:
        logger.error(f"Download test failed: {ex}", exc_info=True)
        try:
            await browser.screenshot("download_test_error")
        except Exception:
            pass
    finally:
        await browser.close()


async def run_full(
    settings: dict,
    district_filter: str | None = None,
    station_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    chunk_days: int = 30,
) -> None:
    logger = logging.getLogger("mh_automation")
    logger.info("=" * 60)
    logger.info("MH-Automation  –  FULL MODE")
    logger.info("=" * 60)

    eff_from = date_from or settings["scraping"]["search_date_from"]
    eff_to = date_to or settings["scraping"]["search_date_to"]
    date_chunks = generate_date_ranges(eff_from, eff_to, chunk_days=chunk_days, settings=settings)
    logger.info(f"Date range: {eff_from} – {eff_to} ({len(date_chunks)} chunk(s), max {chunk_days}d/chunk)")
    if district_filter:
        logger.info(f"District filter: {district_filter!r}")
    if station_filter:
        logger.info(f"Station filter : {station_filter!r}")

    db             = Database(settings["paths"]["database"])
    progress       = ProgressTracker(settings["paths"]["progress"])
    section_filter = SectionFilter("config/section_criteria.json")
    browser        = BrowserManager(settings)

    try:
        await browser.launch()
        await browser.open_homepage()
        fir_page = await browser.navigate_to_fir_page()

        districts = await get_district_options(fir_page, settings)
        logger.info(f"Total districts available: {len(districts)}")

        if district_filter:
            df_upper = district_filter.strip().upper()
            districts = [
                d for d in districts
                if d["text"].strip().upper() == df_upper or df_upper in d["text"].strip().upper()
            ]
            logger.info(f"Districts matching {district_filter!r}: {len(districts)}")
            if not districts:
                raise RuntimeError(f"No district matched --district {district_filter!r}")

        for district in districts:
            await reset_form(fir_page, settings)
            await asyncio.sleep(2)
            await select_district(fir_page, settings, district["value"], district["text"])

            ps_list = await get_police_station_options(fir_page, settings)
            if station_filter:
                sf_upper = station_filter.strip().upper()
                ps_list = [
                    p for p in ps_list
                    if p["text"].strip().upper() == sf_upper or sf_upper in p["text"].strip().upper()
                ]
            logger.info(f"{district['text']}: {len(ps_list)} police stations selected")

            for ps in ps_list:
                for c_from, c_to in date_chunks:
                    result = await run_search(
                        browser, db, progress, section_filter, settings,
                        district, ps, c_from, c_to
                    )
                    logger.info(
                        f"[{district['text']} / {ps['text']} | {c_from}–{c_to}] -> {result.get('status')} "
                        f"new={result.get('new', 0)} match={result.get('match', 0)}"
                    )

        stats = db.get_stats()
        logger.info(f"Final stats: {stats}")

    except Exception as ex:
        logger.error(f"Full run failed: {ex}", exc_info=True)
        try:
            await browser.screenshot("full_run_error")
        except Exception:
            pass
    finally:
        await browser.close()


async def run_download_matches(
    settings: dict,
    limit: int | None = None,
    fir_filter: str | None = None,
    district_filter: str | None = None,
    station_filter: str | None = None,
    date_from_filter: str | None = None,
) -> dict:
    """
    Page-aware bulk downloader for MATCH records where download_status is pending.
    - Groups by (district, police_station, search_date_from, search_date_to, page_number)
      so each page is searched and navigated ONCE for all MATCH FIRs on that page.
    - Refreshes ASP.NET session every `session_refresh_interval` downloads or after
      `consecutive_html_reset_refresh` consecutive HTML form-resets.
    - Enforces configurable pacing delay and logs live progress counters.
    """
    logger = logging.getLogger("mh_automation")
    db = Database(settings["paths"]["database"])
    dl_cfg = settings.get("download", {})
    save_dir = dl_cfg.get("save_dir", "downloads")
    refresh_interval = int(dl_cfg.get("session_refresh_interval", 15))
    consec_reset_limit = int(
        dl_cfg.get("max_consecutive_html_resets", dl_cfg.get("consecutive_html_reset_refresh", 10))
    )
    pacing_sec = float(dl_cfg.get("delay_between_downloads_sec", 2))
    table_sel = settings["scraping"]["results_table"]

    all_matches = db.get_match_records()
    pending = [
        r for r in all_matches
        if (r.get("download_status") or "PENDING") not in ("COMPLETED", "UNAVAILABLE")
        and (
            not fir_filter
            or fir_filter in (r.get("fir_uid") or "", r.get("fir_formatted") or "", r.get("fir_number") or "")
        )
        and (
            not district_filter
            or district_filter.strip().upper() in (r.get("district") or "").strip().upper()
        )
        and (
            not station_filter
            or station_filter.strip().upper() in (r.get("police_station") or "").strip().upper()
        )
        and (
            not date_from_filter
            or (r.get("search_date_from") or "") == date_from_filter
        )
    ]
    if limit is not None:
        pending = pending[:limit]

    total_pending = len(pending)
    logger.info("=" * 60)
    logger.info("MH-Automation  -  DOWNLOAD MATCH PDFs (PAGE-AWARE)")
    logger.info(f"Total MATCH in DB: {len(all_matches)} | Pending to download: {total_pending}")
    logger.info("=" * 60)

    if not pending:
        logger.info("No pending MATCH records to download.")
        return {"attempted": 0, "completed": 0, "unavailable": 0, "failed": 0}

    # Group pending records by (district, ps, date_from, date_to, page_number)
    groups: dict[tuple[str, str, str, str, int], list[dict]] = {}
    for r in pending:
        key = (
            r.get("district") or "",
            r.get("police_station") or "",
            r.get("search_date_from") or settings["scraping"]["search_date_from"],
            r.get("search_date_to") or settings["scraping"]["search_date_to"],
            int(r.get("page_number") or 1),
        )
        groups.setdefault(key, []).append(r)

    browser = BrowserManager(settings)
    completed_cnt = 0
    unavailable_cnt = 0
    failed_cnt = 0
    processed_cnt = 0
    downloads_since_refresh = 0
    consecutive_html_resets = 0
    elapsed_samples: list[float] = []

    try:
        await browser.launch()
        await browser.open_homepage()
        fir_page = await browser.navigate_to_fir_page()
        if not await verify_fir_page(fir_page, settings):
            raise RuntimeError("FIR page verification failed")

        districts = await get_district_options(fir_page, settings)
        dist_map = {d["text"].strip().upper(): d for d in districts}

        active_search_key: tuple[str, str, str, str] | None = None
        active_page_num: int = 1
        uid_map: dict[str, int] = {}

        async def _load_search_and_page(
            dist_obj: dict, ps_name: str, date_from: str, date_to: str, target_page: int, force_reset: bool = True
        ) -> dict[str, int]:
            nonlocal active_search_key, active_page_num
            search_key = (dist_obj["text"], ps_name, date_from, date_to)
            if force_reset or active_search_key != search_key:
                await reset_form(fir_page, settings)
                await asyncio.sleep(1.5)
                await select_district(fir_page, settings, dist_obj["value"], dist_obj["text"])
                ps_list = await get_police_station_options(fir_page, settings)
                if not ps_list:
                    await asyncio.sleep(4)
                    await select_district(fir_page, settings, dist_obj["value"], dist_obj["text"])
                    ps_list = await get_police_station_options(fir_page, settings)
                ps_obj = next(
                    (p for p in ps_list if p["text"].strip().upper() == ps_name.strip().upper()),
                    None,
                )
                if not ps_obj:
                    raise RuntimeError(f"Police Station not found: {ps_name}")
                await select_police_station(fir_page, settings, ps_obj["value"], ps_obj["text"])
                await fill_date_range(fir_page, settings, date_from, date_to)
                await set_view_record(fir_page, settings, 50)
                if not await execute_search(fir_page, settings):
                    raise RuntimeError("Search validation failed")
                active_search_key = search_key
                active_page_num = 1

            if target_page > 1 and active_page_num != target_page:
                # Navigate sequentially from current page to target_page
                if active_page_num > target_page:
                    # Reload search if target_page < current
                    return await _load_search_and_page(dist_obj, ps_name, date_from, date_to, target_page, force_reset=True)
                for p_step in range(active_page_num + 1, target_page + 1):
                    ok_nav = await navigate_to_page(fir_page, settings, p_step)
                    if not ok_nav:
                        raise RuntimeError(f"Failed navigating to page {p_step}")
                active_page_num = target_page

            live_recs = await extract_fir_records(fir_page, settings)
            return {build_fir_id(lr): lr["website_row_index"] for lr in live_recs}

        for (dist_name, ps_name, date_from, date_to, page_num), batch in sorted(groups.items()):
            batch_processed = 0
            try:
                dist_obj = dist_map.get(dist_name.strip().upper())
                if not dist_obj:
                    logger.error(f"District not found in dropdown: {dist_name}")
                    failed_cnt += len(batch)
                    processed_cnt += len(batch)
                    continue

                logger.info(
                    f"Loading batch: {dist_name} / {ps_name} | {date_from}–{date_to} | "
                    f"Page {page_num} ({len(batch)} MATCH FIRs)"
                )
                uid_map = await _load_search_and_page(
                    dist_obj, ps_name, date_from, date_to, page_num, force_reset=False
                )

                async def _refresh_for_uid(target_uid: str) -> int | None:
                    nonlocal uid_map, downloads_since_refresh
                    uid_map = await _load_search_and_page(
                        dist_obj, ps_name, date_from, date_to, page_num, force_reset=True
                    )
                    downloads_since_refresh = 0
                    return uid_map.get(target_uid)

                for rec in batch:
                    fir_uid = rec["fir_uid"]
                    fir_num = rec.get("fir_formatted") or rec.get("fir_number") or fir_uid
                    if db.get_download_status(fir_uid) == "COMPLETED":
                        logger.info(f"FIR {fir_num}: Already COMPLETED — skipping")
                        processed_cnt += 1
                        batch_processed += 1
                        continue

                    # Periodic ASP.NET session refresh
                    if downloads_since_refresh >= refresh_interval or consecutive_html_resets >= consec_reset_limit:
                        logger.info(
                            f"[SESSION REFRESH] Reloading PublishedFIRs.aspx "
                            f"(downloads_since_refresh={downloads_since_refresh}, "
                            f"consecutive_html_resets={consecutive_html_resets})"
                        )
                        uid_map = await _load_search_and_page(
                            dist_obj, ps_name, date_from, date_to, page_num, force_reset=True
                        )
                        downloads_since_refresh = 0
                        consecutive_html_resets = 0

                    # Verify results table is still visible before clicking (guards against silent 302 clears)
                    if not await fir_page.locator(table_sel).is_visible():
                        logger.warning(
                            f"[TABLE_MISSING] Results table {table_sel} not visible before FIR {fir_num}; "
                            f"reloading search & page {page_num}..."
                        )
                        uid_map = await _load_search_and_page(
                            dist_obj, ps_name, date_from, date_to, page_num, force_reset=True
                        )
                        downloads_since_refresh = 0

                    live_idx = uid_map.get(fir_uid)
                    if live_idx is None:
                        logger.error(f"FIR {fir_num} ({fir_uid}) not found on page {page_num}")
                        db.update_download_status(fir_uid, DOWNLOAD_STATUS_FAILED)
                        failed_cnt += 1
                        processed_cnt += 1
                        batch_processed += 1
                        continue

                    db.update_download_status(fir_uid, "REQUEST_INITIATED")
                    res = await download_fir_pdf_with_retry(
                        page=fir_page,
                        context=browser.context,
                        settings=settings,
                        fir_record=rec,
                        data_idx=live_idx,
                        save_dir=save_dir,
                        refresh_search_fn=_refresh_for_uid,
                    )
                    db.update_download_status(
                        fir_uid=fir_uid,
                        status=res["status"],
                        path=res.get("file_path"),
                        size=res.get("file_size"),
                        elapsed=res.get("elapsed_ms"),
                    )

                    processed_cnt += 1
                    batch_processed += 1
                    downloads_since_refresh += 1
                    if res.get("elapsed_ms"):
                        elapsed_samples.append(res["elapsed_ms"] / 1000.0)

                    if res["status"] == DOWNLOAD_STATUS_COMPLETED:
                        completed_cnt += 1
                        consecutive_html_resets = 0
                    elif res["status"] == DOWNLOAD_STATUS_UNAVAILABLE:
                        unavailable_cnt += 1
                        consecutive_html_resets += 1
                    else:
                        failed_cnt += 1
                        consecutive_html_resets = 0

                    avg_s = (sum(elapsed_samples) / len(elapsed_samples)) if elapsed_samples else 0.0
                    logger.info(
                        f"[{processed_cnt}/{total_pending}] FIR {fir_num} | "
                        f"OK: {completed_cnt} | Unavailable: {unavailable_cnt} | "
                        f"Failed: {failed_cnt} | Avg: {avg_s:.1f}s"
                    )

                    if pacing_sec > 0 and processed_cnt < total_pending:
                        await asyncio.sleep(pacing_sec)

            except Exception as batch_ex:
                logger.error(
                    f"Batch failed ({dist_name} / {ps_name} | {date_from}–{date_to} | Page {page_num}): {batch_ex}",
                    exc_info=True,
                )
                try:
                    await browser.screenshot("download_batch_item_error")
                except Exception:
                    pass
                active_search_key = None
                rem = max(0, len(batch) - batch_processed)
                failed_cnt += rem
                processed_cnt += rem
                logger.info("Backing off 15s before continuing to next batch...")
                await asyncio.sleep(15)
                continue

    except Exception as ex:
        logger.error(f"Download batch failed: {ex}", exc_info=True)
        try:
            await browser.screenshot("download_batch_error")
        except Exception:
            pass
    finally:
        await browser.close()

    logger.info(
        f"Download stage complete: completed={completed_cnt} | "
        f"unavailable={unavailable_cnt} | failed={failed_cnt}"
    )
    return {
        "attempted": total_pending,
        "completed": completed_cnt,
        "unavailable": unavailable_cnt,
        "failed": failed_cnt,
    }


def print_status_dashboard(settings: dict) -> None:
    """Print clean pipeline status dashboard from SQLite + Excel without opening a browser."""
    db = Database(settings["paths"]["database"])
    st = db.get_status_dashboard()
    excel_path = settings.get("output", {}).get("excel_report", "output/MH_FIR_Master_Report.xlsx")
    excel_rows = 0
    if os.path.exists(excel_path):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(excel_path, read_only=True)
            excel_rows = max(0, wb.active.max_row - 1)
            wb.close()
        except Exception:
            excel_rows = -1

    print("=" * 60)
    print("  MH-Automation  –  STATUS DASHBOARD")
    print("=" * 60)
    print(f"  Searches         : completed={st['searches_completed']} | failed={st['searches_failed']}")
    print(f"  FIRs Discovered  : {st['total_firs']} (MATCH={st['match']}, NO_MATCH={st['no_match']}, REVIEW_REQUIRED={st['review_required']})")
    print(f"  Downloads (MATCH): COMPLETED={st['dl_completed']} | PENDING={st['dl_pending']} | UNAVAILABLE={st['dl_unavailable']} | FAILED={st['dl_failed']}")
    print(f"  PDF Validation   : VALID={st['val_valid']} | INVALID={st['val_invalid']} | REVIEW_REQUIRED={st['val_review']} | FAILED={st['val_failed']} | PENDING={st['val_pending']}")
    print(f"  MP Extraction    : COMPLETED={st['ext_completed']} | PENDING={st['ext_pending']} | FAILED={st['ext_failed']}")
    print(f"  Excel Report     : {excel_path} ({excel_rows} data rows)")
    print("=" * 60)


async def run_pipeline(
    settings: dict,
    revalidate: bool = False,
    limit: int | None = None,
    district_filter: str | None = None,
    station_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    chunk_days: int = 30,
    workers: int = 4,
) -> None:
    """
    Full end-to-end pipeline:
      1. Website extraction & BNS classification (chunked by --chunk-days)
      2. Download eligible MATCH PDFs (page-aware + session refresh)
      3. Validate downloaded PDFs against target BNS sections (parallel --workers)
      4. Extract data from VALID PDFs using copied MP extractor (parallel --workers)
      5. Generate Excel report with auto-backup & incremental flush
    """
    logger = logging.getLogger("mh_automation")
    logger.info("=" * 60)
    logger.info("MH-Automation  -  FULL PIPELINE MODE")
    logger.info("=" * 60)

    await run_full(
        settings,
        district_filter=district_filter,
        station_filter=station_filter,
        date_from=date_from,
        date_to=date_to,
        chunk_days=chunk_days,
    )
    await run_download_matches(
        settings,
        limit=limit,
        district_filter=district_filter,
        station_filter=station_filter,
    )
    db = Database(settings["paths"]["database"])
    run_pdf_validation(db, settings, revalidate=revalidate, workers=workers)
    run_mp_extraction(db, settings, workers=workers)
    print_status_dashboard(settings)


DEFAULT_MH_DISTRICTS: list[str] = [
    "AHILYANAGAR",
    "AKOLA",
    "AMRAVATI CITY",
    "AMRAVATI RURAL",
    "BEED",
    "BHANDARA",
    "BRIHAN MUMBAI CITY",
    "BULDHANA",
    "CHANDRAPUR",
    "CHHATRAPATI SAMBHAJINAGAR CITY",
    "CHHATRAPATI SAMBHAJINAGAR RURAL",
    "DHARASHIV",
    "DHULE",
    "GADCHIROLI",
    "GONDIA",
    "HINGOLI",
    "JALGAON",
    "JALNA",
    "KOLHAPUR",
    "LATUR",
    "MIRA-BHAYANDAR VASAI-VIRAR",
    "NAGPUR CITY",
    "NAGPUR RURAL",
    "NANDED",
    "NANDURBAR",
    "NASHIK CITY",
    "NASHIK RURAL",
    "NAVI MUMBAI",
    "PALGHAR",
    "PARBHANI",
    "PIMPRI CHINCHWAD",
    "PUNE CITY",
    "PUNE RURAL",
    "RAIGAD",
    "RAILWAY CHHATRAPATI SAMBHAJINAGAR",
    "RAILWAY MUMBAI",
    "RAILWAY NAGPUR",
    "RAILWAY PUNE",
    "RATNAGIRI",
    "SANGLI",
    "SATARA",
    "SINDHUDURG",
    "SOLAPUR CITY",
    "SOLAPUR RURAL",
    "THANE CITY",
    "THANE RURAL",
    "WARDHA",
    "WASHIM",
    "YAVATMAL",
]


def _load_known_locations(db_path: str, district: str | None = None) -> tuple[list[str], list[str]]:
    """Return sorted known MH districts and (if district given) known police stations."""
    districts_set = {d.strip().upper() for d in DEFAULT_MH_DISTRICTS if d.strip()}
    stations_set: set[str] = set()

    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()
            for (d,) in cur.execute("SELECT DISTINCT district_name FROM search_log WHERE district_name IS NOT NULL"):
                if d and d.strip():
                    districts_set.add(d.strip().upper())
            for (d,) in cur.execute("SELECT DISTINCT district FROM fir_records WHERE district IS NOT NULL"):
                if d and d.strip():
                    districts_set.add(d.strip().upper())
            if district:
                for (ps,) in cur.execute(
                    "SELECT DISTINCT ps_name FROM search_log WHERE UPPER(district_name) = UPPER(?) AND ps_name IS NOT NULL",
                    (district,),
                ):
                    if ps and ps.strip():
                        stations_set.add(ps.strip().upper())
                for (ps,) in cur.execute(
                    "SELECT DISTINCT police_station FROM fir_records WHERE UPPER(district) = UPPER(?) AND police_station IS NOT NULL",
                    (district,),
                ):
                    if ps and ps.strip():
                        stations_set.add(ps.strip().upper())
            conn.close()
        except Exception:
            pass

    return sorted(districts_set), sorted(stations_set)


def prompt_interactive_pipeline(settings: dict, default_chunk_days: int = 30) -> dict | None:
    """
    Prompt user in terminal for District, Police Station, Date Range, and confirmation
    BEFORE launching Chromium. Returns selection dict or None if cancelled.
    """
    db_path = settings["paths"]["database"]
    fmt = "%d/%m/%Y"
    min_date_str = settings["form_constraints"]["date_min"]
    min_dt = datetime.strptime(min_date_str, fmt)
    default_from = settings["scraping"]["search_date_from"]
    default_to = settings["scraping"]["search_date_to"]

    districts, _ = _load_known_locations(db_path)

    print("\n" + "=" * 60)
    print("  MH-Automation  –  INTERACTIVE PIPELINE SETUP")
    print("=" * 60)
    print("  [0] ALL DISTRICTS")
    for idx, dist_name in enumerate(districts, start=1):
        print(f"  [{idx:2d}] {dist_name}")

    try:
        raw_dist = input("\nSelect District [0 = ALL, number, or name]: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None

    selected_district: str | None = None
    if raw_dist and raw_dist != "0":
        if raw_dist.isdigit():
            choice = int(raw_dist)
            if 1 <= choice <= len(districts):
                selected_district = districts[choice - 1]
            else:
                print(f"[ERROR] Invalid district number: {raw_dist}")
                return None
        else:
            upper_in = raw_dist.upper()
            exact = [d for d in districts if d == upper_in]
            partial = [d for d in districts if upper_in in d]
            if exact:
                selected_district = exact[0]
            elif len(partial) == 1:
                selected_district = partial[0]
            else:
                # Allow typing an unlisted MH Unit name directly
                selected_district = upper_in

    selected_station: str | None = None
    if selected_district:
        _, stations = _load_known_locations(db_path, district=selected_district)
        print("\n" + "-" * 60)
        print(f"Police Stations for {selected_district}:")
        print("  [0] ALL STATIONS")
        for idx, ps_name in enumerate(stations, start=1):
            print(f"  [{idx:2d}] {ps_name}")
        if not stations:
            print("  (No cached stations in local DB yet; choose 0 for ALL or type station name)")

        try:
            raw_ps = input("\nSelect Police Station [0 = ALL, number, or name]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None

        if raw_ps and raw_ps != "0":
            if raw_ps.isdigit():
                choice = int(raw_ps)
                if 1 <= choice <= len(stations):
                    selected_station = stations[choice - 1]
                else:
                    print(f"[ERROR] Invalid police station number: {raw_ps}")
                    return None
            else:
                upper_ps = raw_ps.upper()
                exact = [s for s in stations if s == upper_ps]
                partial = [s for s in stations if upper_ps in s]
                if exact:
                    selected_station = exact[0]
                elif len(partial) == 1:
                    selected_station = partial[0]
                else:
                    selected_station = upper_ps

    # Date From & Date To validation loop
    while True:
        try:
            raw_from = input(f"\nDate From (DD/MM/YYYY) [{default_from}]: ").strip() or default_from
            raw_to = input(f"Date To   (DD/MM/YYYY) [{default_to}]: ").strip() or default_to
        except (EOFError, KeyboardInterrupt):
            print()
            return None

        try:
            dt_from = datetime.strptime(raw_from, fmt)
            dt_to = datetime.strptime(raw_to, fmt)
        except ValueError:
            print("[ERROR] Invalid date format. Please use DD/MM/YYYY (e.g. 01/08/2024).")
            continue

        if dt_from < min_dt:
            print(f"[ERROR] Date From must be on or after {min_date_str}.")
            continue
        if dt_to < dt_from:
            print("[ERROR] Date To cannot be earlier than Date From.")
            continue
        break

    span_days = (dt_to - dt_from).days
    eff_chunk_days = default_chunk_days
    if span_days > 85:
        eff_chunk_days = 30
        print(f"[INFO] Date span is {span_days} days (> 85 days); auto-enabling --chunk-days 30.")

    print("\n" + "=" * 60)
    print("  PIPELINE RUN SUMMARY")
    print("=" * 60)
    print(f"  District       : {selected_district or 'ALL DISTRICTS'}")
    print(f"  Police Station : {selected_station or 'ALL STATIONS'}")
    print(f"  Date Range     : {raw_from} -> {raw_to} ({span_days} days)")
    print(f"  Chunk Size     : {eff_chunk_days} days")
    print("  Stages         : 1. Search/Classify -> 2. Download MATCH -> 3. Validate PDFs -> 4. Extract Excel -> 5. Summary")
    print("=" * 60)

    try:
        confirm = input("Start full pipeline? [Y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return None

    if confirm not in ("", "y", "yes"):
        return None

    return {
        "district": selected_district,
        "station": selected_station,
        "date_from": raw_from,
        "date_to": raw_to,
        "chunk_days": eff_chunk_days,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MH-Automation: Maharashtra Police FIR Discovery, BNS Validation & PDF Extraction"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true", help="Run controlled single-district discovery & BNS filter test")
    mode.add_argument("--download-test", action="store_true", help="Run controlled single-FIR PDF download test")
    mode.add_argument("--download", action="store_true", help="Download pending MATCH PDFs from database")
    mode.add_argument("--validate-pdfs", action="store_true", help="Validate downloaded MATCH PDFs against target BNS sections")
    mode.add_argument("--extract", action="store_true", help="Extract VALID PDFs to Excel using copied MP extractor")
    mode.add_argument("--pipeline", action="store_true", help="Run full end-to-end pipeline (discover -> download -> validate -> extract)")
    mode.add_argument("--status", action="store_true", help="Print DB & Excel pipeline status dashboard (no browser)")

    parser.add_argument("--district", type=str, default=None, help='Filter to a single Unit/District (e.g. "AHILYANAGAR")')
    parser.add_argument("--station", type=str, default=None, help='Optional single Police Station filter (e.g. "AHILYANAGAR CAMP POLICE STATION")')
    parser.add_argument("--date-from", type=str, default=None, help='Start date in DD/MM/YYYY format (must be >= 01/01/2017)')
    parser.add_argument("--date-to", type=str, default=None, help='End date in DD/MM/YYYY format (auto-chunked if > chunk-days)')
    parser.add_argument("--chunk-days", type=int, default=30, help="Max days per search chunk (default: 30; MH portal limit < 90)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel worker threads for --validate-pdfs and --extract (default: 4)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of MATCH PDFs to download")
    parser.add_argument("--fir", type=str, default=None, help="Filter download to a specific FIR number or UID")
    parser.add_argument("--revalidate", action="store_true", help="Force revalidation of already-validated PDFs")
    parser.add_argument("--non-interactive", action="store_true", help="Skip interactive prompts in --pipeline mode and use CLI/config defaults")
    return parser


if __name__ == "__main__":
    parser = build_arg_parser()
    args = parser.parse_args()

    settings = load_settings("config/settings.json")

    if args.status:
        print_status_dashboard(settings)
        sys.exit(0)

    # Validate date bounds upfront (wide ranges allowed; automatically chunked via --chunk-days)
    if args.date_from or args.date_to:
        eff_from = args.date_from or settings["scraping"]["search_date_from"]
        eff_to = args.date_to or settings["scraping"]["search_date_to"]
        try:
            fmt = "%d/%m/%Y"
            min_dt = datetime.strptime(settings["form_constraints"]["date_min"], fmt)
            dt_from = datetime.strptime(eff_from, fmt)
            dt_to = datetime.strptime(eff_to, fmt)
            if dt_from < min_dt:
                raise ValueError(f"Date From {eff_from} is before {settings['form_constraints']['date_min']}")
            if dt_to < dt_from:
                raise ValueError(f"Date To {eff_to} is before Date From {eff_from}")
        except ValueError as exc:
            parser.error(str(exc))

    setup_logging(settings["paths"]["logs_dir"])
    logger = logging.getLogger("mh_automation")
    logger.info("Starting MH Automation")

    if args.download_test:
        logger.info("Mode: DOWNLOAD TEST (single MATCH FIR, one PDF)")
        asyncio.run(run_download_test(settings))
    elif args.download:
        logger.info("Mode: DOWNLOAD MATCH PDFs")
        asyncio.run(
            run_download_matches(
                settings,
                limit=args.limit,
                fir_filter=args.fir,
                district_filter=args.district,
                station_filter=args.station,
                date_from_filter=args.date_from,
            )
        )
    elif args.test:
        logger.info("Mode: CONTROLLED TEST (Section 15)")
        asyncio.run(run_test(settings))
    elif args.validate_pdfs:
        logger.info("Mode: BNS PDF VALIDATION")
        db = Database(settings["paths"]["database"])
        run_pdf_validation(db, settings, revalidate=args.revalidate, workers=args.workers)
    elif args.extract:
        logger.info("Mode: MP PDF EXTRACTOR & EXCEL")
        db = Database(settings["paths"]["database"])
        run_mp_extraction(db, settings, workers=args.workers)
    elif args.pipeline:
        eff_district = args.district
        eff_station = args.station
        eff_date_from = args.date_from
        eff_date_to = args.date_to
        eff_chunk_days = args.chunk_days

        if not args.non_interactive and not any([args.district, args.station, args.date_from, args.date_to]):
            sel = prompt_interactive_pipeline(settings, default_chunk_days=args.chunk_days)
            if sel is None:
                print("Pipeline cancelled.")
                sys.exit(0)
            eff_district = sel["district"]
            eff_station = sel["station"]
            eff_date_from = sel["date_from"]
            eff_date_to = sel["date_to"]
            eff_chunk_days = sel["chunk_days"]

        logger.info("Mode: FULL PIPELINE")
        asyncio.run(
            run_pipeline(
                settings,
                revalidate=args.revalidate,
                limit=args.limit,
                district_filter=eff_district,
                station_filter=eff_station,
                date_from=eff_date_from,
                date_to=eff_date_to,
                chunk_days=eff_chunk_days,
                workers=args.workers,
            )
        )
    else:
        logger.info("Mode: FULL AUTOMATION (Discovery & Website Classification)")
        asyncio.run(
            run_full(
                settings,
                district_filter=args.district,
                station_filter=args.station,
                date_from=args.date_from,
                date_to=args.date_to,
                chunk_days=args.chunk_days,
            )
        )
