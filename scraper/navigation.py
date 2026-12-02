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
    Uses domcontentloaded + explicit visibility check with retry/backoff.
    """
    fir_url = settings["fir_page_url"]
    nav_timeout = max(int(settings["browser"].get("page_load_timeout_ms", 60000)), 90000)
    district_sel = settings["selectors"]["district_dropdown"]
    backoff = [5, 15, 30]
    logger.info("Resetting search form (reloading FIR page)")

    for attempt in range(1, 4):
        try:
            await page.goto(fir_url, wait_until="domcontentloaded", timeout=nav_timeout)
            await page.wait_for_selector(district_sel, state="visible", timeout=60000)
            await asyncio.sleep(2)
            logger.info("Form reset complete")
            return
        except Exception as exc:
            logger.warning(f"Form reset attempt {attempt}/3 failed: {exc}")
            if attempt < 3:
                await asyncio.sleep(backoff[attempt - 1])
            else:
                raise
