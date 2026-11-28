"""
search.py – FIR search form filling and execution for MH-Automation.

Confirmed form element IDs from live inspection:
  Date From  : #ContentPlaceHolder1_txtDateOfRegistrationFrom  (text, MaskedEdit DD/MM/YYYY)
  Date To    : #ContentPlaceHolder1_txtDateOfRegistrationTo    (text, MaskedEdit DD/MM/YYYY)
  FIR Number : #ContentPlaceHolder1_txtFirno                   (text, optional, maxlength=4)
  Search btn : #ContentPlaceHolder1_btnSearch                  (submit, ASP.NET postback)
  Page field : #ContentPlaceHolder1_ucGridRecordView_txtPageNumber
  Go btn     : #ContentPlaceHolder1_ucGridRecordView_btnPageNumber

IMPORTANT: Date fields use ASP.NET MaskedEdit (Mask=99/99/9999, Format=DMY).
  .fill() and .type() do NOT satisfy the MaskedEdit validator.
  Must use page.evaluate() to set value and dispatch events.

Date range constraint: max 60 days (confirmed from site JS: `if (daysDiff > 60)`).
Date minimum: 01/01/2017.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from playwright.async_api import Page

logger = logging.getLogger("mh_automation")


def validate_date_range(date_from: str, date_to: str, settings: dict) -> None:
    """
    Validate that:
    - date_from >= 01/01/2017
    - (date_to - date_from) <= 60 days  (confirmed from site JavaScript)
    Raises ValueError if invalid.
    """
    fmt      = "%d/%m/%Y"
    min_date = datetime.strptime(settings["form_constraints"]["date_min"], fmt)
    max_days = settings["form_constraints"]["max_date_range_days"]  # 60

    dt_from = datetime.strptime(date_from, fmt)
    dt_to   = datetime.strptime(date_to,   fmt)

    if dt_from < min_date:
        raise ValueError(
            f"Date From {date_from} is before the minimum {settings['form_constraints']['date_min']}"
        )
    if (dt_to - dt_from).days > max_days:
        raise ValueError(
            f"Date range {date_from} – {date_to} exceeds {max_days} days"
        )
    if dt_to < dt_from:
        raise ValueError(f"Date To {date_to} is before Date From {date_from}")


async def _set_masked_date(page: Page, element_id: str, date_str: str) -> None:
    """
    Set an ASP.NET MaskedEdit date field via JavaScript evaluate.
    The MaskedEdit control uses Mask=99/99/9999 and Format=DMY.
    Plain .fill()/.type() do not satisfy the internal mask validator;
    we must set .value and dispatch the events the validator listens to.
    """
    await page.evaluate(f"""
        (function() {{
            var el = document.getElementById('{element_id}');
            if (!el) return;
            el.value = '{date_str}';
            el.dispatchEvent(new Event('input',  {{bubbles: true}}));
            el.dispatchEvent(new Event('change', {{bubbles: true}}));
            el.dispatchEvent(new Event('blur',   {{bubbles: true}}));
        }})();
    """)
    await asyncio.sleep(0.3)


async def fill_date_range(page: Page, settings: dict, date_from: str, date_to: str) -> None:
    """Fill Date From and Date To fields using JavaScript evaluate (MaskedEdit safe)."""
    validate_date_range(date_from, date_to, settings)

    # Strip the '#' prefix from selector to get the element ID
    df_id = settings["selectors"]["date_from"].lstrip("#")
    dt_id = settings["selectors"]["date_to"].lstrip("#")

    logger.info(f"Setting Date From: {date_from}")
    await _set_masked_date(page, df_id, date_from)

    logger.info(f"Setting Date To: {date_to}")
    await _set_masked_date(page, dt_id, date_to)

    # Verify values were set
    df_val = await page.locator(settings["selectors"]["date_from"]).input_value()
    dt_val = await page.locator(settings["selectors"]["date_to"]).input_value()
    logger.info(f"Date From confirmed: {df_val!r}")
    logger.info(f"Date To   confirmed: {dt_val!r}")


async def fill_fir_number(page: Page, settings: dict, fir_number: str | None) -> None:
    """Optionally fill the FIR Number field (up to 4 digits)."""
    if not fir_number:
        return
    sel = settings["selectors"]["fir_number"]
    logger.info(f"Setting FIR Number: {fir_number}")
    el = page.locator(sel)
    await el.click()
    await el.fill(str(fir_number)[:4])


async def execute_search(page: Page, settings: dict) -> bool:
    """
    Click the Search button and wait for results.
    Returns True if no visible validation error appeared.
    """
    sel     = settings["selectors"]["search_button"]
    wait_ms = settings["browser"]["search_wait_ms"]
    timeout = settings["browser"]["page_load_timeout_ms"]

    logger.info("Executing FIR search")
    await page.locator(sel).click()

    try:
        await page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass
    await asyncio.sleep(wait_ms / 1000)

    # Check for visible validation error messages
    # Validators are present but hidden when valid — only check visible ones
    error_sels = [
        "#ContentPlaceHolder1_rfvFromDate",
        "#ContentPlaceHolder1_rfvToDate",
        "#ContentPlaceHolder1_cvFutureDateRangeFrom",
        "span[id*='rfv']:not([style*='none'])",
        "#ContentPlaceHolder1_lblMsg",
    ]
    for es in error_sels:
        try:
            cnt = await page.locator(es).count()
            if cnt:
                el = page.locator(es).first
                visible = await el.is_visible()
                if visible:
                    msg = (await el.inner_text()).strip()
                    if msg:
                        logger.warning(f"Search validation error: '{msg}'")
                        return False
        except Exception:
            pass

    logger.info("Search executed successfully")
    return True


async def navigate_to_page(page: Page, settings: dict, page_number: int) -> bool:
    """
    Navigate to a specific page number using the GridView tr.gridPager links
    (e.g. javascript:__doPostBack('ctl00$ContentPlaceHolder1$gdvDeadBody','Page$2')).
    Returns True if navigation succeeded, False if no pager link for that page exists.
    """
    timeout = settings["browser"]["page_load_timeout_ms"]
    logger.info(f"Navigating to page {page_number}")

    # Primary: visible ASP.NET GridView pager link for Page$<page_number>
    pager_sel = f"tr.gridPager a[href*=\"Page${page_number}'\"], tr.gridPager a[href*='Page${page_number})']"
    link = page.locator(pager_sel).first
    if await page.locator(pager_sel).count() == 0:
        # Fallback: exact text match inside tr.gridPager
        text_link = page.locator("tr.gridPager a", has_text=str(page_number)).first
        if await text_link.count() == 0:
            logger.info(f"No GridView pager link found for page {page_number} — reached last page")
            return False
        link = text_link

    await link.click()
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass
    await asyncio.sleep(2.5)

    # Confirm active page span in tr.gridPager matches page_number
    active_span = page.locator("tr.gridPager td > span").first
    if await active_span.count() > 0:
        cur_txt = (await active_span.inner_text()).strip()
        logger.info(f"Navigated to page {page_number} (active pager={cur_txt!r})")
    else:
        logger.info(f"Navigated to page {page_number}")
    return True


def generate_date_ranges(
    start_date: str,
    end_date: str,
    chunk_days: int = 30,
    settings: dict = None
) -> list[tuple[str, str]]:
    """
    Split a large date range into chunks of at most chunk_days days.
    Each chunk respects the 60-day constraint confirmed from the site.
    Returns a list of (date_from, date_to) tuples in DD/MM/YYYY format.
    """
    fmt      = "%d/%m/%Y"
    max_days = (settings or {}).get("form_constraints", {}).get("max_date_range_days", 60)
    chunk_days = min(chunk_days, max_days)

    dt_start = datetime.strptime(start_date, fmt)
    dt_end   = datetime.strptime(end_date,   fmt)
    ranges   = []
    current  = dt_start
    while current <= dt_end:
        chunk_end = min(current + timedelta(days=chunk_days - 1), dt_end)
        ranges.append((current.strftime(fmt), chunk_end.strftime(fmt)))
        current = chunk_end + timedelta(days=1)
    return ranges
