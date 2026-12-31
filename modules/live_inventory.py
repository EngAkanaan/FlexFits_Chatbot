"""
Live inventory from the FLEX Supabase database (read only).

When FLEX_INVENTORY_SOURCE=supabase, the bot reads products, per-size stock and
delivery settings from the same database as the website instead of the static
data/inventory.json file. The bot never writes stock here, and it never asks for
cost or sales columns, so they can't end up in a reply.

Settings (environment variables):
  FLEX_INVENTORY_SOURCE          "supabase" to use the live database, anything else = local file
  SUPABASE_URL                   https://<project>.supabase.co
  SUPABASE_PUBLISHABLE_KEY       read-only public key (preferred for reading stock)
  SUPABASE_SECRET_KEY / SUPABASE_SERVICE_ROLE_KEY   used only if no publishable key is set
  FLEX_INVENTORY_CATEGORIES      comma list of categories to sell, default "Shoes"
  FLEX_INVENTORY_CACHE_SECONDS   how long to reuse a fetched catalogue, default 60
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

# Only the columns the bot needs. Cost and Items_Sold are deliberately left out.
PRODUCT_COLUMNS = [
    "Product_ID",
    "Name_of_Product",
    "Name_of_Brand",
    "Type",
    "Category",
    "Gender",
    "Price",
    "original_price",
    "on_sale",
    "Status",
    "colors",
    "size_stock",
]

Fetcher = Callable[[str, Dict[str, str], Optional[bytes], str], Any]


def live_inventory_enabled() -> bool:
    return os.getenv("FLEX_INVENTORY_SOURCE", "").strip().lower() == "supabase"


def _default_fetch(url: str, headers: Dict[str, str], body: Optional[bytes], method: str) -> Any:
    request = urllib.request.Request(url=url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Supabase HTTP {error.code} while reading inventory") from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(f"Supabase network error while reading inventory: {error}") from None
    return json.loads(raw) if raw else []


class LiveInventory:
    def __init__(
        self,
        supabase_url: str,
        api_key: str,
        categories: List[str] | None = None,
        cache_seconds: int = 60,
        fetch: Fetcher | None = None,
    ) -> None:
        self.base_url = supabase_url.rstrip("/") + "/rest/v1"
        self.api_key = api_key
        self.categories = [c.strip() for c in (categories or ["Shoes"]) if c.strip()]
        self.cache_seconds = max(0, cache_seconds)
        self._fetch = fetch or _default_fetch
        self._lock = threading.Lock()
        self._rows: List[Dict[str, object]] = []
        self._rows_at = 0.0
        self._settings: Dict[str, float | None] = {}
        self._settings_at = 0.0

    def _headers(self) -> Dict[str, str]:
        headers = {"apikey": self.api_key, "Accept": "application/json", "Content-Type": "application/json"}
        if self.api_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _get(self, table: str, params: Dict[str, str]) -> Any:
        url = f"{self.base_url}/{table}?{urllib.parse.urlencode(params)}"
        return self._fetch(url, self._headers(), None, "GET")

    def _reserved_quantities(self) -> Dict[tuple[str, str], int]:
        """Stock held in other customers' open website checkouts (best effort)."""
        try:
            rows = self._fetch(
                f"{self.base_url}/rpc/get_active_stock_reservation_totals", self._headers(), b"{}", "POST"
            )
        except Exception as error:  # noqa: BLE001
            print(f"Warning: could not read stock reservations: {error}")
            return {}
        held: Dict[tuple[str, str], int] = {}
        for row in rows if isinstance(rows, list) else []:
            try:
                key = (str(row.get("product_id")), str(row.get("size")))
                held[key] = held.get(key, 0) + int(row.get("quantity") or 0)
            except (TypeError, ValueError, AttributeError):
                continue
        return held

    def _to_inventory_row(self, product: Dict[str, Any], held: Dict[tuple[str, str], int]) -> Dict[str, object] | None:
        product_id = str(product.get("Product_ID") or "").strip()
        if not product_id:
            return None
        stock_by_size: Dict[str, int] = {}
        for entry in product.get("size_stock") or []:
            if not isinstance(entry, dict):
                continue
            size = str(entry.get("size") or "").strip()
            if not size:
                continue
            try:
                left = int(entry.get("left") or 0)
            except (TypeError, ValueError):
                left = 0
            stock_by_size[size] = max(0, left - held.get((product_id, size), 0))
        colors = product.get("colors") or []
        color = "/".join(str(c) for c in colors if c) if isinstance(colors, list) else str(colors or "")
        gender = str(product.get("Gender") or "unisex").strip().lower() or "unisex"
        return {
            "id": product_id,
            "brand": str(product.get("Name_of_Brand") or "").strip(),
            "model": str(product.get("Name_of_Product") or "").strip(),
            "type": str(product.get("Type") or product.get("Category") or "").strip(),
            "category": str(product.get("Category") or "").strip(),
            "color": color or "Unknown",
            "gender": gender,
            "price": product.get("Price") or 0,
            "original_price": product.get("original_price"),
            "on_sale": bool(product.get("on_sale")),
            "stock_by_size": stock_by_size,
        }

    def products(self) -> List[Dict[str, object]]:
        """Return active products in the chosen categories, cached for cache_seconds."""
        with self._lock:
            if self._rows and time.time() - self._rows_at < self.cache_seconds:
                return list(self._rows)
            try:
                params = {"select": ",".join(PRODUCT_COLUMNS), "Status": "eq.Active", "order": "Product_ID"}
                if self.categories:
                    params["Category"] = "in.(" + ",".join(f'"{c}"' for c in self.categories) + ")"
                products = self._get("products", params)
                held = self._reserved_quantities()
                rows = [
                    row
                    for row in (self._to_inventory_row(p, held) for p in products if isinstance(p, dict))
                    if row is not None
                ]
                self._rows, self._rows_at = rows, time.time()
            except Exception as error:  # noqa: BLE001
                # Keep serving the last good catalogue; the caller falls back to the file if empty.
                print(f"Warning: live inventory unavailable, using last known stock: {error}")
            return list(self._rows)

    def delivery_settings(self) -> Dict[str, float | None]:
        """Return {"delivery_fee": x, "free_delivery_threshold": y} from store_settings."""
        with self._lock:
            if self._settings and time.time() - self._settings_at < self.cache_seconds:
                return dict(self._settings)
            try:
                rows = self._get("store_settings", {"select": "delivery_fee,free_delivery_threshold", "id": "eq.global"})
                if isinstance(rows, list) and rows:
                    row = rows[0]
                    threshold = row.get("free_delivery_threshold")
                    self._settings = {
                        "delivery_fee": float(row.get("delivery_fee")),
                        "free_delivery_threshold": float(threshold) if threshold is not None else None,
                    }
                    self._settings_at = time.time()
            except Exception as error:  # noqa: BLE001
                print(f"Warning: could not read delivery settings: {error}")
            return dict(self._settings)


