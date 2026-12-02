"""
pdf_downloader.py – PDF download lifecycle management for MH-Automation.

Handles the entire download process for one MATCH FIR record:
  PENDING → REQUEST_INITIATED → DOWNLOADING → COMPLETED / FAILED / REVIEW_REQUIRED

CRITICAL RULES:
  - Click the Download button EXACTLY ONCE per FIR.
  - Use page.expect_download() — the Maharashtra site fires a Playwright download
    event (ASP.NET postback → binary response), NOT a new tab.
  - Use configurable timeouts from settings["download"].
  - Validate the resulting file (existence, size, PDF signature, no HTML error page).
  - Never overwrite a valid existing download.
"""

import asyncio
import logging
import os
import time
from datetime import datetime

from playwright.async_api import Page, BrowserContext

logger = logging.getLogger("mh_automation")

# Canonical download status values
DOWNLOAD_STATUS_PENDING           = "PENDING"
DOWNLOAD_STATUS_REQUEST_INITIATED = "REQUEST_INITIATED"
DOWNLOAD_STATUS_DOWNLOADING       = "DOWNLOADING"
DOWNLOAD_STATUS_COMPLETED         = "COMPLETED"
DOWNLOAD_STATUS_FAILED            = "FAILED"
DOWNLOAD_STATUS_UNAVAILABLE       = "UNAVAILABLE"
DOWNLOAD_STATUS_REVIEW_REQUIRED   = "REVIEW_REQUIRED"


def validate_pdf_file(path: str, min_size_bytes: int = 1024) -> dict:
    """
    Validate a downloaded file as a genuine PDF.

    Checks:
      1. File exists on disk.
      2. File size >= min_size_bytes.
      3. First 4 bytes are the PDF magic bytes (%PDF  → 0x25 0x50 0x44 0x46).
      4. File does not contain HTML error-page markers.

    Returns:
      {
        "valid": bool,
        "size_bytes": int | None,
        "reason": str,
      }
    """
    if not os.path.exists(path):
        return {"valid": False, "size_bytes": None, "reason": "File does not exist"}

    size = os.path.getsize(path)
    if size < min_size_bytes:
        return {
            "valid": False,
            "size_bytes": size,
            "reason": f"File too small: {size} bytes (minimum {min_size_bytes})",
        }

    # Check PDF magic bytes
    try:
        with open(path, "rb") as fh:
            header = fh.read(4)
        if header != b"%PDF":
            return {
                "valid": False,
                "size_bytes": size,
                "reason": f"Not a PDF — magic bytes: {header!r}",
            }
    except OSError as e:
        return {"valid": False, "size_bytes": size, "reason": f"Cannot read file: {e}"}

    # Check for HTML error page
    try:
        with open(path, "rb") as fh:
            sample = fh.read(2048).decode("utf-8", errors="ignore").lower()
        html_markers = ["<html", "<!doctype", "<head", "error", "exception", "object moved"]
        for marker in html_markers:
            if marker in sample:
                return {
                    "valid": False,
                    "size_bytes": size,
                    "reason": f"File appears to be an HTML error page (found: {marker!r})",
                }
    except OSError:
        pass  # Already verified magic bytes; skip HTML check if unreadable

    return {"valid": True, "size_bytes": size, "reason": "PDF signature verified"}


