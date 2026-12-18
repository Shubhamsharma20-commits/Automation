# Allen Solly order placing: API automation (Python + Playwright)

This project places an order on Allen Solly SIT through the ABFRL API. It uses Playwright's `APIRequestContext`, and no browser opens.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

You don't need `playwright install`, because API calls don't use a browser.

The `.env` file already holds the values from your sheet. Check `MOBILE` and `ADDRESS_ID` before you run. Products, EANs and quantities are in `scenarios.json`; run with `python place_order.py -s <SLSQ|SLMQ|MLSQ|MLMQ|all>`.

## Run

```bash
python place_order.py      # plain script
pytest -s                  # pytest; -s lets you type the OTP
```

If `OTP` is empty, the script asks for it after it sends the OTP. If SIT uses a fixed OTP, put it in `.env` and the run needs no input.

## Flow

| # | storeKey | Host | What it checks / extracts |
|---|----------|------|---------------------------|
| 1 | GET_OTP_MOBILE | store | OTP sent |
| 2 | POST_VERIFY_OTP | store | customerId, cartId, capillaryUserId |
| 3-4 | GET_CART â†’ REMOVE_FROM_CART | checkout | empties the cart, then confirms it's empty |
| 5 | GET_PDP_SIZES | store | productAttributeId (when it isn't set in .env) |
| 6 | UPDATE_PRODUCT_VIEW | store | page call |
| 7 | ADD_TO_CART | store | product added |
| 8 | GET_CART | checkout | product is in the cart; gives id_cart_product |
| 9-11 | GET_PROMO_COUPON, CART_LOYALTY, GET_CART, PAYMENT_METHODS, loyalty/credit points | checkout | page calls; payment method is listed |
| 12 | SELECT_ADDRESS_CHECKOUT | checkout | shipping + billing address |
| 13 | CREATE_ORDER | checkout | **orderId** |
| 14 | INITIATE_TRANSACTION | checkout | payment started (NB_HDFC by default) |
| 15 | ORDER_CONFIRM | checkout | order confirmed |

The run stops at the first failing critical step. A step counts as failed on a non-2xx status, on `success:false`, or on a `status` field of 400 or more. Page calls (promo, loyalty, credit points, product view) only log a warning. Set `RUN_PAGE_CALLS=false` to skip them.

## Reports

Each run writes `reports/run_<timestamp>/`. It holds one JSON file per call (request, response, status, time) and a `summary.json`. The Basic-auth header is never written to these files. When a step fails, open the last file in that folder.

## Project layout

```
config/settings.py     reads .env
core/api_client.py     Playwright request context, payload envelope, checks, reporting
core/order_flow.py     the steps above
core/utils.py          finds ids in responses (cartId, orderId, cart lines, sizes)
place_order.py         CLI runner
tests/                 pytest version
```

## Things to know

- **Response key names are best guesses.** The sheet had no sample responses, so the code searches each response for common names such as `customerId`/`id_customer`, `orderId`/`id_order` and `id_cart_product`. If a step can't find an id, it says which one. Send that report file and the code can be pinned to the exact path.
- **The device token can expire.** If every call starts failing, copy a fresh `deviceid` and `devicetoken` from the browser's network tab into `.env`.
- **Payment:** with NB_HDFC, the real site redirects to the bank page before the order is confirmed. Through the API, the order may be confirmed or may stay "payment pending", depending on how SIT handles the gateway. If SIT has COD, capture its INITIATE_TRANSACTION curl and change `PG_ID`, `PAYMENT_METHOD_TYPE` and `PAYMENT_METHOD`.
- **Session cookies:** if calls after login fail as "not logged in", paste the `-b '...'` cookie string from a logged-in curl into `EXTRA_COOKIES`.
- `.env` holds the SIT Basic-auth credentials, and `.gitignore` keeps it out of Git. Share `.env.example` instead.

## Order scenarios

Defined in `scenarios.json` (items, sizes, quantities). Run:

    python place_order.py --list      # show scenarios
    python place_order.py -s SLSQ     # Single Line Single Quantity
    python place_order.py -s SLMQ     # Single Line Multi Quantity
    python place_order.py -s MLSQ     # Multi Line Single Quantity
    python place_order.py -s MLMQ     # Multi Line Multi Quantity
    python place_order.py -s all      # all four, one order each (waits 2 min between orders)
    python place_order.py 9876543210 123456 2555166356 -s all   # other account

Each order gets its own report folder `reports/run_<time>_scenario_<n>`. If a run fails with
NOT_ENOUGH_STOCK, change that line's `ean` in `scenarios.json` to a size that has stock.




## Order what you choose (no scenarios.json needed)

    python place_order.py        # asks: product id, EAN (or size), quantity; "add another item?"; then confirms
    python place_order.py --item 560664:8905053539168:2 --item 560664:8905053539175:1 -y
                                 # no questions: productId:EAN-or-size:qty, one --item per cart line (for a UI to call)

One item = single line, several items = multi line, quantity above 1 = multi quantity.
