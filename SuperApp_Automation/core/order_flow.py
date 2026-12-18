"""End-to-end order placement on Allen Solly SIT, in the same order as the web app.

 1. GET_OTP_MOBILE            login: send OTP
 2. POST_VERIFY_OTP           login: verify OTP  -> customerId, cartId
 3. GET_CART                  read current cart
 4. REMOVE_FROM_CART (xN)     empty the cart so every run starts clean
 5. GET_PDP_SIZES             resolve size -> productAttributeId
 6. UPDATE_PRODUCT_VIEW       PDP view (page call)
 7. ADD_TO_CART               add the product
 8. GET_CART  (cartSummary)   verify product is in cart -> id_cart_product
 9. GET_PROMO_COUPON / CART_LOYALTY                (page calls)
10. GET_CART  (checkoutPaymentRevamp)
11. PAYMENT_METHODS / GET_USER_LOYALTY_POINT / GET_USER_CREDIT_POINT (page calls)
12. SELECT_ADDRESS_CHECKOUT   set shipping + billing address
13. GET_CART / GET_PROMO_COUPON                    (refresh, as the app does)
14. CREATE_ORDER              -> orderId
15. INITIATE_TRANSACTION      start payment for orderId
16. ORDER_CONFIRM             confirm the order
"""
from __future__ import annotations

import html
import json
import logging
import re
import sys
import time

from config.settings import Settings
from core.api_client import AbfrlApiClient, ApiStepError, SessionState
from core.mockbank import click_success, parse_status_url
from core.scenarios import Line, Scenario
from core.utils import (
    as_int,
    decode_hex_cookie,
    decode_hex_json_cookie,
    find_cart_items,
    find_first,
    find_size_attribute,
    walk,
)

log = logging.getLogger("abfrl")

CUSTOMER_KEYS = ("customerId", "id_customer", "customer_id")
CART_KEYS = ("cartId", "id_cart", "cart_id")
CAPILLARY_KEYS = ("capillaryUserId", "capillary_user_id", "capillaryId")
ADDRESS_KEYS = ("addressId", "id_address", "id_address_delivery", "shippingAddressId")
ORDER_KEYS = ("orderId", "id_order", "order_id", "orderNumber")
DAYS_KEYS = ("days", "deliveryDays", "delivery_days", "edd_days")

# Order number such as SA787693971, and the Paytm mock-bank success call.
ORDER_REF_RE = re.compile(r"\bSA\d{6,}\b")
MOCKBANK_PREFIX = "abfrltest"
MOCKBANK_URL = "https://securestage.paytmpayments.com/mockbank/ICICINBUsrBtnStatus.asp"
MOCKBANK_REFERER = "https://securestage.paytmpayments.com/mockbank/bankFormatter/iciciFormatter/request1.jsp"
MOCKBANK_URL_RE = re.compile(r"https://securestage\.paytmpayments\.com/mockbank/ICICINBUsrBtnStatus\.asp\?[^\"'\s<>\\]+")
MOCKBANK_ID_RE = re.compile(rf"{MOCKBANK_PREFIX}-SA\d+-\d+")
BID_RE = re.compile(r"\bbid\W{0,6}(\d{6,})", re.IGNORECASE)


