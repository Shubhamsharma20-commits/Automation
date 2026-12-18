"""Complete the Paytm/Juspay test-bank payment in a real (headless) browser.

INITIATE_TRANSACTION returns a payment link (results.payment.authentication.url).
Opening it lands on the Paytm mock-bank page, which has a Success button. Clicking it
fires the ICICINBUsrBtnStatus request, e.g.

    .../mockbank/ICICINBUsrBtnStatus.asp?id=abfrltest-SA787693974-1&status=success&bid=12995415206

where the id contains the order number created by CREATE_ORDER.
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from playwright.sync_api import Playwright

log = logging.getLogger("abfrl")

STATUS_PATH = "ICICINBUsrBtnStatus"
# Requests that appear only once the bank has handed the result back to the merchant.
DONE_MARKERS = ("pgcallback", "/v2/pay/response/")
BID_RE = re.compile(r"[?&]bid=(\d+)")

# Any button / link / input whose visible text or value says "success".
SUCCESS_XPATH = (
    "xpath=//*[self::button or self::a or self::input]"
    "[contains(translate(@value,'SUCES','suces'),'success')"
    " or contains(translate(normalize-space(.),'SUCES','suces'),'success')]"
)


def click_success(pw: Playwright, auth_url: str, out_dir: Path, user_agent: str, timeout_s: int = 60) -> dict:
    """Open `auth_url`, click the Success button, return what happened."""
    headless = os.getenv("MOCKBANK_HEADLESS", "true").strip().lower() != "false"
    result: dict = {"clicked": False, "status_requests": [], "final_url": "", "error": ""}
    browser = pw.chromium.launch(headless=headless)
    try:
        ctx = browser.new_context(user_agent=user_agent)
        page = ctx.new_page()
        seen: list[str] = []
        ctx.on("request", lambda r: seen.append(r.url))

        page.goto(auth_url, wait_until="load", timeout=timeout_s * 1000)

        deadline = time.time() + timeout_s
        while time.time() < deadline and not result["clicked"]:
            for frame in page.frames:
                try:
                    button = frame.locator(SUCCESS_XPATH).first
                    if button.count() and button.is_visible():
                        button.click(timeout=5000)
                        result["clicked"] = True
                        break
                except Exception as exc:  # noqa: BLE001 - page still loading / navigating
                    result["error"] = str(exc)[:200]
            if not result["clicked"]:
                page.wait_for_timeout(500)

        result["completed"] = False
        if result["clicked"]:
            def seen_any(*parts: str) -> bool:
                return any(part in u for u in list(seen) for part in parts)

            def wait_for(*parts: str, seconds: int) -> bool:
                end = time.time() + seconds
                while time.time() < end and not seen_any(*parts):
                    page.wait_for_timeout(500)
                return seen_any(*parts)

            # 1) the page's status call, 2) the page then posts the result to the bank-response URL.
            wait_for(STATUS_PATH, seconds=30)
            if not wait_for("/bankresponse/", seconds=25):
                # SIT is slow and the page stalled: run the page's own success handler ourselves.
                log.warning("Bank page did not post its result; calling submitSuccessForm() directly")
                for frame in page.frames:
                    try:
                        frame.evaluate("submitSuccessForm()")
                        break
                    except Exception:  # noqa: BLE001 - not in this frame / page navigating
                        continue
                wait_for("/bankresponse/", seconds=30)
            # 3) wait until the bank redirects back to the merchant (this is what completes the payment).
            result["completed"] = wait_for(*DONE_MARKERS, seconds=120)
            page.wait_for_timeout(3000)

        result["final_url"] = page.url
        result["status_requests"] = [u for u in seen if STATUS_PATH in u]
        result["visited"] = [u for u in seen if u.startswith("http")][:40]
        try:
            try:
                page.wait_for_load_state("load", timeout=10000)
            except Exception:  # noqa: BLE001 - snapshot is best effort
                pass
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "mockbank_page.html").write_text(page.content(), encoding="utf-8")
            page.screenshot(path=str(out_dir / "mockbank_page.png"), full_page=True)
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not save mock-bank page snapshot: %s", exc)
    finally:
        browser.close()
    return result


def parse_status_url(url: str) -> tuple[str, str, str]:
    """Return (id, status, bid) from an ICICINBUsrBtnStatus URL."""
    id_m = re.search(r"[?&]id=([^&]+)", url)
    status_m = re.search(r"[?&]status=([^&]+)", url)
    bid_m = BID_RE.search(url)
    return (id_m.group(1) if id_m else "", status_m.group(1) if status_m else "", bid_m.group(1) if bid_m else "")
