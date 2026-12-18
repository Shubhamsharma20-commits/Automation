"""All configuration comes from the .env file (or real environment variables).

Nothing secret is hard-coded in the source: the Basic-auth header, device
token, mobile number and test data all live in .env.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _int(name: str, default: int | None = None) -> int | None:
    raw = _str(name)
    return int(raw) if raw else default


def _bool(name: str, default: bool = False) -> bool:
    raw = _str(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class Settings:
    # --- hosts -----------------------------------------------------------
    store_base_url: str
    checkout_base_url: str
    api_path: str

    # --- headers / device -------------------------------------------------
    basic_auth: str
    env_name: str
    device_id: str
    device_token: str
    user_agent: str
    store_shop_id: str
    checkout_shop_id: str
    store_brand: str
    checkout_brand: str
    fcm_token: str
    app_version: str

    # --- login ------------------------------------------------------------
    mobile: str
    otp: str
    skip_login: bool

    # --- optional overrides (auto-discovered when blank) ------------------
    customer_id: int | None
    cart_id: int | None
    capillary_user_id: int | None
    address_id: int | None

    # --- product / location ----------------------------------------------
    chi: int | None
    rid: str
    postcode: str
    latitude: str
    longitude: str
    delivery_days: int

    # --- behaviour --------------------------------------------------------
    clear_cart: bool
    run_page_calls: bool

    # --- payment ----------------------------------------------------------
    pg_id: int
    payment_method_type: str
    payment_method: str
    payment_retries: int

    # --- misc -------------------------------------------------------------
    extra_cookies: str
    timeout_ms: int
    reports_dir: Path

    @property
    def session_id(self) -> str:
        # The web app sends the device token without its ".timestamp" suffix.
        return self.device_token.split(".")[0]

    def url(self, host: str) -> str:
        base = self.store_base_url if host == "store" else self.checkout_base_url
        return base.rstrip("/") + self.api_path


def load_settings() -> Settings:
    missing = [k for k in ("BASIC_AUTH", "DEVICE_ID", "DEVICE_TOKEN") if not _str(k)]
    if missing:
        raise RuntimeError(f"Missing required values in .env: {', '.join(missing)}")

    return Settings(
        store_base_url=_str("STORE_BASE_URL", "https://test.allensolly.abfrl.in"),
        checkout_base_url=_str("CHECKOUT_BASE_URL", "https://test.checkout.abfrl.in"),
        api_path=_str("API_PATH", "/api/abfrl"),
        basic_auth=_str("BASIC_AUTH"),
        env_name=_str("ENV_NAME", "SIT"),
        device_id=_str("DEVICE_ID"),
        device_token=_str("DEVICE_TOKEN"),
        user_agent=_str(
            "USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36 Edg/158.0.0.0",
        ),
        store_shop_id=_str("STORE_SHOP_ID", "2"),
        checkout_shop_id=_str("CHECKOUT_SHOP_ID", "1"),
        store_brand=_str("STORE_BRAND", "as"),
        checkout_brand=_str("CHECKOUT_BRAND", "trendin"),
        fcm_token=_str("FCM_TOKEN", "111"),
        app_version=_str("APP_VERSION", "1.2"),
        mobile=_str("MOBILE"),
        otp=_str("OTP"),
        skip_login=_bool("SKIP_LOGIN"),
        customer_id=_int("CUSTOMER_ID"),
        cart_id=_int("CART_ID"),
        capillary_user_id=_int("CAPILLARY_USER_ID"),
        address_id=_int("ADDRESS_ID"),
        chi=_int("CHI"),
        rid=_str("RID", "KA"),
        postcode=_str("POSTCODE", "560037"),
        latitude=_str("LATITUDE", "12.95662940"),
        longitude=_str("LONGITUDE", "77.70468230"),
        delivery_days=_int("DELIVERY_DAYS", 4),
        clear_cart=_bool("CLEAR_CART", True),
        run_page_calls=_bool("RUN_PAGE_CALLS", True),
        pg_id=_int("PG_ID", 11),
        payment_method_type=_str("PAYMENT_METHOD_TYPE", "NB"),
        payment_method=_str("PAYMENT_METHOD", "NB_HDFC"),
        payment_retries=_int("PAYMENT_RETRIES", 1),
        extra_cookies=_str("EXTRA_COOKIES"),
        timeout_ms=_int("TIMEOUT_MS", 30000),
        reports_dir=PROJECT_ROOT / _str("REPORTS_DIR", "reports"),
    )
