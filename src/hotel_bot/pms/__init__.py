"""Full-hotel demonstration, inventory and reusable PMS adapters."""

from .adapter import BasePmsAdapter, CatalogAdapter, EmbeddedPmsAdapter, PmsAdapter, PurchaseAdapter, StaffTaskAdapter
from .bom import ITEMS_ORDER, ROOM_TYPE_BOM, SCENARIOS, SCENARIO_LABELS_ZH, describe_bom_catalog, get_room_bom
from .forecast import forecast, forecast_with_scenarios
from .sources import FullHotelPms, HttpPmsAdapter, PmsManager
from .tasks import detect_pms_exceptions, enrich_rooms_operational_status

__all__ = [
    "BasePmsAdapter",
    "CatalogAdapter",
    "EmbeddedPmsAdapter",
    "FullHotelPms",
    "HttpPmsAdapter",
    "ITEMS_ORDER",
    "PmsAdapter",
    "PmsManager",
    "PurchaseAdapter",
    "ROOM_TYPE_BOM",
    "StaffTaskAdapter",
    "SCENARIOS",
    "SCENARIO_LABELS_ZH",
    "describe_bom_catalog",
    "detect_pms_exceptions",
    "enrich_rooms_operational_status",
    "forecast",
    "forecast_with_scenarios",
    "get_room_bom",
]
