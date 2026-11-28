"""
dropdowns.py – Dropdown inspection and selection for MH-Automation.

Confirmed element IDs from live inspection:
  District  : #ContentPlaceHolder1_ddlDistrict
  PS        : #ContentPlaceHolder1_ddlPoliceStation
  View Rec  : #ContentPlaceHolder1_ucRecordView_ddlPageSize

District dropdown uses an ASP.NET __doPostBack onchange to reload
Police Station options via a full-page postback (not pure AJAX).
"""
import asyncio
import logging
from playwright.async_api import Page

logger = logging.getLogger("mh_automation")


async def _get_options(page: Page, selector: str) -> list[dict]:
    """Return all <option> elements as [{"value": ..., "text": ...}]."""
    options = []
    for opt in await page.locator(f"{selector} option").all():
        v = await opt.get_attribute("value")
        t = (await opt.inner_text()).strip()
        options.append({"value": v, "text": t})
    return options


async def get_district_options(page: Page, settings: dict) -> list[dict]:
    """
    Return all available district options (excluding the blank 'Select' entry).
    """
    sel = settings["selectors"]["district_dropdown"]
    logger.info("Loading district (Unit) options")
    opts = await _get_options(page, sel)
    valid = [o for o in opts if (o.get("value") or "").strip() not in ("", "Select", "0", "-1")]
    logger.info(f"Districts available: {len(valid)}")
    return valid


async def select_district(page: Page, settings: dict, district_value: str, district_name: str) -> None:
    """
    Select a district and wait for the Police Station dropdown to reload.
    The site uses an ASP.NET postback triggered by onchange, so we wait
    for networkidle after the selection.
    """
    sel     = settings["selectors"]["district_dropdown"]
    wait_ms = settings["browser"]["ajax_wait_ms"]
    timeout = settings["browser"]["page_load_timeout_ms"]

    logger.info(f"Selecting district: {district_name} (value={district_value})")
    await page.locator(sel).select_option(value=district_value)

    # The postback reloads the page (or updates PS dropdown via postback)
    await asyncio.sleep(wait_ms / 1000)
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass  # Tolerate timeout; content may already be loaded
    await asyncio.sleep(2)
    logger.info(f"District selected: {district_name}")


async def get_police_station_options(page: Page, settings: dict) -> list[dict]:
    """
    Return all Police Station options after a district has been selected.
    """
    sel = settings["selectors"]["police_station_dropdown"]
    logger.info("Loading Police Station options")
    opts = await _get_options(page, sel)
    valid = [o for o in opts if (o.get("value") or "").strip() not in ("", "Select", "0", "-1")]
    logger.info(f"Police Stations available: {len(valid)}")
    return valid


async def select_police_station(page: Page, settings: dict, ps_value: str, ps_name: str) -> None:
    """Select a Police Station from the dependent dropdown."""
    sel = settings["selectors"]["police_station_dropdown"]
    logger.info(f"Selecting Police Station: {ps_name} (value={ps_value})")
    await page.locator(sel).select_option(value=ps_value)
    await asyncio.sleep(1)
    logger.info(f"Police Station selected: {ps_name}")


async def set_view_record(page: Page, settings: dict, count: int = 50) -> None:
    """
    Set the View Record dropdown to the desired value.
    Valid values: 10, 20, 30, 40, 50.
    """
    sel = settings["selectors"]["view_record_dropdown"]
    allowed = settings["form_constraints"]["view_record_options"]
    if count not in allowed:
        count = settings["form_constraints"]["view_record_max"]
    logger.info(f"Setting View Record to: {count}")
    await page.locator(sel).select_option(value=str(count))
    await asyncio.sleep(1)