_instance: LiveInventory | None = None
_instance_key: tuple[str, ...] | None = None


def get_live_inventory() -> LiveInventory | None:
    """Return the shared live inventory reader, or None when it is not configured."""
    global _instance, _instance_key
    if not live_inventory_enabled():
        return None
    url = os.getenv("SUPABASE_URL", "").strip()
    key = (
        os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()
        or os.getenv("SUPABASE_SECRET_KEY", "").strip()
        or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    )
    if not url.startswith("https://") or not key:
        print("Warning: FLEX_INVENTORY_SOURCE=supabase needs SUPABASE_URL (https) and a key; using the local file.")
        return None
    categories = os.getenv("FLEX_INVENTORY_CATEGORIES", "Shoes").split(",")
    try:
        cache_seconds = int(os.getenv("FLEX_INVENTORY_CACHE_SECONDS", "60"))
    except ValueError:
        cache_seconds = 60
    cache_key = (url, key, ",".join(categories), str(cache_seconds))
    if _instance is None or _instance_key != cache_key:
        _instance = LiveInventory(url, key, categories=categories, cache_seconds=cache_seconds)
        _instance_key = cache_key
    return _instance


def delivery_fee_for(subtotal: float, default_fee: float = 4.0) -> float:
    """Delivery fee from the live store settings when available, else the default."""
    live = get_live_inventory()
    settings = live.delivery_settings() if live else {}
    fee = settings.get("delivery_fee")
    if fee is None:
        return default_fee
    threshold = settings.get("free_delivery_threshold")
    if threshold is not None and subtotal >= threshold:
        return 0.0
    return float(fee)
