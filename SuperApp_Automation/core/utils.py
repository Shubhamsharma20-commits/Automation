"""Helpers for digging values out of API responses.

The response shapes were not in the sheet, so lookups search the whole JSON
for any of several likely key names instead of relying on one fixed path.
Once you see a real response you can tighten these to exact paths.
"""
from __future__ import annotations

import binascii
import json
from typing import Any, Iterable, Iterator

EMPTY = (None, "", 0, "0", [], {})


def walk(obj: Any) -> Iterator[dict]:
    """Yield every dict inside a nested JSON structure (depth first)."""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from walk(item)


def find_first(obj: Any, keys: Iterable[str]) -> Any:
    """Return the first non-empty value for the earliest key in `keys` (keys are in priority order)."""
    for wanted in keys:
        wanted = wanted.lower()
        for node in walk(obj):
            for key, value in node.items():
                if key.lower() == wanted and value not in EMPTY and not isinstance(value, (dict, list)):
                    return value
    return None


def as_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


PRODUCT_KEYS = ("productId", "id_product", "product_id")
ATTRIBUTE_KEYS = ("productAttributeId", "id_product_attribute", "product_attribute_id")
CART_PRODUCT_KEYS = ("id_cart_product", "idCartProduct", "cartProductId")


def _get(node: dict, keys: Iterable[str]) -> Any:
    lower = {k.lower(): v for k, v in node.items()}
    for key in keys:
        value = lower.get(key.lower())
        if value not in EMPTY and not isinstance(value, (dict, list)):
            return value
    return None


def find_cart_items(cart_response: Any) -> list[dict]:
    """Collect cart lines: any dict that has both a product id and an attribute id."""
    items, seen = [], set()
    for node in walk(cart_response):
        product_id = as_int(_get(node, PRODUCT_KEYS))
        attribute_id = as_int(_get(node, ATTRIBUTE_KEYS))
        if product_id and attribute_id and (product_id, attribute_id) not in seen:
            seen.add((product_id, attribute_id))
            items.append(
                {
                    "productId": product_id,
                    "productAttributeId": attribute_id,
                    "id_cart_product": as_int(_get(node, CART_PRODUCT_KEYS)),
                    "quantity": as_int(_get(node, ("quantity", "qty"))),
                }
            )
    return items


def find_size_attribute(pdp_response: Any, ean: str = "", size: str = "") -> int | None:
    """Pick the productAttributeId for an EAN or a size label from GET_PDP_SIZES."""
    for node in walk(pdp_response):
        attribute_id = as_int(_get(node, ATTRIBUTE_KEYS + ("attributeId", "id_attribute")))
        # SIT size rows look like {"ID": 3114886, "Name": "44", "EAN": "...", "Quantity": 0}
        if not attribute_id and _get(node, ("ean",)) and _get(node, ("name",)):
            attribute_id = as_int(_get(node, ("id",)))
        if not attribute_id:
            continue
        node_ean = str(_get(node, ("ean", "ean13", "selectedEAN", "barcode")) or "")
        node_size = str(_get(node, ("size", "sizeName", "label", "name", "value")) or "")
        if ean and node_ean == ean:
            return attribute_id
        if size and not ean and node_size.strip().lower() == size.strip().lower():
            return attribute_id
    return None


def decode_hex_cookie(value: str) -> str:
    """SIT cookies (SITCUSTOMER_ID etc.) are hex-encoded strings."""
    try:
        return binascii.unhexlify(value).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return value


def decode_hex_json_cookie(value: str) -> dict:
    try:
        return json.loads(decode_hex_cookie(value))
    except (json.JSONDecodeError, TypeError):
        return {}
