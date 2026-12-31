"""Tests for the order-safety and abuse fixes in the Telegram bot."""
from __future__ import annotations

import json
import os
import time
from typing import Any

import telegram_bot
from modules import conversation_memory
from modules import supabase_gateway
from telegram_bot import TelegramBotRunner, _split_for_telegram, _validate_checkout_field


def _runner() -> tuple[TelegramBotRunner, list[str]]:
    runner = TelegramBotRunner(token="fake-token")
    sent: list[str] = []
    runner.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
    runner._append_chat_log = lambda chat_id, role, text: None  # type: ignore[method-assign]
    return runner, sent


def _say(runner: TelegramBotRunner, chat_id: int, text: str, **chat: Any) -> None:
    runner.process_update({"message": {"chat": {"id": chat_id, **chat}, "text": text}})


CHECKOUT_ANSWERS = ["Rami Haddad", "70123456", "rami@example.com", "Beirut", "Beirut", "Hamra", "Main street, building 2"]


def test_size_and_product_id_are_saved_with_cart_item() -> None:
    runner, sent = _runner()
    _say(runner, 10, "adidas size 42")
    _say(runner, 10, "add it to cart")
    _say(runner, 10, "1")  # pick Galaxy 6 from the list
    _say(runner, 10, "yes")
    state = runner._get_chat_state(10)
    assert state.bag == ["Adidas Galaxy 6 (Running Shoes) size 42 $60"]
    items = runner._parse_cart_items_for_db(state.bag, state.bag_product_ids)
    assert items[0]["size"] == "42"
    assert items[0]["product_id"] == "adidas-galaxy-6"
    assert items[0]["product_name"] == "Adidas Galaxy 6 (Running Shoes)"


def test_bot_asks_for_size_when_it_is_not_clear() -> None:
    runner, sent = _runner()
    state = runner._get_chat_state(11)
    reply = runner._add_items_to_cart(state, ["New Balance 574M (Casual) $39"])
    if state.pending_size_items:  # only when the product has several sizes in stock
        assert "Which size" in reply
        _say(runner, 11, "99")
        assert "Please pick one of the available sizes" in sent[-1]
        sizes = runner._lookup_product("New Balance 574M (Casual) $39")["sizes"]  # type: ignore[index]
        _say(runner, 11, str(sizes[0]))
        assert state.bag and f"size {sizes[0]}" in state.bag[0]
    else:
        assert state.bag and "size" in state.bag[0]


def test_checkout_with_empty_cart_is_refused() -> None:
    runner, sent = _runner()
    _say(runner, 12, "checkout 10 pairs of Jordans at $1 each")
    state = runner._get_chat_state(12)
    assert "cart is empty" in sent[-1].lower()
    assert state.order_stage is None


def test_checkout_answers_are_not_treated_as_product_searches() -> None:
    runner, sent = _runner()
    state = runner._get_chat_state(13)
    state.bag = ["Adidas TERREX (Hiking Shoes) size 45 $80"]
    _say(runner, 13, "finish my order")
    for text in CHECKOUT_ANSWERS[:-1]:
        _say(runner, 13, text)
    _say(runner, 13, "Near the store, I'll take the stairs, 3rd floor, add to cart shop")
    assert state.order_stage == "confirm_order"
    assert "Order Summary" in sent[-1]


def test_phone_and_email_are_checked() -> None:
    assert _validate_checkout_field("phone", "not a phone")[1]
    assert _validate_checkout_field("phone", "+961 70 123 456") == ("+96170123456", None)
    assert _validate_checkout_field("email", "nope")[1]
    assert _validate_checkout_field("email", "Rami@Example.com") == ("rami@example.com", None)
    assert _validate_checkout_field("name", "A" * 500)[1]
    assert _validate_checkout_field("name", "رامي حداد") == ("رامي حداد", None)


def test_customer_can_cancel_during_checkout() -> None:
    runner, sent = _runner()
    state = runner._get_chat_state(14)
    state.bag = ["Adidas TERREX (Hiking Shoes) size 45 $80"]
    _say(runner, 14, "finish my order")
    _say(runner, 14, "cancel")
    assert state.order_stage is None
    assert state.bag
    assert "stopped checkout" in sent[-1]


