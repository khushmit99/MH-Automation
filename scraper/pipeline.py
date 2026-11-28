"""
pipeline.py – PDF BNS validation and MP PDF extractor / Excel integration
for MH-Automation.

Processing order:
  1. Confirm website record is MATCH.
  2. Confirm download_status is COMPLETED.
  3. Confirm downloaded PDF exists and is valid.
  4. Extract searchable text from the complete PDF & apply BNS validation.
  5. Only VALID PDFs proceed to the copied MP PDF extractor & Excel report.
  6. INVALID PDFs are skipped and logged.
  7. REVIEW_REQUIRED PDFs are held for manual review.
"""
import csv
import json
import logging
import os
from collections import Counter
from pathlib import Path

from database.database import Database
from pdf_validator.bns_validator import BNSValidator, compare_website_and_pdf
from scraper.pdf_downloader import validate_pdf_file

logger = logging.getLogger("mh_automation")


def run_pdf_validation(
    db: Database,
    settings: dict,
    revalidate: bool = False,
) -> dict:
    """
    Validate all downloaded MATCH PDFs against target BNS sections.
    Saves results to DB and writes a separate validation summary CSV.
    """
    validator = BNSValidator.from_settings(settings)
    min_size = settings.get("download", {}).get("pdf_min_size_bytes", 1024)
    records = db.get_firs_for_validation(revalidate=revalidate)

    logger.info("=" * 60)
    logger.info("MH-Automation  -  BNS PDF VALIDATION")
    logger.info(f"Eligible downloaded MATCH records to check: {len(records)}")
    logger.info("=" * 60)

    summary_counts = Counter()
    category_counts = Counter()
    rejection_reasons: list[tuple[str, str, str]] = []

    for rec in records:
        fir_uid = rec["fir_uid"]
        fir_num = rec.get("fir_formatted") or rec.get("fir_number") or fir_uid
        pdf_path = rec.get("download_path") or ""

        # Step 3: Confirm downloaded PDF exists and is valid binary PDF
        bin_check = validate_pdf_file(pdf_path, min_size_bytes=min_size)
        if not bin_check["valid"]:
            result = {
                "valid": False,
                "status": "FAILED",
                "mode": validator.mode,
                "sections_found": [],
                "target_sections_found": [],
                "act_identified": None,
                "original_text": "",
                "normalized_text": "",
                "reason": bin_check["reason"],
                "pdf_path": pdf_path,
            }
            db.update_validation_result(fir_uid, result)
            summary_counts["FAILED"] += 1
            rejection_reasons.append((fir_num, "FAILED", result["reason"]))
            logger.error(f"[FAILED] FIR {fir_num}: {result['reason']}")
            continue

        # Step 4-6: Extract text & apply BNS target validation
        result = validator.validate_pdf(pdf_path)

        # Secondary verification: compare with website matching sections
        try:
            web_secs = json.loads(rec.get("matching_sections") or "[]")
        except Exception:
            web_secs = []
        result = compare_website_and_pdf(web_secs, result)

        db.update_validation_result(fir_uid, result, pdf_size=bin_check["size_bytes"])
        status = result["status"]
        summary_counts[status] += 1

        if status == "VALID":
            for sec in result.get("target_sections_found", []):
                category_counts[sec] += 1
            logger.info(
                f"[VALID] FIR {fir_num}: {result['reason']} | Act={result.get('act_identified')}"
            )
        elif status == "REVIEW_REQUIRED":
            rejection_reasons.append((fir_num, "REVIEW_REQUIRED", result["reason"]))
            logger.warning(f"[REVIEW_REQUIRED] FIR {fir_num}: {result['reason']}")
        else:
            rejection_reasons.append((fir_num, status, result["reason"]))
            logger.warning(f"[{status}] FIR {fir_num}: {result['reason']}")

    # Write separate validation summary CSV (does not alter MP Excel format)
    summary_csv = settings.get("output", {}).get(
        "validation_summary_csv", "output/validation_summary.csv"
    )
    _write_validation_summary_csv(db, summary_csv)

    logger.info("=" * 60)
    logger.info("BNS PDF VALIDATION SUMMARY")
    logger.info(f"  PDFs checked    : {len(records)}")
    logger.info(f"  VALID           : {summary_counts['VALID']}")
    logger.info(f"  INVALID         : {summary_counts['INVALID']}")
    logger.info(f"  REVIEW_REQUIRED : {summary_counts['REVIEW_REQUIRED']}")
    logger.info(f"  FAILED          : {summary_counts['FAILED']}")
    if category_counts:
        logger.info(f"  Target sections : {dict(category_counts)}")
    if rejection_reasons:
        logger.info("  Non-VALID details:")
        for fir_num, st, rsn in rejection_reasons[:20]:
            logger.info(f"    - {fir_num} [{st}]: {rsn}")
    logger.info(f"  Summary CSV     : {summary_csv}")
    logger.info("=" * 60)

    return {
        "checked": len(records),
        "VALID": summary_counts["VALID"],
        "INVALID": summary_counts["INVALID"],
        "REVIEW_REQUIRED": summary_counts["REVIEW_REQUIRED"],
        "FAILED": summary_counts["FAILED"],
        "categories": dict(category_counts),
        "summary_csv": summary_csv,
    }


