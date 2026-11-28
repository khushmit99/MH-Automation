"""
browser.py – Browser lifecycle management for MH-Automation.
Launches Playwright Chromium, handles homepage navigation, and
correctly captures the target=_blank Published FIR page.
"""
import asyncio
import logging
from playwright.async_api import async_playwright, Browser, BrowserContext, Page

logger = logging.getLogger("mh_automation")


class BrowserManager:
    def __init__(self, settings: dict):
        self.settings   = settings
        self.playwright = None
        self.browser: Browser | None       = None
        self.context: BrowserContext | None = None
        self.home_page: Page | None        = None
        self.fir_page:  Page | None        = None

    async def launch(self) -> None:
        """Launch Chromium and open the Maharashtra Police homepage."""
        b_cfg = self.settings["browser"]
        logger.info("Starting Playwright Chromium browser")
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(
            headless=b_cfg.get("headless", False),
            slow_mo=b_cfg.get("slow_mo_ms", 0),
        )
        self.context = await self.browser.new_context(
            viewport={
                "width":  b_cfg.get("viewport_width",  1366),
                "height": b_cfg.get("viewport_height", 900),
            },
            user_agent=b_cfg.get("user_agent", ""),
        )
        self.home_page = await self.context.new_page()
        logger.info("Browser launched successfully")

    async def open_homepage(self) -> None:
        """Navigate to the Maharashtra Police homepage."""
        url     = self.settings["homepage_url"]
        timeout = self.settings["browser"]["page_load_timeout_ms"]
        logger.info(f"Opening Maharashtra Police homepage: {url}")
        await self.home_page.goto(url, wait_until="networkidle", timeout=timeout)
        await asyncio.sleep(2)
        title = await self.home_page.title()
        logger.info(f"Homepage loaded: '{title}'")

    async def navigate_to_fir_page(self) -> Page:
        """
        Click the Published FIR tile (target=_blank) and return the new page.
        Returns the FIR search page.
        """
        link_sel = self.settings["selectors"]["published_fir_link"]
        expected_url = self.settings["fir_page_url"]
        timeout  = self.settings["browser"]["page_load_timeout_ms"]

        logger.info("Locating Published FIR tile on homepage")
        link = self.home_page.locator(link_sel).first
        count = await self.home_page.locator(link_sel).count()
        if count == 0:
            raise RuntimeError(
                f"Published FIR tile not found with selector: {link_sel}"
            )

        logger.info("Clicking Published FIR tile (opens in new tab)")
        async with self.context.expect_page() as new_page_info:
            await link.click()

        self.fir_page = await new_page_info.value
        await self.fir_page.wait_for_load_state("networkidle", timeout=timeout)
        await asyncio.sleep(3)

        actual_url = self.fir_page.url
        logger.info(f"Published FIR page opened: {actual_url}")

        if "PublishedFIRs" not in actual_url:
            raise RuntimeError(
                f"Unexpected URL after clicking Published FIR: {actual_url}"
            )
        logger.info("Published FIR search page verified ✓")
        return self.fir_page

    async def screenshot(self, name: str, page: Page | None = None) -> str:
        """Capture a screenshot. Returns file path."""
        import os
        from datetime import datetime
        pg   = page or self.fir_page or self.home_page
        ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(
            self.settings["paths"]["screenshots_dir"],
            f"{name}_{ts}.png"
        )
        os.makedirs(os.path.dirname(path), exist_ok=True)
        await pg.screenshot(path=path, full_page=True)
        logger.info(f"Screenshot saved: {path}")
        return path

    async def close(self) -> None:
        """Shut down the browser safely. Respects keep_open_after_completion setting."""
        keep_open = self.settings.get("browser", {}).get("keep_open_after_completion", False)
        if keep_open:
            logger.info("keep_open_after_completion=true: browser window left open (stop manually)")
            if self.playwright:
                await self.playwright.stop()
            return
        logger.info("Shutting down browser")
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        logger.info("Browser closed")