def _fill_checkout(runner: TelegramBotRunner, chat_id: int) -> None:
    state = runner._get_chat_state(chat_id)
    state.bag = ["Adidas TERREX (Hiking Shoes) size 45 $80"]
    _say(runner, chat_id, "finish my order")
    for text in CHECKOUT_ANSWERS:
        _say(runner, chat_id, text)


def test_database_error_is_hidden_and_only_one_reply_is_sent(monkeypatch: Any) -> None:
    class FailedInsert:
        success = False
        order_id = None
        error_message = 'Supabase HTTP 401: {"message":"Invalid API key"}'

    class FakeDb:
        def create_order(self, **_: Any) -> FailedInsert:
            return FailedInsert()

    monkeypatch.setattr(telegram_bot, "get_supabase_client", lambda: FakeDb())
    runner, sent = _runner()
    _fill_checkout(runner, 15)
    before = len(sent)
    _say(runner, 15, "yes")
    replies = sent[before:]
    assert len(replies) == 1
    assert "Invalid API key" not in replies[0]
    assert "Supabase" not in replies[0]
    assert "couldn't place your order" in replies[0]
    assert runner._get_chat_state(15).order_stage == "confirm_order"


def test_half_saved_order_is_cancelled_and_not_confirmed(monkeypatch: Any) -> None:
    calls: list[tuple[str, Any]] = []

    class Ok:
        success = True
        order_id = "ORD-101"
        error_message = ""

    class ItemsFailed:
        success = False
        item_count = 0
        error_message = "items failed"

    class FakeDb:
        def create_order(self, **_: Any) -> Ok:
            return Ok()

        def create_order_items(self, order_id: str, items: list[dict[str, Any]]) -> ItemsFailed:
            calls.append(("items", items))
            return ItemsFailed()

        def update_order_status(self, order_id: str, status: str) -> bool:
            calls.append(("status", (order_id, status)))
            return True

    monkeypatch.setattr(telegram_bot, "get_supabase_client", lambda: FakeDb())
    runner, sent = _runner()
    _fill_checkout(runner, 16)
    _say(runner, 16, "yes")
    assert ("status", ("ORD-101", "cancelled")) in calls
    assert "confirmed" not in sent[-1]


def test_saved_order_uses_text_order_id_and_sends_size(monkeypatch: Any) -> None:
    saved: dict[str, Any] = {}

    class Ok:
        success = True
        order_id = "ORD-102"
        error_message = ""

    class ItemsOk:
        success = True
        item_count = 1
        error_message = ""

    class FakeDb:
        def create_order(self, **kwargs: Any) -> Ok:
            saved["order"] = kwargs
            return Ok()

        def create_order_items(self, order_id: str, items: list[dict[str, Any]]) -> ItemsOk:
            saved["items"] = items
            return ItemsOk()

    monkeypatch.setattr(telegram_bot, "get_supabase_client", lambda: FakeDb())
    runner, sent = _runner()
    runner._send_order_to_admin = lambda chat_id, data, ref="": None  # type: ignore[method-assign]
    _fill_checkout(runner, 17)
    _say(runner, 17, "yes")
    assert "Your order #ORD-102 has been confirmed" in sent[-1]
    assert "4-6 business days" in sent[-1]
    assert saved["items"][0]["size"] == "45"
    assert saved["order"]["customer_phone"] == "70123456"


def test_order_is_not_confirmed_when_admin_is_not_told_and_no_database(monkeypatch: Any) -> None:
    monkeypatch.setattr(telegram_bot, "get_supabase_client", lambda: None)
    monkeypatch.delenv("FLEX_ADMIN_TELEGRAM_CHAT_ID", raising=False)
    runner, sent = _runner()
    _fill_checkout(runner, 18)
    _say(runner, 18, "yes")
    assert "confirmed" not in sent[-1]
    assert runner._get_chat_state(18).bag


def test_orders_per_day_are_limited(monkeypatch: Any) -> None:
    runner, sent = _runner()
    state = runner._get_chat_state(19)
    state.confirmed_order_times = [time.time()] * telegram_bot.MAX_ORDERS_PER_DAY
    state.bag = ["Adidas TERREX (Hiking Shoes) size 45 $80"]
    _say(runner, 19, "finish my order")
    assert state.order_stage is None
    assert "already placed several orders" in sent[-1]


