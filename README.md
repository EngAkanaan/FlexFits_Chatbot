# FlexFits ChatBot

A production-oriented AI shoe store assistant that supports product discovery, cart flow, and checkout through local chat and Telegram, with optional Supabase order persistence.

## Features
- Intent-driven product search and recommendation flow
- Retrieval-augmented responses using inventory and knowledge snippets
- Cart and checkout conversation flow with validation
- Telegram bot mode for customer support and ordering
- Optional Supabase integration for order and order-item storage
- Automated tests for pricing, filtering, RAG, and conversation behavior

## Tech Stack
- Python 3.10+
- Standard library HTTP client (`urllib`) for API calls
- Telegram Bot API (long polling)
- Supabase REST API
- Pytest for testing

## Installation and Setup
1. Clone the repository and enter the project folder.
2. Create and activate a virtual environment.
3. Install dependencies:
   - `pip install -r requirements.txt` (if present)
   - or install project dependencies manually.
4. Configure environment variables:
   - `FLEX_TELEGRAM_BOT_TOKEN` (required for Telegram mode)
   - `FLEX_ADMIN_TELEGRAM_CHAT_ID` (required: the Telegram chat that receives new orders)
   - `SUPABASE_URL` and `SUPABASE_SECRET_KEY` (optional, for persistence; the legacy `SUPABASE_SERVICE_ROLE_KEY` still works)
   - `SUPABASE_ORDER_ID_RPC` (optional: database function that returns the next order ID, such as `generate_order_id`)
   - `FLEX_INVENTORY_SOURCE=supabase` (optional: read live products, per-size stock and delivery fee from the store database instead of `data/inventory.json`; read only)
   - `SUPABASE_PUBLISHABLE_KEY` (used for reading live stock; falls back to the secret key)
   - `FLEX_INVENTORY_CATEGORIES` (default `Shoes`) and `FLEX_INVENTORY_CACHE_SECONDS` (default 60)
   - `FLEX_RATE_LIMIT_PER_MINUTE`, `FLEX_MAX_ORDERS_PER_DAY`, `FLEX_MAX_INPUT_CHARS`, `FLEX_LOG_RETENTION_DAYS` (optional limits; defaults 20, 3, 1000, 30)

## Usage
- Local chat mode:
  - `python main.py --mode local`
- Telegram mode:
  - `python main.py --mode telegram`

## Project Structure
- `main.py`: application entry point
- `telegram_bot.py`: Telegram runtime and conversation handling
- `local_chat.py`: local CLI chat runtime
- `modules/`: core business logic (routing, RAG, memory, Supabase gateway)
- `data/`: static domain data (inventory, intents)
- `knowledge/`: FAQ and policy files used by retrieval/prompting
- `tests/`: automated test suite

## Testing safely
- `python -m pytest` runs every test offline with fake Telegram and fake stock; nothing reaches the real bot or database.
- For a first live test, run with `FLEX_INVENTORY_SOURCE=supabase` (read-only stock) and leave `SUPABASE_SECRET_KEY` unset, so test orders only go to the admin Telegram chat and never write orders or touch stock.
