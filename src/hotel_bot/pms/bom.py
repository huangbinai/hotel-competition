"""Three-scenario guestroom consumable Bills of Materials (BOM) by room type."""

from __future__ import annotations

from typing import Any


ITEMS_ORDER: tuple[str, ...] = (
    "water",
    "dental",
    "slippers",
    "shampoo",
    "wash",
    "paper",
    "comb",
    "shower_cap",
    "shaving_kit",
    "child_dental",
    "child_slippers",
    "coffee",
    "tea",
)

SCENARIOS: tuple[str, ...] = ("stayover", "checkout_turnover", "pre_arrival")
MAX_GUEST_COUNT = 8  # Input guard, not a hotel occupancy policy.
BASE_GUESTS = {"king": 2, "twin": 2, "accessible": 2, "family": 3, "suite": 4}
PERSONAL_ITEMS = ("water", "dental", "slippers")

SCENARIO_LABELS_ZH: dict[str, str] = {
    "stayover": "续住消耗",
    "checkout_turnover": "退房翻房更换",
    "pre_arrival": "预抵准备",
}


def _bom_dict(values: tuple[int, ...]) -> dict[str, int]:
    return dict(zip(ITEMS_ORDER, values, strict=True))


_STANDARD_TURNOVER = _bom_dict((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2))
_STANDARD_STAYOVER = _bom_dict((1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1))
_STANDARD_PRE_ARRIVAL = _bom_dict((2, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2))

_FAMILY_TURNOVER = _bom_dict((3, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1, 2, 2))
_FAMILY_STAYOVER = _bom_dict((2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1))
_FAMILY_PRE_ARRIVAL = _bom_dict((3, 0, 3, 0, 0, 0, 0, 0, 0, 0, 1, 2, 2))

_SUITE_TURNOVER = _bom_dict((4, 4, 4, 2, 2, 2, 2, 2, 1, 0, 0, 4, 4))
_SUITE_STAYOVER = _bom_dict((2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 2, 2))
_SUITE_PRE_ARRIVAL = _bom_dict((4, 0, 4, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4))

ROOM_TYPE_BOM: dict[str, dict[str, dict[str, int]]] = {
    "king": {
        "stayover": dict(_STANDARD_STAYOVER),
        "checkout_turnover": dict(_STANDARD_TURNOVER),
        "pre_arrival": dict(_STANDARD_PRE_ARRIVAL),
    },
    "twin": {
        "stayover": dict(_STANDARD_STAYOVER),
        "checkout_turnover": dict(_STANDARD_TURNOVER),
        "pre_arrival": dict(_STANDARD_PRE_ARRIVAL),
    },
    "accessible": {
        "stayover": dict(_STANDARD_STAYOVER),
        "checkout_turnover": dict(_STANDARD_TURNOVER),
        "pre_arrival": dict(_STANDARD_PRE_ARRIVAL),
    },
    "family": {
        "stayover": dict(_FAMILY_STAYOVER),
        "checkout_turnover": dict(_FAMILY_TURNOVER),
        "pre_arrival": dict(_FAMILY_PRE_ARRIVAL),
    },
    "suite": {
        "stayover": dict(_SUITE_STAYOVER),
        "checkout_turnover": dict(_SUITE_TURNOVER),
        "pre_arrival": dict(_SUITE_PRE_ARRIVAL),
    },
}


def valid_guest_count(value: Any) -> bool:
    return value is None or (type(value) is int and 1 <= value <= MAX_GUEST_COUNT)


def arrival_guests(bookings: list[dict], room_no: str, day: str, *, fallback: int | None = None) -> int | None:
    """A same-day arrival takes precedence. Missing counts use the room default."""
    for booking in bookings:
        if booking["room_no"] != room_no:
            continue
        if booking["status"] == "reserved" and (booking.get("check_in") or day) <= day < (
            booking.get("check_out") or "9999-12-31"
        ):
            return booking.get("guest_count")
        if booking["status"] == "checked_in" and (booking.get("arrived_on") or booking.get("check_in")) == day:
            return booking.get("guest_count")
    return fallback


def get_room_bom(room_type: str, scenario: str, *, include_zero: bool = False,
                 guest_count: int | None = None) -> dict[str, int]:
    """Return the BOM quantities for a room type and operational scenario."""
    by_room = ROOM_TYPE_BOM.get(room_type) or ROOM_TYPE_BOM["twin"]
    bom = by_room.get(scenario)
    if bom is None:
        raise ValueError(f"Unknown BOM scenario: {scenario}")
    if not valid_guest_count(guest_count):
        raise ValueError("Invalid guest count")
    if guest_count is not None:
        base = BASE_GUESTS.get(room_type, 2)
        bom = dict(bom)
        for item in PERSONAL_ITEMS:
            bom[item] = (bom[item] * guest_count + base - 1) // base
    if include_zero:
        return dict(bom)
    return {k: v for k, v in bom.items() if v > 0}


def arrival_supplement(room_type: str, guest_count: int | None, kit: dict[str, int],
                       inventory: list[dict]) -> dict[str, int]:
    """Cover larger parties and custom arrival-only items without allocating a second kit."""
    full = get_room_bom(room_type, "checkout_turnover", guest_count=guest_count)
    extra = {}
    for row in inventory:
        key = row["item"]
        required = full[key] if key in PERSONAL_ITEMS else (row.get("pre_arrival") or 0)
        if row.get("active", True) and required > kit.get(key, 0):
            extra[key] = required - kit.get(key, 0)
    return extra


def catalog_bom(inventory: list[dict], room_type: str, scenario: str, *,
                guest_count: int | None = None) -> dict[str, int]:
    """Project the room-type defaults and custom per-room quotas onto the active catalog."""
    defaults = get_room_bom(room_type, scenario, guest_count=guest_count)
    result = {}
    for row in inventory:
        item = row["item"]
        amount = row.get(scenario)
        if amount is None:
            amount = defaults.get(item, 0)
        if amount and row.get("active", True):
            result[item] = amount
    return result


def describe_bom_catalog(inventory: list[dict] | None = None) -> dict[str, Any]:
    """Expose the 3-scenario BOM matrix and Chinese scenario labels."""
    return {
        "base_guests": BASE_GUESTS,
        "personal_items": tuple(k for k in PERSONAL_ITEMS if inventory is None or any(
            r["item"] == k for r in inventory
        )),
        "scenarios": [{"key": k, "label_zh": SCENARIO_LABELS_ZH[k]} for k in SCENARIOS],
        "room_types": {
            rt: {sc: get_room_bom(rt, sc) if inventory is None else catalog_bom(inventory, rt, sc)
                 for sc in SCENARIOS}
            for rt in ROOM_TYPE_BOM
        },
    }