def test_long_messages_edits_and_groups_are_ignored_or_refused() -> None:
    runner, sent = _runner()
    _say(runner, 20, "a" * (telegram_bot.MAX_INPUT_CHARS + 1))
    assert "too long" in sent[-1]

    count = len(sent)
    runner.process_update({"edited_message": {"chat": {"id": 20, "type": "private"}, "text": "yes"}})
    _say(runner, -100123, "hi", type="group")
    assert len(sent) == count

    _say(runner, 21, "hi", type="private")
    assert len(sent) == count + 1


def test_flooding_is_rate_limited() -> None:
    runner, sent = _runner()
    for _ in range(telegram_bot.RATE_LIMIT_PER_MINUTE + 10):
        _say(runner, 22, "hi")
    warnings = [m for m in sent if "very fast" in m]
    assert len(warnings) == 1
    assert len(sent) == telegram_bot.RATE_LIMIT_PER_MINUTE + 1


def test_long_replies_are_split_for_telegram() -> None:
    text = "\n".join(f"line {i} " + "x" * 90 for i in range(200))
    chunks = _split_for_telegram(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= telegram_bot.TELEGRAM_MAX_MESSAGE_CHARS for chunk in chunks)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")


def test_old_logs_are_deleted(monkeypatch: Any, tmp_path: Any) -> None:
    log_dir = tmp_path / "chat_history"
    mem_dir = tmp_path / "chat_memory"
    log_dir.mkdir()
    mem_dir.mkdir()
    monkeypatch.setattr(telegram_bot, "LOG_DIR", log_dir)
    monkeypatch.setattr(telegram_bot, "MEMORY_DIR", mem_dir)
    old_log = log_dir / "1.jsonl"
    new_log = log_dir / "2.jsonl"
    old_mem = mem_dir / "1.json"
    for path in (old_log, new_log, old_mem):
        path.write_text("{}", encoding="utf-8")
    old = time.time() - (telegram_bot.LOG_RETENTION_DAYS + 1) * 24 * 60 * 60
    os.utime(old_log, (old, old))
    os.utime(old_mem, (old, old))

    runner, _ = _runner()
    runner.chat_states[99] = telegram_bot.ChatState(last_seen_at=int(old))
    runner.cleanup_old_data()
    assert not old_log.exists()
    assert not old_mem.exists()
    assert new_log.exists()
    assert 99 not in runner.chat_states


def test_saved_address_survives_one_week_expiry(monkeypatch: Any, tmp_path: Any) -> None:
    monkeypatch.setattr(conversation_memory, "MEMORY_DIR", tmp_path)
    conversation_memory.save_memory(
        "555",
        {
            "last_intent": "search_product",
            "saved_delivery_profile": {"governorate": "Beirut"},
            "updated_at": int(time.time()) - 8 * 24 * 60 * 60,
        },
    )
    assert conversation_memory.load_delivery_profile("555") == {"governorate": "Beirut"}
    assert "last_intent" not in conversation_memory.load_memory("555")
    assert conversation_memory._memory_path("../../etc/passwd").name == "______etc_passwd.json"


def test_supabase_headers_for_new_and_legacy_keys(monkeypatch: Any) -> None:
    captured: list[dict[str, str]] = []

    class FakeResponse:
        def __enter__(self) -> "FakeResponse":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps([{"id": "ORD-103"}]).encode("utf-8")

    def fake_urlopen(request: Any, timeout: int = 10) -> FakeResponse:
        captured.append({k.lower(): v for k, v in request.header_items()})
        return FakeResponse()

    monkeypatch.setattr(supabase_gateway.urllib.request, "urlopen", fake_urlopen)

    new_client = supabase_gateway.SupabaseClient("https://example.supabase.co", "sb_secret_test")
    result = new_client.create_order("N", "e@x.com", "70123456", "g", "d", "v", "a", 84.0, "2026-12-31")
    assert result.success and result.order_id == "ORD-103"
    assert "authorization" not in captured[-1]
    assert captured[-1]["apikey"] == "sb_secret_test"

    legacy_client = supabase_gateway.SupabaseClient("https://example.supabase.co", "eyJlegacy")
    legacy_client.create_order("N", "e@x.com", "70123456", "g", "d", "v", "a", 84.0, "2026-12-31")
    assert captured[-1]["authorization"] == "Bearer eyJlegacy"