def _write_validation_summary_csv(db: Database, csv_path: str) -> None:
    """Write a standalone validation summary CSV without touching the MP Excel report."""
    os.makedirs(os.path.dirname(csv_path) or ".", exist_ok=True)
    rows = db.get_all_firs()
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "fir_uid", "district", "police_station", "fir_formatted",
            "registration_date", "website_sections", "identified_act",
            "match_status", "download_status", "validation_status",
            "target_sections_found", "validation_reason", "extraction_status",
        ])
        for r in rows:
            writer.writerow([
                r.get("fir_uid", ""),
                r.get("district", ""),
                r.get("police_station", ""),
                r.get("fir_formatted", ""),
                r.get("registration_date", ""),
                r.get("sections", ""),
                r.get("identified_act", ""),
                r.get("match_status", ""),
                r.get("download_status", ""),
                r.get("validation_status", ""),
                r.get("target_sections_found", ""),
                r.get("validation_reason", ""),
                r.get("extraction_status", ""),
            ])


def run_mp_extraction(db: Database, settings: dict) -> dict:
    """
    Run the copied MP PDF extractor ONLY on records where:
      - match_status == 'MATCH'
      - download_status == 'COMPLETED'
      - validation_status == 'VALID'
      - extraction_status != 'COMPLETED'

    Appends extracted records to the MP-format Excel report.
    """
    from mp_extractor.extractor import FIRDataExtractor
    from mp_extractor.excel_writer import LiveExcelWriter

    excel_path = Path(
        settings.get("output", {}).get("excel_report", "output/MH_FIR_Master_Report.xlsx")
    )
    excel_path.parent.mkdir(parents=True, exist_ok=True)

    records = db.get_firs_for_extraction()
    logger.info("=" * 60)
    logger.info("MH-Automation  -  MP PDF EXTRACTOR & EXCEL REPORT")
    logger.info(f"VALID PDFs queued for extraction: {len(records)}")
    logger.info(f"Excel output: {excel_path}")
    logger.info("=" * 60)

    if not records:
        logger.info("No new VALID PDFs pending extraction.")
        return {"queued": 0, "extracted": 0, "failed": 0, "excel_path": str(excel_path)}

    extractor = FIRDataExtractor()
    writer = LiveExcelWriter(output_file=excel_path)
    writer.open()

    extracted_ok = 0
    extracted_fail = 0

    try:
        for rec in records:
            fir_uid = rec["fir_uid"]
            fir_num = rec.get("fir_formatted") or rec.get("fir_number") or fir_uid
            pdf_path = rec.get("download_path") or ""

            if not pdf_path or not os.path.exists(pdf_path):
                logger.error(f"[EXTRACT FAILED] FIR {fir_num}: PDF missing at {pdf_path}")
                db.update_extraction_status(fir_uid, "FAILED")
                extracted_fail += 1
                continue

            try:
                fir_data = extractor.extract_from_pdf(pdf_path)
                if not fir_data:
                    logger.error(f"[EXTRACT FAILED] FIR {fir_num}: Extractor returned no data")
                    db.update_extraction_status(fir_uid, "FAILED")
                    extracted_fail += 1
                    continue

                # Fill & normalize English location metadata using 3-layer MH translator + DB fallback
                from mp_extractor.location_mappings import translate_mh_location
                db_dist = rec.get("district", "")
                db_ps = rec.get("police_station", "")
                fir_data["db_district"] = db_dist
                fir_data["db_police_station"] = db_ps
                fir_data["court_name"] = translate_mh_location(
                    fir_data.get("court_name") or "", kind="district", db_fallback=db_dist
                )
                fir_data["district"] = translate_mh_location(
                    fir_data.get("district") or fir_data["court_name"], kind="district", db_fallback=db_dist
                )
                fir_data["police_station_name"] = translate_mh_location(
                    fir_data.get("police_station_name") or "", kind="station", db_fallback=db_ps
                )
                fir_data.setdefault("fir_no", rec.get("fir_formatted") or rec.get("fir_number", ""))

                writer.append_fir(fir_data, source_link=pdf_path)
                db.update_extraction_status(fir_uid, "COMPLETED")
                extracted_ok += 1
                logger.info(f"[EXTRACTED] FIR {fir_num} -> added to {excel_path.name}")
            except Exception as exc:
                logger.error(f"[EXTRACT FAILED] FIR {fir_num}: {exc}", exc_info=True)
                db.update_extraction_status(fir_uid, "FAILED")
                extracted_fail += 1
    finally:
        writer.close()

    logger.info("=" * 60)
    logger.info(f"EXTRACTION COMPLETE: ok={extracted_ok} | failed={extracted_fail}")
    logger.info("=" * 60)
    return {
        "queued": len(records),
        "extracted": extracted_ok,
        "failed": extracted_fail,
        "excel_path": str(excel_path),
    }
