"""Build an order from what the user types (console now, a UI later), instead of from scenarios.json.

An item is: product id + EAN (or size) + quantity.
    --item 560664:8905053539168:2        non-interactive (what a UI can call)
    python place_order.py                  asks the same three questions in the console
"""
from __future__ import annotations

from core.scenarios import Line, Scenario


def _is_ean(text: str) -> bool:
    return text.isdigit() and len(text) >= 8


def make_line(product_id: str, ean_or_size: str, qty: str) -> Line:
    """Validate and build one cart line. Raises ValueError with a message the user can read."""
    product_id, ean_or_size, qty = product_id.strip(), ean_or_size.strip(), qty.strip()
    if not product_id.isdigit():
        raise ValueError(f"Product id must be a number, got {product_id!r}")
    if not ean_or_size:
        raise ValueError("Give an EAN (or a size such as 40 / M)")
    if not qty.isdigit() or int(qty) < 1:
        raise ValueError(f"Quantity must be 1 or more, got {qty!r}")
    return Line(
        product_id=int(product_id),
        qty=int(qty),
        ean=ean_or_size if _is_ean(ean_or_size) else "",
        size="" if _is_ean(ean_or_size) else ean_or_size,
    )


def parse_item(text: str) -> Line:
    """'560664:8905053539168:2' -> Line. Order is productId:EAN-or-size:qty."""
    parts = text.split(":")
    if len(parts) != 3:
        raise ValueError(f"--item must look like productId:EAN:qty (for example 560664:8905053539168:2), got {text!r}")
    return make_line(*parts)


def custom_scenario(lines: list[Line]) -> Scenario:
    kind = ("Multi Line" if len(lines) > 1 else "Single Line") + (
        " Multi Quantity" if any(line.qty > 1 for line in lines) else " Single Quantity"
    )
    return Scenario("custom", f"Custom order ({kind})", lines)


def _ask(prompt: str) -> str:
    return input(prompt).strip()


def ask_lines() -> list[Line]:
    """Ask in the console: how many items, then product id / EAN (or size) / quantity for each."""
    print("\nPlace an order. For each item give the product id, the EAN (or the size) and the quantity.")
    print("Press Ctrl+C to cancel.\n")
    lines: list[Line] = []
    while True:
        number = len(lines) + 1
        print(f"--- Item {number} ---")
        while True:
            try:
                line = make_line(
                    _ask("  Product id (e.g. 560664)      : "),
                    _ask("  EAN (or size, e.g. 40 or M)   : "),
                    _ask("  Quantity                      : "),
                )
                break
            except ValueError as exc:
                print(f"  ! {exc}. Try this item again.\n")
        lines.append(line)
        if _ask("Add another item to the same order? [y/N]: ").lower() not in ("y", "yes"):
            return lines


def confirm(lines: list[Line]) -> bool:
    print("\nOrder to place:")
    for number, line in enumerate(lines, start=1):
        what = f"EAN {line.ean}" if line.ean else f"size {line.size}"
        print(f"  {number}. product {line.product_id}, {what}, quantity {line.qty}")
    return _ask("Place this order? [Y/n]: ").lower() in ("", "y", "yes")
