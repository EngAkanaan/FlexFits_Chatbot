"""Live inventory hookup tests. They use fake stock only and never reach the real database."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

import telegram_bot
from modules import live_inventory
from modules.live_inventory import LiveInventory
from telegram_bot import TelegramBotRunner, _compute_cart_totals

# Same shape as the website's products table, with made-up values.
FAKE_PRODUCTS: List[Dict[str, Any]] = [
    {"Product_ID": "T001", "Name_of_Product": "Running Shoes", "Name_of_Brand": "Hoka", "Type": "Running",
     "Category": "Shoes", "Gender": "Men", "Price": 110, "original_price": None, "on_sale": False,
     "Status": "Active", "colors": ["beige"], "size_stock": [{"left": 1, "size": "42", "sold": 0, "stock": 1}]},
    {"Product_ID": "T002", "Name_of_Product": "Running Shoes", "Name_of_Brand": "Hoka", "Type": "Running",
     "Category": "Shoes", "Gender": "Men", "Price": 110, "original_price": None, "on_sale": False,
     "Status": "Active", "colors": ["beige"], "size_stock": [{"left": 1, "size": "44", "sold": 0, "stock": 1}]},
    {"Product_ID": "T003", "Name_of_Product": "Running Shoes", "Name_of_Brand": "Hoka", "Type": "Running",
     "Category": "Shoes", "Gender": "Men", "Price": 110, "original_price": None, "on_sale": False,
     "Status": "Active", "colors": ["white"], "size_stock": [{"left": 1, "size": "41.5", "sold": 0, "stock": 1}]},
    {"Product_ID": "T004", "Name_of_Product": "Casual Shoes", "Name_of_Brand": "Nike", "Type": "Casual",
     "Category": "Shoes", "Gender": "Women", "Price": 55, "original_price": 70, "on_sale": True,
     "Status": "Active", "colors": ["pink"], "size_stock": [{"left": 1, "size": "40", "sold": 0, "stock": 1}]},
    {"Product_ID": "T005", "Name_of_Product": "Casual Shoes", "Name_of_Brand": "Puma", "Type": "Casual",
     "Category": "Shoes", "Gender": "Women", "Price": 40, "original_price": None, "on_sale": False,
     "Status": "Active", "colors": ["black"], "size_stock": [{"left": 1, "size": "39", "sold": 0, "stock": 1}]},
]


class FakeDatabase:
    """Records every request so tests can check nothing is written."""

    def __init__(self, products: List[Dict[str, Any]], held: Optional[List[Dict[str, Any]]] = None,
                 fail: bool = False) -> None:
        self.products = products
        self.held = held or []
        self.fail = fail
        self.requests: List[tuple[str, str]] = []

    def __call__(self, url: str, headers: Dict[str, str], body: Optional[bytes], method: str) -> Any:
        self.requests.append((method, url))
        if self.fail:
            raise RuntimeError("network down")
        if "/rpc/get_active_stock_reservation_totals" in url:
            return self.held
        if "/products?" in url:
            return self.products
        if "/store_settings?" in url:
            return [{"delivery_fee": "5.00", "free_delivery_threshold": "80.00"}]
        raise AssertionError(f"unexpected request {method} {url}")


@pytest.fixture
def live(monkeypatch: Any) -> FakeDatabase:
    fake = FakeDatabase(FAKE_PRODUCTS)
    reader = LiveInventory("https://example.supabase.co", "sb_publishable_test", fetch=fake, cache_seconds=0)
    monkeypatch.setattr(live_inventory, "get_live_inventory", lambda: reader)
    return fake


def _runner() -> tuple[TelegramBotRunner, list[str]]:
    runner = TelegramBotRunner(token="fake-token")
    sent: list[str] = []
    runner.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    runner._append_chat_log = lambda chat_id, role, text: None  # type: ignore[method-assign]
    return runner, sent


def test_reads_only_safe_columns_and_never_writes(live: FakeDatabase) -> None:
    runner, _ = _runner()
    rows = runner.rag_service.retriever._load_inventory_rows()
    assert {row["id"] for row in rows} == {"T001", "T002", "T003", "T004", "T005"}
    product_urls = [url for method, url in live.requests if "/products?" in url]
    assert product_urls and all("Cost" not in url and "Items_Sold" not in url for url in product_urls)
    assert all(method == "GET" or "/rpc/get_active_stock_reservation_totals" in url for method, url in live.requests)


def test_live_stock_is_used_for_search_and_cart(live: FakeDatabase) -> None:
    runner, sent = _runner()
    runner.process_update({"message": {"chat": {"id": 1}, "text": "hoka size 44"}})
    assert "Hoka" in sent[-1]
    state = runner._get_chat_state(1)
    # Beige comes in 42 and 44 (two stock rows); the customer asked for 44.
    reply = runner._add_items_to_cart(state, ["Hoka Running Shoes (Running, beige) $110.0"])
    assert state.bag == ["Hoka Running Shoes (Running, beige) size 44 $110"]
    assert state.bag_product_ids[state.bag[0]] == "T002"
    assert "Done" in reply


def test_colours_are_kept_apart(live: FakeDatabase) -> None:
    runner, _ = _runner()
    index = runner._product_index()
    beige = runner._lookup_product("Hoka Running Shoes (Running, beige) $110")
    white = runner._lookup_product("Hoka Running Shoes (Running, white) $110")
    assert beige and white and beige is not white
    assert beige["sizes"] == ["42", "44"]
    assert white["sizes"] == ["41.5"]
    assert len(index) == 4


def test_stock_held_in_website_checkouts_is_not_offered(monkeypatch: Any) -> None:
    fake = FakeDatabase(FAKE_PRODUCTS, held=[{"product_id": "T005", "size": "39", "quantity": 1}])
    reader = LiveInventory("https://example.supabase.co", "sb_publishable_test", fetch=fake, cache_seconds=0)
    monkeypatch.setattr(live_inventory, "get_live_inventory", lambda: reader)
    runner, _ = _runner()
    assert runner._lookup_product("Puma Casual Shoes (Casual, black) $40") is None or not runner._lookup_product(
        "Puma Casual Shoes (Casual, black) $40")["sizes"]  # type: ignore[index]


def test_sale_uses_website_flag(live: FakeDatabase) -> None:
    runner, _ = _runner()
    snippets = runner.rag_service.retriever.retrieve_inventory_snippets("sale", intent="sale_query", top_k=10)
    assert snippets and all("T004" in s for s in snippets)


def test_delivery_fee_and_free_delivery_come_from_store_settings(live: FakeDatabase, monkeypatch: Any) -> None:
    monkeypatch.setattr(live_inventory, "get_live_inventory", live_inventory.get_live_inventory)
    reader = LiveInventory("https://example.supabase.co", "sb_publishable_test", fetch=live, cache_seconds=0)
    monkeypatch.setattr(live_inventory, "get_live_inventory", lambda: reader)
    assert _compute_cart_totals(["Puma Casual Shoes (Casual, black) size 39 $40"]) == (40.0, 5.0, 45.0)
    assert _compute_cart_totals(["Hoka Running Shoes (Running, beige) size 44 $110"]) == (110.0, 0.0, 110.0)


def test_database_down_falls_back_to_file(monkeypatch: Any) -> None:
    fake = FakeDatabase(FAKE_PRODUCTS, fail=True)
    reader = LiveInventory("https://example.supabase.co", "sb_publishable_test", fetch=fake, cache_seconds=0)
    monkeypatch.setattr(live_inventory, "get_live_inventory", lambda: reader)
    runner, _ = _runner()
    rows = runner.rag_service.retriever._load_inventory_rows()
    assert rows and all(not str(row["id"]).startswith("T0") for row in rows)
    assert _compute_cart_totals(["X (Casual) size 40 $40"])[1] == 4.0


def test_live_mode_needs_url_and_key(monkeypatch: Any) -> None:
    monkeypatch.setenv("FLEX_INVENTORY_SOURCE", "supabase")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    assert live_inventory.get_live_inventory() is None
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    reader = live_inventory.get_live_inventory()
    assert reader is not None and reader.categories == ["Shoes"]
    monkeypatch.setenv("FLEX_INVENTORY_SOURCE", "file")
    assert live_inventory.get_live_inventory() is None


def test_test_orders_never_touch_real_stock(live: FakeDatabase, monkeypatch: Any) -> None:
    """A full order in live-stock mode saves through the order client only; stock reads stay read-only."""
    saved: Dict[str, Any] = {}

    class Ok:
        success = True
        order_id = "ORD-TEST"
        error_message = ""

    class ItemsOk:
        success = True
        item_count = 1
        error_message = ""

    class FakeOrders:
        def create_order(self, **kwargs: Any) -> Ok:
            saved["order"] = kwargs
            return Ok()

        def create_order_items(self, order_id: str, items: list[dict[str, Any]]) -> ItemsOk:
            saved["items"] = items
            return ItemsOk()

    monkeypatch.setattr(telegram_bot, "get_supabase_client", lambda: FakeOrders())
    runner, sent = _runner()
    runner._send_order_to_admin = lambda chat_id, data, ref="": None  # type: ignore[method-assign]
    state = runner._get_chat_state(7)
    runner._add_items_to_cart(state, ["Puma Casual Shoes (Casual, black) $40"])
    runner.process_update({"message": {"chat": {"id": 7}, "text": "finish my order"}})
    for text in ["Test Customer", "70123456", "test@example.com", "Beirut", "Beirut", "Hamra", "Building 1"]:
        runner.process_update({"message": {"chat": {"id": 7}, "text": text}})
    assert "Total: $45.00" in sent[-1]
    runner.process_update({"message": {"chat": {"id": 7}, "text": "yes"}})
    assert "#ORD-TEST" in sent[-1]
    assert saved["items"][0]["product_id"] == "T005"
    assert saved["items"][0]["size"] == "39"
    assert saved["order"]["total"] == 45.0
    assert all(method == "GET" or "/rpc/get_active_stock_reservation_totals" in url for method, url in live.requests)