async def download_fir_pdf(
    page: Page,
    context: BrowserContext,
    settings: dict,
    fir_record: dict,
    data_idx: int,
    save_dir: str,
) -> dict:
    """
    Download the PDF for a single MATCH FIR.

    Args:
        page:       The active FIR search results page.
        context:    The Playwright browser context (not used directly but kept for API consistency).
        settings:   Full settings dict (reads settings["download"] for timeouts).
        fir_record: The FIR record dict (must contain fir_uid, fir_number, district, police_station).
        data_idx:   Zero-based index of the row in the results table (determines button ID).
        save_dir:   Directory where the PDF will be saved.

    Returns:
        {
            "status":        str,         # final DOWNLOAD_STATUS_* value
            "file_path":     str | None,
            "file_size":     int | None,
            "elapsed_ms":    int,         # milliseconds from click to download start
            "fir_uid":       str,
            "notes":         str,
        }
    """
    dl_cfg   = settings.get("download", {})
    start_to = dl_cfg.get("start_timeout_ms",      180_000)   # wait for download to begin
    min_size = dl_cfg.get("pdf_min_size_bytes",      1_024)
    fir_uid  = fir_record.get("fir_uid", f"row_{data_idx}")
    fir_num  = fir_record.get("fir_number", f"unknown_{data_idx}")

    os.makedirs(save_dir, exist_ok=True)

    # Build a stable save path so we can detect prior completions without hitting DB
    # Format: downloads/{fir_uid}.pdf  (fir_uid already encodes district|ps|year|fir_num)
    safe_uid   = fir_uid.replace("|", "_").replace("/", "_").replace("\\", "_")
    save_path  = os.path.join(save_dir, f"{safe_uid}.pdf")

    # ------------------------------------------------------------------ #
    # Guard: skip if a valid PDF already exists for this FIR
    # ------------------------------------------------------------------ #
    if os.path.exists(save_path):
        validation = validate_pdf_file(save_path, min_size)
        if validation["valid"]:
            logger.info(
                f"[INFO] FIR {fir_num}: Valid PDF already downloaded at {save_path} "
                f"({validation['size_bytes']} bytes) — skipping re-download"
            )
            return {
                "status":     DOWNLOAD_STATUS_COMPLETED,
                "file_path":  save_path,
                "file_size":  validation["size_bytes"],
                "elapsed_ms": 0,
                "fir_uid":    fir_uid,
                "notes":      "Already downloaded (skipped re-download)",
            }
        else:
            logger.warning(
                f"[WARNING] FIR {fir_num}: Existing file invalid ({validation['reason']}) — will re-download"
            )
            os.remove(save_path)

    # ------------------------------------------------------------------ #
    # Build download button selector
    # ASP.NET GridView pattern: ContentPlaceHolder1_gdvDeadBody_btnDownload_{data_idx}
    # ------------------------------------------------------------------ #
    btn_id  = f"ContentPlaceHolder1_gdvDeadBody_btnDownload_{data_idx}"
    btn_sel = f"#{btn_id}"

    # Verify button exists before clicking
    btn_count = await page.locator(btn_sel).count()
    if btn_count == 0:
        msg = f"Download button not found: {btn_sel}"
        logger.error(f"[ERROR] FIR {fir_num}: {msg}")
        return {
            "status":     DOWNLOAD_STATUS_FAILED,
            "file_path":  None,
            "file_size":  None,
            "elapsed_ms": 0,
            "fir_uid":    fir_uid,
            "notes":      msg,
        }

    # ------------------------------------------------------------------ #
    # Phase 1 – REQUEST_INITIATED: single click, race download vs HTML postback
    # ------------------------------------------------------------------ #
    logger.info(f"[INFO] FIR {fir_num}: Download requested (button: {btn_id})")

    t_start = time.monotonic()
    loop = asyncio.get_running_loop()
    download_future: asyncio.Future = loop.create_future()
    html_postback_future: asyncio.Future = loop.create_future()

    def _on_download(dl) -> None:
        if not download_future.done():
            download_future.set_result(dl)

    def _on_response(resp) -> None:
        try:
            if "PublishedFIRs.aspx" not in resp.url:
                return
            if resp.request.method != "POST":
                return
            ct = (resp.headers.get("content-type") or "").lower()
            cd = (resp.headers.get("content-disposition") or "").lower()
            # Capture 3xx session redirects AND 200 text/html form resets without attachment
            is_redirect = 300 <= resp.status < 400 and "attachment" not in cd
            is_html_reset = "text/html" in ct and "attachment" not in cd
            if is_redirect or is_html_reset:
                if not html_postback_future.done():
                    html_postback_future.set_result({
                        "status": resp.status,
                        "content_type": ct,
                    })
        except Exception:
            pass

    page.on("download", _on_download)
    page.on("response", _on_response)

    click_task = None
    try:
        logger.info(f"[INFO] FIR {fir_num}: Waiting for server response (timeout {start_to/1000:.0f}s)")
        click_task = asyncio.create_task(page.locator(btn_sel).click(timeout=start_to))

        done, _ = await asyncio.wait(
            {download_future, html_postback_future},
            timeout=start_to / 1000.0,
            return_when=asyncio.FIRST_COMPLETED,
        )

        # If HTML postback arrived first, give a brief 1s grace window in case download also fires
        if html_postback_future in done and not download_future.done():
            try:
                await asyncio.wait_for(asyncio.shield(download_future), timeout=1.0)
            except asyncio.TimeoutError:
                pass

        if download_future.done():
            download = download_future.result()
            elapsed_to_start_ms = int((time.monotonic() - t_start) * 1000)
            suggested_name = download.suggested_filename or f"{safe_uid}.pdf"
            logger.info(
                f"[INFO] FIR {fir_num}: Download started — "
                f"filename={suggested_name!r}, initiation={elapsed_to_start_ms}ms"
            )
        elif html_postback_future.done():
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            info = html_postback_future.result()
            status_code = int(info.get("status") or 0)
            if 300 <= status_code < 400:
                msg = (
                    f"Session expired/redirected (HTTP {status_code}, "
                    f"ct={info['content_type']!r}) in {elapsed_ms}ms"
                )
                logger.warning(
                    f"[SESSION_REDIRECT] FIR {fir_num}: HTTP {status_code} redirect "
                    f"instead of PDF in {elapsed_ms}ms — will reload session & retry"
                )
                return {
                    "status":           DOWNLOAD_STATUS_FAILED,
                    "session_redirect": True,
                    "file_path":        None,
                    "file_size":        None,
                    "elapsed_ms":       elapsed_ms,
                    "fir_uid":          fir_uid,
                    "notes":            msg,
                }
            msg = (
                f"Server returned HTML form reset instead of PDF attachment "
                f"(status={info['status']}, ct={info['content_type']!r}) in {elapsed_ms}ms"
            )
            logger.warning(f"[UNAVAILABLE] FIR {fir_num}: {msg}")
            return {
                "status":     DOWNLOAD_STATUS_UNAVAILABLE,
                "file_path":  None,
                "file_size":  None,
                "elapsed_ms": elapsed_ms,
                "fir_uid":    fir_uid,
                "notes":      msg,
            }
        else:
            elapsed_ms = int((time.monotonic() - t_start) * 1000)
            msg = f"Download failed to start after {elapsed_ms}ms: Timeout {start_to}ms exceeded"
            logger.error(f"[ERROR] FIR {fir_num}: {msg}")
            return {
                "status":     DOWNLOAD_STATUS_FAILED,
                "file_path":  None,
                "file_size":  None,
                "elapsed_ms": elapsed_ms,
                "fir_uid":    fir_uid,
                "notes":      msg,
            }

    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t_start) * 1000)
        msg = f"Download failed to start after {elapsed_ms}ms: {exc}"
        logger.error(f"[ERROR] FIR {fir_num}: {msg}")
        return {
            "status":     DOWNLOAD_STATUS_FAILED,
            "file_path":  None,
            "file_size":  None,
            "elapsed_ms": elapsed_ms,
            "fir_uid":    fir_uid,
            "notes":      msg,
        }
    finally:
        page.remove_listener("download", _on_download)
        page.remove_listener("response", _on_response)
        if click_task and not click_task.done():
            click_task.cancel()
            try:
                await click_task
            except (asyncio.CancelledError, Exception):
                pass

    # ------------------------------------------------------------------ #
    # Phase 2 – DOWNLOADING: save file to disk (waits for completion)
    # ------------------------------------------------------------------ #
    logger.info(f"[INFO] FIR {fir_num}: Saving PDF to {save_path}")

    try:
        await download.save_as(save_path)
        elapsed_total_ms = int((time.monotonic() - t_start) * 1000)
        logger.info(
            f"[INFO] FIR {fir_num}: Download completed — "
            f"total elapsed={elapsed_total_ms}ms"
        )
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t_start) * 1000)
        msg = f"Failed to save download after {elapsed_ms}ms: {exc}"
        logger.error(f"[ERROR] FIR {fir_num}: {msg}")
        return {
            "status":     DOWNLOAD_STATUS_FAILED,
            "file_path":  None,
            "file_size":  None,
            "elapsed_ms": elapsed_ms,
            "fir_uid":    fir_uid,
            "notes":      msg,
        }

    # ------------------------------------------------------------------ #
    # Phase 3 – Validate PDF
    # ------------------------------------------------------------------ #
    logger.info(f"[INFO] FIR {fir_num}: Validating PDF")
    validation = validate_pdf_file(save_path, min_size)

    if validation["valid"]:
        logger.info(
            f"[INFO] FIR {fir_num}: PDF verified successfully "
            f"({validation['size_bytes']} bytes, elapsed={elapsed_total_ms}ms)"
        )
        return {
            "status":     DOWNLOAD_STATUS_COMPLETED,
            "file_path":  save_path,
            "file_size":  validation["size_bytes"],
            "elapsed_ms": elapsed_total_ms,
            "fir_uid":    fir_uid,
            "notes":      f"PDF verified | initiation={elapsed_to_start_ms}ms | total={elapsed_total_ms}ms",
        }
    else:
        msg = f"PDF validation failed: {validation['reason']}"
        logger.error(f"[ERROR] FIR {fir_num}: {msg}")
        # Remove the invalid file
        try:
            os.remove(save_path)
        except OSError:
            pass
        return {
            "status":     DOWNLOAD_STATUS_REVIEW_REQUIRED,
            "file_path":  None,
            "file_size":  validation.get("size_bytes"),
            "elapsed_ms": elapsed_total_ms,
            "fir_uid":    fir_uid,
            "notes":      msg,
        }


