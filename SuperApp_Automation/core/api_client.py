"""Thin wrapper around Playwright's APIRequestContext for the ABFRL gateway.

Every ABFRL call is a POST to /api/abfrl with this envelope:

    {"storeKey": "...", "method": "POST" | "GET",
     "pathParams": {}, "queryParams": {...}, "data": {...}}

The client builds the envelope, sends the right headers for the store host
(test.allensolly.abfrl.in, shopid 2) or the checkout host
(test.checkout.abfrl.in, shopid 1), checks the response and writes every
request/response pair to the run's report folder.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import APIRequestContext, Playwright

from config.settings import Settings

log = logging.getLogger("abfrl")


class ApiStepError(AssertionError):
    """Raised when a step returns a non-2xx status or an error body."""


@dataclass
class SessionState:
    """Values discovered during the run and reused by later steps."""

    customer_id: int = 0
    cart_id: int = 0
    capillary_user_id: int | None = None
    address_id: int | None = None
    order_id: int | None = None
    order_ref: str = ""  # human order number, e.g. SA787693971
    product_attribute_id: int | None = None
    id_cart_product: int | None = None
    delivery_flag: int | None = None  # cart item's estimated_delivery: 0 same-day, 1 next-day
    latitude: str = ""
    longitude: str = ""
    history: list[dict] = field(default_factory=list)


class RunReporter:
    """Saves each call as NN_STORE_KEY.json plus a summary.json at the end."""

    def __init__(self, reports_dir: Path, label: str = ""):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.run_dir = reports_dir / (f"run_{stamp}_{label}" if label else f"run_{stamp}")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.count = 0
        self.steps: list[dict] = []
        self.meta: dict = {}  # e.g. order_ref; written into summary.json

    def save(self, step: str, request: dict, status: int, body: Any, elapsed_ms: int, passed: bool) -> None:
        self.count += 1
        safe_request = dict(request)
        headers = dict(safe_request.get("headers", {}))
        if "authorization" in headers:
            headers["authorization"] = "Basic ***masked***"
        safe_request["headers"] = headers
        record = {
            "step": step,
            "status": status,
            "elapsed_ms": elapsed_ms,
            "passed": passed,
            "request": safe_request,
            "response": body,
        }
        path = self.run_dir / f"{self.count:02d}_{step}.json"
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        self.steps.append({"#": self.count, "step": step, "status": status, "elapsed_ms": elapsed_ms, "passed": passed})

    def write_summary(self, outcome: dict) -> Path:
        path = self.run_dir / "summary.json"
        path.write_text(
            json.dumps({"outcome": outcome, **self.meta, "steps": self.steps}, indent=2), encoding="utf-8"
        )
        return path


def response_error(status: int, body: Any) -> str | None:
    """Return an error message if the response looks like a failure, else None."""
    if not 200 <= status < 300:
        return f"HTTP {status}"
    if not isinstance(body, dict):
        return None
    for key in ("success", "isSuccess"):
        if key in body and body[key] in (False, "false", 0):
            return f"{key}={body[key]!r}"
    status_field = body.get("status")
    if isinstance(status_field, bool) and not status_field:
        return "status=false"
    if isinstance(status_field, int) and not isinstance(status_field, bool) and status_field >= 400:
        return f"status={status_field}"
    if isinstance(status_field, str) and status_field.strip().lower() in {"error", "fail", "failed", "failure"}:
        return f"status={status_field!r}"
    for key in ("statusCode", "code"):
        value = body.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 400:
            return f"{key}={value}"
    if body.get("error") not in (None, "", False, {}, []):
        return f"error={body['error']!r}"
    return None


class AbfrlApiClient:
    def __init__(self, playwright: Playwright, settings: Settings, reporter: RunReporter):
        self.settings = settings
        self.reporter = reporter
        self._playwright = playwright
        self.request: APIRequestContext = playwright.request.new_context(
            extra_http_headers={
                "accept": "application/json",
                "accept-language": "en-US,en;q=0.9",
                "authorization": settings.basic_auth,
                "content-type": "application/json",
                "device": "desktop",
                "devicetype": "desktop",
                "deviceid": settings.device_id,
                "devicetoken": settings.device_token,
                "env": settings.env_name,
                "user-agent": settings.user_agent,
            },
            storage_state=self._seed_cookies(),
            timeout=settings.timeout_ms,
        )

    # ------------------------------------------------------------------ setup
    def _seed_cookies(self) -> dict | None:
        """Optional: reuse browser cookies (EXTRA_COOKIES='a=1; b=2') on both hosts."""
        raw = self.settings.extra_cookies
        if not raw:
            return None
        cookies = []
        for part in raw.split(";"):
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            cookies.append(
                {
                    "name": name.strip(),
                    "value": value.strip(),
                    "domain": ".abfrl.in",
                    "path": "/",
                    "expires": -1,
                    "httpOnly": False,
                    "secure": True,
                    "sameSite": "Lax",
                }
            )
        return {"cookies": cookies, "origins": []}

    def close(self) -> None:
        self.request.dispose()

    def cookies(self) -> dict[str, str]:
        return {c["name"]: c["value"] for c in self.request.storage_state()["cookies"]}

    # ---------------------------------------------------------------- payloads
    def common_fields(self, state: SessionState, brand: str, *, include_tail: bool = True) -> dict:
        s = self.settings
        fields = {
            "brand": brand,
            "customerId": state.customer_id,
            "cartId": state.cart_id,
            "fcmToken": s.fcm_token,
            "version": s.app_version,
            "validateHash": True,
            "geoLocation": {"latitude": 343, "longitude": 343},
            "latitude": state.latitude or 0,
            "longitude": state.longitude or 0,
            "deviceid": s.device_id,
            "devicetoken": s.device_token,
            "sessionId": s.session_id,
        }
        if include_tail:
            fields["utmSource"] = ""
        return fields

    def device_tail(self) -> dict:
        return {"deviceId": self.settings.device_id, "deviceToken": self.settings.device_token}

    # ---------------------------------------------------------- external GET
    def call_external(self, name: str, url: str, headers: dict, *, critical: bool = False) -> Any:
        """GET a non-ABFRL URL (e.g. the Paytm mock bank). Uses a clean context so
        the ABFRL Authorization/device headers are not sent to a third party."""
        ctx = self._playwright.request.new_context(timeout=self.settings.timeout_ms)
        log.info("→ %-24s external", name)
        started = time.perf_counter()
        try:
            response = ctx.get(url, headers=headers)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            try:
                body: Any = response.json()
            except Exception:  # noqa: BLE001
                body = response.text()
            status = response.status
        finally:
            ctx.dispose()
        passed = 200 <= status < 400
        self.reporter.save(name, {"url": url, "headers": headers, "body": None}, status, body, elapsed_ms, passed)
        if passed:
            log.info("✓ %-24s HTTP %s in %s ms", name, status, elapsed_ms)
        else:
            message = f"{name} failed (HTTP {status}) in {elapsed_ms} ms: {str(body)[:500]}"
            if critical:
                raise ApiStepError(message)
            log.warning("! %s (non-critical, continuing)", message)
        return body

    # ------------------------------------------------------------------- call
    def call(
        self,
        store_key: str,
        *,
        host: str,
        data: dict,
        query_params: dict | None = None,
        method: str = "POST",
        referer_path: str = "/",
        critical: bool = True,
    ) -> Any:
        """Send one storeKey request. Raises ApiStepError on failure when critical."""
        s = self.settings
        base = s.store_base_url if host == "store" else s.checkout_base_url
        headers = {
            "origin": base.rstrip("/"),
            "referer": base.rstrip("/") + referer_path,
            "shopid": s.store_shop_id if host == "store" else s.checkout_shop_id,
        }
        payload = {
            "storeKey": store_key,
            "method": method,
            "pathParams": {},
            "queryParams": query_params or {},
            "data": data,
        }

        log.info("→ %-24s %s", store_key, host)
        started = time.perf_counter()
        response = self.request.post(s.url(host), data=payload, headers=headers)
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        try:
            body: Any = response.json()
        except Exception:  # noqa: BLE001 - non-JSON body
            body = response.text()

        error = response_error(response.status, body)
        self.reporter.save(
            store_key,
            {"url": s.url(host), "headers": headers, "body": payload},
            response.status,
            body,
            elapsed_ms,
            passed=error is None,
        )

        if error:
            message = f"{store_key} failed ({error}) in {elapsed_ms} ms: {str(body)[:500]}"
            if critical:
                log.error("✗ %s", message)
                raise ApiStepError(message)
            log.warning("! %s (non-critical, continuing)", message)
        else:
            log.info("✓ %-24s HTTP %s in %s ms", store_key, response.status, elapsed_ms)
        return body
