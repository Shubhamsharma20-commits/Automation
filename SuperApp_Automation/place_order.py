"""Run the Allen Solly order flow from the command line.

    python place_order.py                      # asks you in the console: product id, EAN (or size), quantity
    python place_order.py --item 560664:8905053539168:2 --item 560664:8905053539175:1 -y
                                               # same, without questions (productId:EAN:qty, repeat --item per line)

    python place_order.py -s SLSQ              # Single Line Single Quantity
    python place_order.py -s SLMQ              # Single Line Multi Quantity
    python place_order.py -s MLSQ              # Multi Line Single Quantity
    python place_order.py -s MLMQ              # Multi Line Multi Quantity
    python place_order.py -s SLSQ,MLMQ         # several, one after another (1-4 also work)
    python place_order.py -s all               # all four scenarios, one order each
    python place_order.py --list               # show the scenarios

Other mobile / OTP / address (use "-" to keep the .env value):
    python place_order.py 9876543210 123456 2555166356 -s all

Scenarios, items and quantities are defined in scenarios.json.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from playwright.sync_api import sync_playwright

from config.settings import load_settings
from core.api_client import AbfrlApiClient, ApiStepError, RunReporter
from core.order_flow import OrderPlacementFlow
from core.custom_order import ask_lines, confirm, custom_scenario, parse_item
from core.scenarios import load_scenarios, pick_scenarios


def apply_cli_overrides(args: list[str]) -> None:
    """Optional: <mobile> [otp] [address_id] override MOBILE / OTP / ADDRESS_ID from .env."""
    for name, value in zip(("MOBILE", "OTP", "ADDRESS_ID"), args):
        if value and value != "-":
            os.environ[name] = value
    if args and args[0] not in ("", "-"):
        # A different number is a different account: don't reuse the previous account's ids.
        for stale in ("CUSTOMER_ID", "CART_ID", "CAPILLARY_USER_ID"):
            os.environ[stale] = ""
        if len(args) < 3:
            os.environ["ADDRESS_ID"] = ""  # re-detected from the account (or set via 3rd argument)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Place Allen Solly SIT orders.", add_help=True)
    parser.add_argument("account", nargs="*", help="[mobile] [otp] [address_id]; '-' keeps the .env value")
    parser.add_argument("-s", "--scenario", default="", help="SLSQ, SLMQ, MLSQ, MLMQ, several separated by commas, or all")
    parser.add_argument("--item", action="append", default=[], metavar="PID:EAN:QTY",
                        help="an item to order, e.g. 560664:8905053539168:2 (repeat for more lines)")
    parser.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--list", action="store_true", help="list the scenarios and exit")
    args = parser.parse_args()
    if len(args.account) > 3:
        parser.error("at most 3 positional values: mobile otp address_id")
    return args


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    args = parse_args()
    available = load_scenarios()
    if args.list:
        for key, sc in available.items():
            print(f"  {key:<5} {sc.name}: " + " + ".join(line.label for line in sc.lines))
        return 0

    apply_cli_overrides(args.account)
    settings = load_settings()
    try:
        if args.scenario:
            scenarios = pick_scenarios(args.scenario, available)
        elif args.item:
            scenarios = [custom_scenario([parse_item(text) for text in args.item])]
        else:
            # No scenario and no --item: ask the user in the console.
            lines = ask_lines()
            if not confirm(lines):
                print("Cancelled. Nothing was ordered.")
                return 0
            scenarios = [custom_scenario(lines)]
        if args.item and not args.scenario and not args.yes and sys.stdin.isatty():
            if not confirm(scenarios[0].lines):
                print("Cancelled. Nothing was ordered.")
                return 0
    except ValueError as exc:
        print(exc)
        return 2
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled. Nothing was ordered.")
        return 0
    results: list[tuple[str, bool, str, str]] = []  # (title, passed, order number, note)
    with sync_playwright() as p:
        reporter = RunReporter(settings.reports_dir, "login")
        client = AbfrlApiClient(p, settings, reporter)
        flow = OrderPlacementFlow(client, settings)
        try:
            try:
                flow.login()
            except Exception as exc:  # noqa: BLE001
                reporter.write_summary({"passed": False, "error": f"{type(exc).__name__}: {exc}"})
                print(f"\nLOGIN FAILED: {exc}\nCheck {reporter.run_dir}")
                return 1
            reporter.write_summary({"passed": True, "step": "login"})

            for scenario in scenarios:
                for attempt in range(1, settings.payment_retries + 2):
                    # one report folder per order (and per attempt)
                    suffix = f"scenario_{scenario.key}" + (f"_retry{attempt - 1}" if attempt > 1 else "")
                    client.reporter = RunReporter(settings.reports_dir, suffix)
                    rep = client.reporter
                    retry = False
                    try:
                        result = flow.place_order(scenario)
                        rep.write_summary({"passed": True, **result})
                        paid = result["payment_completed"]
                        note = "" if paid else "order created, payment NOT completed"
                        print(f"\n{'ORDER PLACED' if paid else 'ORDER CREATED, PAYMENT NOT COMPLETED'}: {result['order_ref']}  {scenario.title}")
                        print(json.dumps(result, indent=2))
                        print(f"Request/response log: {rep.run_dir}")
                        # The SIT payment gateway sometimes rejects a payment before the bank page opens.
                        # That order can never be paid (its link is one-time), so place a fresh one.
                        pay = rep.meta.get("payment", {})
                        rejected = not paid and not pay.get("clicked") and "TXN_FAILURE" in str(pay.get("final_url", ""))
                        if rejected and attempt <= settings.payment_retries:
                            retry = True
                            print(f">>> Payment gateway rejected {result['order_ref']} (AUTHORIZATION_FAILED). "
                                  f"Placing the order again (retry {attempt}/{settings.payment_retries}) ...", flush=True)
                            note = f"gateway rejected payment, retrying (abandoned {result['order_ref']})"
                        if not retry:
                            results.append((scenario.title, paid, result["order_ref"], note))
                    except ApiStepError as exc:
                        rep.write_summary({"passed": False, "error": str(exc)})
                        print(f"\nFAILED {scenario.title}: {exc}\nCheck the last file in {rep.run_dir}")
                        results.append((scenario.title, False, rep.meta.get("order_ref", ""), str(exc).splitlines()[0][:160]))
                    except Exception as exc:  # noqa: BLE001 - always leave a summary behind
                        rep.write_summary({"passed": False, "error": f"{type(exc).__name__}: {exc}"})
                        print(f"\nCRASHED {scenario.title}: {type(exc).__name__}: {exc}")
                        results.append((scenario.title, False, rep.meta.get("order_ref", ""), f"{type(exc).__name__}: {exc}"[:160]))
                    if not retry:
                        break
        finally:
            client.close()

    print("\n================ RESULT ================")
    for title, passed, order, note in results:
        print(f"{'PASS' if passed else 'FAIL'}  {title:<40} {order or '-':<14} {note}")
    return 0 if results and all(r[1] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())

