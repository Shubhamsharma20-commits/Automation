"""Order scenarios (single/multi line, single/multi quantity) read from scenarios.json."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import PROJECT_ROOT

SCENARIO_FILE = PROJECT_ROOT / "scenarios.json"


@dataclass
class Line:
    """One cart line: a product size (EAN) and how many of it."""

    product_id: int
    qty: int
    attribute_id: int | None = None  # looked up from the EAN when empty
    ean: str = ""
    size: str = ""
    # filled in while the order is placed
    id_cart_product: int | None = None
    delivery_flag: int | None = None

    @property
    def label(self) -> str:
        return f"{self.product_id}/EAN {self.ean or self.size or self.attribute_id} x{self.qty}"


@dataclass
class Scenario:
    key: str
    name: str
    lines: list[Line] = field(default_factory=list)

    @property
    def title(self) -> str:
        return f"[{self.key}] {self.name}"


def load_scenarios(path: Path = SCENARIO_FILE) -> dict[str, Scenario]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    scenarios: dict[str, Scenario] = {}
    for key, spec in data.items():
        if key.startswith("_"):
            continue
        lines = []
        for entry in spec["lines"]:
            if not entry.get("ean") and not entry.get("attribute_id"):
                raise ValueError(f"scenarios.json: {key} has a line without an 'ean'")
            lines.append(
                Line(
                    product_id=int(entry["product_id"]),
                    qty=int(entry["qty"]),
                    attribute_id=int(entry["attribute_id"]) if entry.get("attribute_id") else None,
                    ean=str(entry.get("ean", "")),
                    size=str(entry.get("size", "")),
                )
            )
        scenarios[key] = Scenario(key, spec["name"], lines)
    return scenarios


def pick_scenarios(choice: str, available: dict[str, Scenario]) -> list[Scenario]:
    """choice: 'all', or comma-separated names such as 'MLSQ', 'slsq,mlmq' or numbers '1,4'."""
    if choice.strip().lower() == "all":
        return list(available.values())
    by_name = {k.lower(): s for k, s in available.items()}
    by_number = {str(i): s for i, s in enumerate(available.values(), start=1)}
    picked: list[Scenario] = []
    for token in (t.strip() for t in choice.split(",") if t.strip()):
        scenario = by_name.get(token.lower()) or by_number.get(token)
        if not scenario:
            raise ValueError(f"Unknown scenario {token!r}. Choose from: {', '.join(available)} or 'all'.")
        picked.append(scenario)
    return picked