async def download_fir_pdf_with_retry(
    page: Page,
    context: BrowserContext,
    settings: dict,
    fir_record: dict,
    data_idx: int,
    save_dir: str,
    refresh_search_fn=None,
) -> dict:
    """
    Download PDF for a MATCH FIR with safe retry/backoff on timeout or failure.

    Rules:
      - Never double-clicks while a request is active (each attempt clicks ONCE
        and waits for the full timeout or error).
      - Between retries, waits with backoff, then calls refresh_search_fn()
        to reload the search results and re-verify the FIR's current data_idx.
    """
    dl_cfg = settings.get("download", {})
    max_retries = int(dl_cfg.get("max_retries", 2))
    backoff_sec = float(dl_cfg.get("retry_backoff_seconds", 5))
    fir_num = fir_record.get("fir_formatted") or fir_record.get("fir_number", "?")
    fir_uid = fir_record.get("fir_uid", "")

    current_idx = data_idx
    last_result = None

    for attempt in range(1, max_retries + 2):
        if attempt > 1:
            wait_s = backoff_sec * (attempt - 1)
            redirect_note = (
                " (session 302 redirect recovery)"
                if last_result and last_result.get("session_redirect")
                else ""
            )
            logger.warning(
                f"[RETRY] FIR {fir_num}: Attempt {attempt}/{max_retries + 1}"
                f"{redirect_note} after {wait_s:.0f}s backoff..."
            )
            await asyncio.sleep(wait_s)
            if refresh_search_fn is not None:
                new_idx = await refresh_search_fn(fir_uid)
                if new_idx is None:
                    msg = f"Could not re-verify row index for {fir_uid} after reload"
                    logger.error(f"[ERROR] FIR {fir_num}: {msg}")
                    return {
                        "status": DOWNLOAD_STATUS_FAILED,
                        "file_path": None,
                        "file_size": None,
                        "elapsed_ms": 0,
                        "fir_uid": fir_uid,
                        "notes": msg,
                    }
                current_idx = new_idx
                logger.info(f"[RETRY] FIR {fir_num}: Re-verified row index data_idx={current_idx}")

        res = await download_fir_pdf(
            page=page,
            context=context,
            settings=settings,
            fir_record=fir_record,
            data_idx=current_idx,
            save_dir=save_dir,
        )
        last_result = res
        if res["status"] in (
            DOWNLOAD_STATUS_COMPLETED,
            DOWNLOAD_STATUS_UNAVAILABLE,
            DOWNLOAD_STATUS_REVIEW_REQUIRED,
        ):
            return res

    return last_result
