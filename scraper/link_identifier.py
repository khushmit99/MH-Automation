"""
link_identifier.py – PDF download link identification for MH-Automation.

CONFIRMED from live inspection:
  Download mechanism = input[type='submit'] ASP.NET postback button
  Button ID pattern  : ContentPlaceHolder1_gdvDeadBody_btnDownload_{data_idx}
  Button name pattern: ctl00$ContentPlaceHolder1$gdvDeadBody$ctl{N}$btnDownload

When clicked, this button performs an ASP.NET __doPostBack.
The postback likely opens a PDF in a new tab or triggers a file download.
This module probes the actual behaviour of the first record's download button.

Phase 1 responsibility: IDENTIFY the mechanism. Do NOT bulk download.
"""
import asyncio
import logging
from playwright.async_api import Page, BrowserContext

logger = logging.getLogger("mh_automation")


async def identify_download_mechanism(
    page: Page,
    context: BrowserContext,
    data_idx: int,
    settings: dict,
) -> dict:
    """
    Probe the download mechanism for a specific data row (by data_idx).
    Returns info dict describing what clicking the button does.
    Phase 1 only — identifies, does not bulk download.
    """
    prefix  = "ContentPlaceHolder1_gdvDeadBody"
    btn_id  = f"{prefix}_btnDownload_{data_idx}"
    timeout = settings["browser"]["page_load_timeout_ms"]
    info    = {
        "type":      "unknown",
        "url":       None,
        "mechanism": None,
        "notes":     f"button_id={btn_id}",
    }

    btn = page.locator(f"#{btn_id}")
    if await btn.count() == 0:
        info["notes"] = f"Button #{btn_id} not found on page"
        logger.warning(info["notes"])
        return info

    logger.info(f"Probing download for data row {data_idx} (#{btn_id})")

    # Attempt 1: Expect a new tab (PDF viewer)
    try:
        async with context.expect_page(timeout=10000) as new_page_info:
            await btn.click()
        new_page = await new_page_info.value
        await new_page.wait_for_load_state("domcontentloaded", timeout=timeout)
        new_url = new_page.url
        logger.info(f"Download opened new tab: {new_url}")

        info["type"]      = "new_tab_pdf" if ".pdf" in new_url.lower() else "new_tab_page"
        info["url"]       = new_url
        info["mechanism"] = "click_new_tab"
        info["notes"]     = f"Opens: {new_url}"

        await new_page.close()
        return info

    except Exception as ex1:
        logger.debug(f"New tab probe: {ex1}")

    # Attempt 2: Expect a download event
    try:
        async with page.expect_download(timeout=10000) as dl_info:
            await btn.click()
        dl = await dl_info.value
        info["type"]      = "file_download"
        info["url"]       = dl.url
        info["mechanism"] = "playwright_download_event"
        info["notes"]     = f"filename={dl.suggested_filename}"
        logger.info(f"Download event captured: {dl.url} filename={dl.suggested_filename}")
        await dl.cancel()
        return info

    except Exception as ex2:
        logger.debug(f"Download event probe: {ex2}")

    # Attempt 3: Same-page navigation
    before_url = page.url
    try:
        await btn.click()
        await asyncio.sleep(4)
        after_url = page.url
        if after_url != before_url:
            info["type"]      = "page_redirect"
            info["url"]       = after_url
            info["mechanism"] = "same_page_redirect"
            info["notes"]     = f"Redirected to: {after_url}"
            logger.info(f"Download redirected to: {after_url}")
        else:
            info["notes"] = "Click did not navigate away from results page"
            logger.warning("Download click had no detectable effect")
    except Exception as ex3:
        info["notes"] = f"All probe attempts failed: {ex3}"
        logger.error(f"Download identification failed: {ex3}")

    return info


def build_fir_id(record: dict) -> str:
    """
    Build a stable, unique FIR identifier from confirmed fields.
    Uses district + police_station + year + fir_number.

    Does NOT use sr_no (changes between searches) or fir_formatted
    directly, since the numeric fir_number + year is sufficient.
    """
    district = (record.get("district") or "").strip().upper().replace(" ", "_")
    ps       = (record.get("police_station") or "").strip().upper().replace(" ", "_")
    year     = (record.get("year") or "").strip()
    fir_no   = (record.get("fir_number") or "").strip()
    return f"{district}|{ps}|{year}|{fir_no}"
