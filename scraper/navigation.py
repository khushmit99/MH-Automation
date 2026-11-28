"""
navigation.py – High-level navigation helpers for MH-Automation.
Coordinates homepage → FIR page flow with error handling and screenshots.
"""
import asyncio
import logging
from playwright.async_api import Page

logger = logging.getLogger("mh_automation")


async def verify_fir_page(page: Page, settings: dict) -> bool:
    """
    Verify that the current page is the Published FIR search page.
    Checks URL and presence of the District dropdown.
    """
    expected_url = settings["fir_page_url"]
    district_sel = settings["selectors"]["district_dropdown"]

    url_ok = "PublishedFIRs" in page.url
    el_ok  = await page.locator(district_sel).count() > 0

    if url_ok and el_ok:
        logger.info("FIR page verified: URL and District dropdown present ✓")
        return True
    else:
        logger.warning(
            f"FIR page verification failed: url_ok={url_ok}, district_dropdown={el_ok}, url={page.url}"
        )
        return False


async def reset_form(page: Page, settings: dict) -> None:
    """
    Reset the search form to its default state by reloading the FIR page.
    Used between searches to avoid stale form state.
    """
    fir_url = settings["fir_page_url"]
    timeout = settings["browser"]["page_load_timeout_ms"]
    logger.info("Resetting search form (reloading FIR page)")
    await page.goto(fir_url, wait_until="networkidle", timeout=timeout)
    await asyncio.sleep(3)
    logger.info("Form reset complete")