class OrderPlacementFlow:
    def __init__(self, client: AbfrlApiClient, settings: Settings):
        self.api = client
        self.s = settings
        self.state = SessionState(
            customer_id=settings.customer_id or 0,
            cart_id=settings.cart_id or 0,
            capillary_user_id=settings.capillary_user_id,
            address_id=settings.address_id,
        )

    # ============================================================ helpers
    def _store(self, brand: str | None = None, **extra) -> dict:
        data = self.api.common_fields(self.state, brand or self.s.store_brand)
        data.update(extra)
        data.update(self.api.device_tail())
        return data

    def _checkout(self, **extra) -> dict:
        data = self.api.common_fields(self.state, self.s.checkout_brand)
        data.update(extra)
        data.update(self.api.device_tail())
        return data

    def _checkout_query(self) -> dict:
        return self.api.common_fields(self.state, self.s.checkout_brand, include_tail=False)

    def _cookie(self, name: str) -> str | None:
        value = self.api.cookies().get(name)
        return decode_hex_cookie(value) if value else None

    def _refresh_ids_from(self, body) -> None:
        """Pick up customer/cart/capillary ids from a response or SIT cookies."""
        customer = as_int(find_first(body, CUSTOMER_KEYS)) or as_int(self._cookie("SITCUSTOMER_ID"))
        cart = as_int(find_first(body, CART_KEYS))
        capillary = as_int(find_first(body, CAPILLARY_KEYS)) or as_int(self._cookie("SITCAPILLARY_USER_ID"))
        if customer:
            self.state.customer_id = customer
        if cart:
            self.state.cart_id = cart
        if capillary and not self.s.capillary_user_id:
            self.state.capillary_user_id = capillary

    # ============================================================ steps
    def login(self) -> None:
        if self.s.skip_login:
            log.info("SKIP_LOGIN=true -> using CUSTOMER_ID=%s CART_ID=%s", self.state.customer_id, self.state.cart_id)
            if not self.state.customer_id:
                raise ApiStepError("SKIP_LOGIN needs CUSTOMER_ID (and EXTRA_COOKIES if the API needs a session)")
            self._use_location()
            return
        if not self.s.mobile:
            raise ApiStepError("MOBILE is empty in .env")

        # Needed even though it is red in API.xlsx: without it no OTP is issued for this
        # session and POST_VERIFY_OTP answers INCORRECT_OTP.
        self.api.call(
            "GET_OTP_MOBILE",
            host="store",
            data=self._store(
                mobile=self.s.mobile,
                supportonlynewerversion=1,
                shopId=int(self.s.store_shop_id),
                brandShopIds=self.s.store_shop_id,
                mode="loginWithOTP",
                currentDomain="allensolly",
                smsType="sms",
            ),
        )

        otp = self.s.otp
        if not otp:
            if not sys.stdin.isatty():
                raise ApiStepError("OTP is empty in .env and there is no terminal to type it (pytest: run with -s)")
            try:
                otp = input(f"Enter the OTP sent to {self.s.mobile}: ").strip()
            except EOFError as exc:
                raise ApiStepError(
                    "OTP is empty in .env and could not be read from the terminal. "
                    "Set OTP in .env or run from an interactive terminal."
                ) from exc

        body = self.api.call(
            "POST_VERIFY_OTP",
            host="store",
            data=self._store(
                mobile=self.s.mobile,
                otp=otp,
                email="",
                type="loginWithOTP",
                shopId=int(self.s.store_shop_id),
                brandShopIds=self.s.store_shop_id,
                encodedData="Revamp",
            ),
        )
        self._refresh_ids_from(body)
        if not self.state.customer_id:
            raise ApiStepError(
                "Logged in but could not find customerId in the POST_VERIFY_OTP response or cookies. "
                "Set CUSTOMER_ID in .env and send me reports/.../02_POST_VERIFY_OTP.json."
            )
        log.info("Logged in: customerId=%s cartId=%s", self.state.customer_id, self.state.cart_id)
        self._use_location()

    def _use_location(self) -> None:
        self.state.latitude = self.s.latitude
        self.state.longitude = self.s.longitude
        if not self.state.address_id:
            location = decode_hex_json_cookie(self.api.cookies().get("SITEXPRESS_LOCATION_DATA", ""))
            self.state.address_id = as_int(location.get("addressId"))

    def get_cart(self, page: str = "cartSummary", referer: str = "/checkout?step=1", **extra) -> dict:
        body = self.api.call(
            "GET_CART",
            host="checkout",
            referer_path=referer,
            data=self._checkout(page=page, **extra, postcode=int(self.s.postcode)),
        )
        cart_id = as_int(find_first(body, CART_KEYS))
        if cart_id:
            self.state.cart_id = cart_id
        if not self.state.address_id:
            self.state.address_id = as_int(find_first(body, ADDRESS_KEYS))
        return body

    def clear_cart(self) -> None:
        try:
            items = find_cart_items(self.get_cart())
        except ApiStepError as exc:
            # The previous cart became an order, so the server no longer knows it as a session.
            if "INVALID_CART_SESSION" not in str(exc):
                raise
            log.info("Previous cart is no longer valid (already an order) -> starting a new cart")
            items = []
        if not items:
            # Nothing in the cart: add directly, no removal. The cartId from login may belong to a cart
            # that already became an order, and adding to it silently does nothing. cartId 0 makes the
            # server open a new cart (the app does the same after an order).
            log.info("Cart is empty -> adding without removing (cartId 0 = new cart)")
            self.state.cart_id = 0
            return
        log.info("Removing %d item(s) from cart", len(items))
        for item in items:
            self.api.call(
                "REMOVE_FROM_CART",
                host="checkout",
                referer_path="/checkout?step=1",
                data=self._checkout(
                    productId=item["productId"],
                    productAttributeId=item["productAttributeId"],
                    postcode=int(self.s.postcode),
                ),
            )
        leftover = find_cart_items(self.get_cart())
        if leftover:
            raise ApiStepError(f"Cart still has items after REMOVE_FROM_CART: {leftover}")
        # The old cart may already be attached to an earlier order (e.g. payment never started);
        # adding to it makes CREATE_ORDER answer "cart is already taken". Open a new cart instead.
        self.state.cart_id = 0

    def resolve_size(self, line: Line) -> None:
        # GET_PDP_SIZES and UPDATE_PRODUCT_VIEW are skipped (red in API.xlsx) when the
        # size id is already known. Without an attribute id we still need GET_PDP_SIZES.
        if line.attribute_id is not None:
            log.info("Using productId=%s productAttributeId=%s", line.product_id, line.attribute_id)
            return
        pdp_referer = f"/p/product-{line.product_id}.html"
        body = self.api.call(
            "GET_PDP_SIZES",
            host="store",
            referer_path=pdp_referer,
            data=self._store(productId=line.product_id, selectedEAN=line.ean, postcode=self.s.postcode),
        )
        line.attribute_id = find_size_attribute(body, line.ean, line.size)
        if not line.attribute_id:
            raise ApiStepError(
                "Could not find productAttributeId in GET_PDP_SIZES for "
                f"EAN={line.ean!r} SIZE={line.size!r}. Set the attribute id in .env / scenarios.json."
            )
        log.info("Using productId=%s productAttributeId=%s", line.product_id, line.attribute_id)

    def add_to_cart(self, line: Line) -> None:
        if not self.state.address_id:
            raise ApiStepError("No addressId found. Set ADDRESS_ID in .env (a saved address of the test account).")
        extra = {
            "quantity": line.qty,
            "rcs": "",
            "cartOperation": "add",
            "rid": self.s.rid,
            "productId": line.product_id,
            "productAttributeId": line.attribute_id,
            "oldAttributeId": line.product_id,
            "wishlistDeleteFlag": 0,
            "page": "cartSummary",
            "sliderSource": "",
            "addressId": self.state.address_id,
        }
        if self.s.chi is not None:
            extra["chi"] = self.s.chi
        if self.state.capillary_user_id:
            extra["capillaryUserId"] = self.state.capillary_user_id

        try:
            body = self.api.call(
                "ADD_TO_CART",
                host="store",
                referer_path=f"/p/product-{line.product_id}.html",
                # The web app sends the checkout brand ("trendin") for ADD_TO_CART.
                data=self._store(brand=self.s.checkout_brand, **extra),
            )
        except ApiStepError as exc:
            if "NOT_ENOUGH_STOCK" in str(exc):
                raise ApiStepError(
                    f"NOT_ENOUGH_STOCK for {line.label}: that size has less than {line.qty} in stock on SIT. "
                    "Add stock, or change that line's ean in scenarios.json to a size that has stock."
                ) from exc
            raise
        cart_id = as_int(find_first(body, CART_KEYS))
        if cart_id:
            self.state.cart_id = cart_id

    def verify_cart(self, lines: list[Line]) -> None:
        """Every line must be in the cart with the right quantity; learn each id_cart_product."""
        cart = self.get_cart()
        items = find_cart_items(cart)
        for line in lines:
            match = next(
                (i for i in items if i["productId"] == line.product_id and i["productAttributeId"] == line.attribute_id),
                None,
            )
            if not match:
                raise ApiStepError(f"{line.label} is not in the cart after ADD_TO_CART. Cart lines: {items}")
            line.id_cart_product = match["id_cart_product"]
            if match["quantity"] is not None and match["quantity"] != line.qty:
                raise ApiStepError(f"{line.label}: cart has quantity {match['quantity']}, expected {line.qty}")
            # 0 = same-day ("in 4 hrs"), 1 = next-day ("Tomorrow"): decides the globalExpress group.
            line.delivery_flag = None
            for node in walk(cart):
                if as_int(node.get("id_cart_product")) == line.id_cart_product:
                    for sub in walk(node):
                        flag = sub.get("estimated_delivery")
                        if flag in (0, 1, "0", "1"):
                            line.delivery_flag = int(flag)
                            break
                    break
            log.info("Cart verified: %s id_cart_product=%s delivery flag=%s", line.label, line.id_cart_product, line.delivery_flag)
        if len(items) != len(lines):
            raise ApiStepError(f"Cart has {len(items)} line(s), expected {len(lines)}: {items}")
    def payment_page(self) -> None:
        # Skipped (red in API.xlsx): promo coupon, cart loyalty, the extra GET_CART,
        # user loyalty points, user credit points. Only PAYMENT_METHODS is kept.
        methods = self.api.call(
            "PAYMENT_METHODS",
            host="checkout",
            method="GET",
            referer_path="/checkout?step=2",
            critical=False,
            query_params=self._checkout_query(),
            data={"page": "checkoutPayment"},
        )
        if self.s.payment_method not in str(methods):
            log.warning("Payment method %s was not seen in PAYMENT_METHODS response", self.s.payment_method)

    def select_address(self, lines: list[Line]) -> None:
        if not all(line.id_cart_product for line in lines):
            raise ApiStepError("Could not find id_cart_product in GET_CART; needed for SELECT_ADDRESS_CHECKOUT.")
        flag_group = {0: "sameday", 1: "nextday", 2: "twoday"}

        def express(assign: dict[int, str]) -> dict:
            """globalExpress with each cart line in a delivery group, as the web app sends it.
            Several lines in one group are comma separated."""
            data = {"nextdayCartproductIds": "", "samedayCartproductIds": "", "twodayCartproductIds": "", "standardCartproductIds": []}
            for group in ("sameday", "nextday", "twoday"):
                ids = [str(cid) for cid, g in assign.items() if g == group]
                data[f"{group}CartproductIds"] = ",".join(ids)
            data["standardCartproductIds"] = [
                {"id_cart_product": cid, "days": self.s.delivery_days} for cid, g in assign.items() if g == "standard"
            ]
            return data

        ids = [line.id_cart_product for line in lines]
        # 1) each line in the group its own delivery flag suggests, 2) all lines in one group.
        attempts: list[tuple[str, dict[int, str]]] = []
        own = {line.id_cart_product: flag_group.get(line.delivery_flag, "sameday") for line in lines}
        attempts.append(("per-line delivery group", own))
        preferred = own[ids[0]]
        for group in [preferred] + [g for g in ("sameday", "nextday", "twoday", "standard") if g != preferred]:
            attempts.append((f"all in {group}", {cid: group for cid in ids}))
        seen: list[dict] = []
        attempts = [a for a in attempts if not (a[1] in seen or seen.append(a[1]))]

        for label, assign in attempts:
            log.info("SELECT_ADDRESS_CHECKOUT: %s", label)
            body = self.api.call(
                "SELECT_ADDRESS_CHECKOUT",
                host="checkout",
                referer_path="/checkout?step=2",
                data=self._checkout(
                    shippingAddressId=self.state.address_id,
                    invoiceAddressId=self.state.address_id,
                    mode="",
                    showExpress=1,
                    globalExpress=express(assign),
                ),
            )
            # success=true can still carry an error code; the address is then NOT applied to the cart.
            if "PINCODE_NOT_SERVICEABLE" not in str(body):
                log.info("Address applied (%s)", label)
                return
        raise ApiStepError(
            f"SELECT_ADDRESS_CHECKOUT: PINCODE_NOT_SERVICEABLE for addressId={self.state.address_id} "
            f"in every delivery group ({len(attempts)} combinations tried). Set ADDRESS_ID in .env to a serviceable saved address."
        )
    ORDER_GAP_SECONDS = 125  # SIT: "Kindly wait for 2 minute to place next order!"

    def _wait_for_order_gap(self) -> None:
        last = getattr(self, "_last_order_at", None)
        if last is None:
            return
        remaining = self.ORDER_GAP_SECONDS - (time.monotonic() - last)
        if remaining > 0:
            print(f">>> Waiting {int(remaining)}s: the site allows one order per customer every 2 minutes ...", flush=True)
            time.sleep(remaining)

    def create_order(self) -> str:
        data = self._checkout(deviceType="desktop", userAgent=self.s.user_agent, os="windows", buyNow=0)
        self._wait_for_order_gap()
        for attempt in (1, 2):
            try:
                body = self.api.call("CREATE_ORDER", host="checkout", referer_path="/checkout?step=2", data=data)
                break
            except ApiStepError as exc:
                # HTTP 400 "wait for 2 minute": no order was created, so waiting and retrying is safe.
                if attempt == 1 and "wait for 2 minute" in str(exc):
                    self._last_order_at = time.monotonic()
                    self._wait_for_order_gap()
                    continue
                raise
        self._last_order_at = time.monotonic()
        # Response: results.orderId = "787693972", results.orderNumber = "SA787693972"
        order_id = find_first(body, ("orderId", "id_order", "order_id"))
        if not order_id:
            raise ApiStepError(f"CREATE_ORDER passed but no orderId in response: {str(body)[:500]}")
        self.state.order_id = str(order_id)
        order_number = find_first(body, ("orderNumber",))
        if order_number:
            self._set_order_ref(str(order_number))
        else:
            self._remember_order_ref(body)
        log.info("Order created: orderId=%s orderNumber=%s", self.state.order_id, self.state.order_ref)
        return self.state.order_id

    def _set_order_ref(self, ref: str) -> None:
        self.state.order_ref = ref
        self.api.reporter.meta["order_id"] = self.state.order_id
        self.api.reporter.meta["order_ref"] = ref
        print(f"\n>>> ORDER NUMBER: {ref}  (orderId {self.state.order_id})\n", flush=True)

    def _remember_order_ref(self, body: object) -> None:
        """Pick the human order number (SA787693971) out of a response, store it, print it."""
        match = ORDER_REF_RE.search(json.dumps(body, default=str))
        if match and match.group(0) != self.state.order_ref:
            self._set_order_ref(match.group(0))

    def mock_bank_success(self, txn: dict) -> dict:
        """After INITIATE_TRANSACTION: open the payment link, click Success on the bank page.

        The bank page then calls ICICINBUsrBtnStatus?id=abfrltest-<ORDER NUMBER>-1&status=success&bid=...
        If the browser step cannot produce that call, it is sent directly with our order number.
        """
        order_ref = self.state.order_ref
        auth_url = find_first(txn, ("url",))
        info: dict = {"order_ref": order_ref, "payment_link": auth_url, "clicked": False, "success_call": "", "bid": ""}
        started = time.perf_counter()

        if not auth_url:
            log.warning("No payment link in INITIATE_TRANSACTION response; cannot click Success.")
        else:
            log.info("Opening payment link and clicking Success ...")
            try:
                result = click_success(self.api._playwright, auth_url, self.api.reporter.run_dir, self.s.user_agent)
            except Exception as exc:  # noqa: BLE001 - e.g. browser not installed; report instead of crashing
                log.error("Browser step failed: %s", str(exc).splitlines()[0] if str(exc) else exc)
                info["error"] = str(exc)[:300]
                result = {"clicked": False, "status_requests": [], "final_url": ""}
            info["clicked"] = result["clicked"]
            info["completed"] = result.get("completed", False)
            info["final_url"] = result["final_url"]
            if result["clicked"] and not info["completed"]:
                log.warning("Clicked Success but the bank never redirected back to the merchant; order may stay PENDING.")
            if result["status_requests"]:
                call_url = result["status_requests"][-1]
                txn_id, status, bid = parse_status_url(call_url)
                info.update(success_call=call_url, bid=bid, bank_status=status, bank_txn_id=txn_id)
                if order_ref and order_ref not in txn_id:
                    log.warning("Bank call id %r does not contain order number %s", txn_id, order_ref)
            elif not result["clicked"]:
                log.warning("Success button not found on the bank page. See mockbank_page.html/.png in the report folder.")

        # Fallback: build the curl ourselves with the order number.
        if not info["success_call"]:
            html_text = ""
            page_file = self.api.reporter.run_dir / "mockbank_page.html"
            if page_file.exists():
                html_text = page_file.read_text(encoding="utf-8", errors="ignore")
            bid_match = BID_RE.search(html.unescape(html_text) + json.dumps(txn, default=str))
            if order_ref and bid_match:
                url = f"{MOCKBANK_URL}?id={MOCKBANK_PREFIX}-{order_ref}-1&status=success&bid={bid_match.group(1)}"
                self.api.call_external(
                    "MOCKBANK_PAYMENT_SUCCESS",
                    url,
                    {
                        "accept": "*/*",
                        "accept-language": "en-US,en;q=0.9",
                        "referer": MOCKBANK_REFERER,
                        "user-agent": self.s.user_agent,
                    },
                )
                info.update(success_call=url, bid=bid_match.group(1))
            else:
                log.warning("Payment success could not be completed (no Success click, no bid found).")

        passed = bool(info["success_call"]) and info.get("completed", True)
        self.api.reporter.save(
            "MOCKBANK_BROWSER_SUCCESS",
            {"url": auth_url or "", "headers": {}, "body": None},
            200 if passed else 0,
            info,
            int((time.perf_counter() - started) * 1000),
            passed,
        )
        self.api.reporter.meta["payment"] = info
        if passed:
            print(f">>> PAYMENT SUCCESS CALL for {order_ref}: {info['success_call']}", flush=True)
        else:
            print(f">>> PAYMENT NOT COMPLETED for {order_ref} (see report folder)", flush=True)
        return info

    def initiate_transaction(self) -> dict:
        txn = self._initiate_transaction()
        self._remember_order_ref(txn)
        self.mock_bank_success(txn)
        return txn

    def _initiate_transaction(self) -> dict:
        return self.api.call(
            "INITIATE_TRANSACTION",
            host="checkout",
            referer_path="/checkout?step=2",
            data=self._checkout(
                deviceType="desktop",
                orderId=str(self.state.order_id),
                userAgent=self.s.user_agent,
                os="windows",
                buyNow=0,
                postcode=self.s.postcode,
                rid=self.s.rid,
                pgId=self.s.pg_id,
                paymentMethodType=self.s.payment_method_type,
                paymentMethod=self.s.payment_method,
            ),
        )

    def confirm_order(self) -> dict:
        self.state.cart_id = 0  # the app sends cartId 0 once the order exists
        extra = {"orderId": self.state.order_id, "rcs": "", "rid": self.s.rid, "postcode": self.s.postcode}
        if self.state.capillary_user_id:
            extra["capillaryUserId"] = self.state.capillary_user_id
        return self.api.call(
            "ORDER_CONFIRM",
            host="checkout",
            referer_path=f"/orderconfirmation?orderId={self.state.order_id}",
            data=self._checkout(**extra),
        )

    # ============================================================ run
    def place_order(self, scenario: Scenario) -> dict:
        """Place one order for the scenario's lines. Login must already be done."""
        lines = scenario.lines
        # fresh order: forget the previous one
        self.state.order_id = None
        self.state.order_ref = ""
        self.state.id_cart_product = None
        self.api.reporter.meta["scenario"] = scenario.title
        self.api.reporter.meta["lines"] = [line.label for line in lines]
        print(f"\n=== {scenario.title}: " + " + ".join(line.label for line in lines), flush=True)

        if self.s.clear_cart:
            self.clear_cart()
        for line in lines:
            self.resolve_size(line)
        for line in lines:
            self.add_to_cart(line)
        self.verify_cart(lines)
        self.payment_page()
        self.select_address(lines)
        self.create_order()
        txn = self.initiate_transaction()
        # ORDER_CONFIRM is skipped (red in API.xlsx).
        return {
            "scenario": scenario.title,
            "order_id": self.state.order_id,
            "order_ref": self.state.order_ref,
            "customer_id": self.state.customer_id,
            "lines": [line.label for line in lines],
            "payment_method": self.s.payment_method,
            "payment_redirect": find_first(txn, ("redirectUrl", "redirect_url", "paymentUrl", "url")),
            "payment_success_call": self.api.reporter.meta.get("payment", {}).get("success_call", ""),
            "payment_completed": bool(self.api.reporter.meta.get("payment", {}).get("completed")),
        }
