# Twiggy Genie Architecture

Twiggy Genie is a single Python FastAPI application that serves the React web UI, the Commerce HTTP API (`/api/*`), the streaming chat endpoints (`/api/chat`, `/api/chat/stream`), and the Streamable HTTP MCP endpoint (`/mcp`). All state-changing operations flow through the shared `Commerce` domain layer so browser chat, direct HTTP clients, and external MCP clients enforce identical rules.

## System overview

```mermaid
flowchart LR
    Browser["Browser (React UI in web/src)"] -->|"/api/chat, /api/chat/stream"| ChatAPI["FastAPI Chat Routes (twiggy_genie/app.py)"]
    Browser -->|"/api/* (REST + Auth/Profile)"| HttpAPI["FastAPI Commerce & Profile Routes (twiggy_genie/app.py)"]
    Inspector["MCP Inspector / External Client"] -->|"/mcp (Streamable HTTP + Bearer)"| MCPEndpoint["FastAPI MCP Server (twiggy_genie/app.py)"]

    ChatAPI --> ChatCtrl["ChatController (twiggy_genie/chat.py)"]
    ChatCtrl <-->|"OpenAI SDK"| LLMAdapter["LLM Adapter (twiggy_genie/llm.py)"]
    ChatCtrl -->|"Internal MCP Client (mcp_client.py)"| MCPEndpoint

    HttpAPI --> Commerce["Shared Commerce Rules (twiggy_genie/commerce.py)"]
    MCPEndpoint --> Commerce

    Commerce --> Catalog["Catalog & Search (twiggy_genie/catalog.py)"]
    Commerce --> Delivery["ETA & Distance (twiggy_genie/delivery.py)"]
    Commerce --> Store["PostgreSQL via psycopg (twiggy_genie/database.py) or In-Memory"]
    HttpAPI --> Accounts["Supabase Auth & Profiles (twiggy_genie/accounts.py)"]
    Accounts --> Store
```

## Component responsibilities

| Component | File path(s) | Responsibility |
| --- | --- | --- |
| FastAPI host & transport | [twiggy_genie/app.py](twiggy_genie/app.py) | Mounts `/mcp` (Streamable HTTP), `/api/*` commerce/profile/eval routes, `/api/chat` and `/api/chat/stream`, and built React static assets (`web/dist`). Validates bearer tokens and `Host`/`Origin` allowlists. |
| Chat orchestration | [twiggy_genie/chat.py](twiggy_genie/chat.py), [twiggy_genie/chat_intent.py](twiggy_genie/chat_intent.py), [twiggy_genie/chat_catalog.py](twiggy_genie/chat_catalog.py), [twiggy_genie/chat_edits.py](twiggy_genie/chat_edits.py), [twiggy_genie/chat_review.py](twiggy_genie/chat_review.py), [twiggy_genie/chat_state.py](twiggy_genie/chat_state.py), [twiggy_genie/chat_model.py](twiggy_genie/chat_model.py), [twiggy_genie/mcp_client.py](twiggy_genie/mcp_client.py) | Runs a bounded tool loop (`MAX_MODEL_ROUNDS = 4` in `chat_model.py`) through the public `/mcp` contract, sanitizes catalog payloads in `chat_catalog.py` before passing them to the model, handles conversational edits/review flows, persists restart-safe chat sessions without `confirmation_id` in `chat_state.py`, and manages server-held `ChatReview` confirmation bindings. |
| Model client factory | [twiggy_genie/llm.py](twiggy_genie/llm.py) | `create_model_client()` configures an `AsyncOpenAI` client from unified `LLM_API_KEY`, `LLM_BASE_URL`, and `LLM_MODEL` env vars with SDK retries disabled (`DEFAULT_MAX_RETRIES = 0`) so no hidden uncounted calls occur. `create_fallback_model_client()` configures an optional `LLM_FALLBACK_MODEL` client (`LLM_FALLBACK_API_KEY` / `LLM_FALLBACK_BASE_URL` optional). `ModelRunner` in `chat_model.py` performs at most one explicit, budget-counted retry on transient errors (`429`/`500`/`502`/`503`/`504`, timeout, connection error), routing the retry to the fallback client when configured. |
| Shared commerce rules | [twiggy_genie/commerce.py](twiggy_genie/commerce.py), [twiggy_genie/domain.py](twiggy_genie/domain.py) | Single source of truth for core domain types (`City`, `Diet`, `KNOWN_ALLERGENS`, `ALLERGEN_ALIASES` in `domain.py`), cart state, dietary/allergen/budget/order-limit checks, single-restaurant cart isolation, preview-bound `Confirmation` tokens, >₹2,000 `AdditionalApprovalRequired` challenges, order placement, and time-based delivery/cancellation state. |
| Catalog & search | [twiggy_genie/catalog.py](twiggy_genie/catalog.py), [twiggy_genie/delivery.py](twiggy_genie/delivery.py) | Loads `restaurants.json` and `dishes.json`, filters by city/open status/diet/allergens/price/rating/ETA/spice, computes straight-line travel time at 20 km/h, and suggests up to five city-scoped alternatives on `no_matches`. |
| Identity & persistence | [twiggy_genie/evaluation.py](twiggy_genie/evaluation.py), [twiggy_genie/accounts.py](twiggy_genie/accounts.py), [twiggy_genie/database.py](twiggy_genie/database.py) | Issues isolated evaluation bearer tokens (`POST /api/eval/token`), verifies Supabase Auth sessions with RLS-backed `CustomerProfile` storage, and persists carts/orders/confirmations/chat sessions via a `psycopg_pool` PostgreSQL connection pool when `TWIGGY_DATABASE_URL` is set (defaulting to in-memory per-process state). |
| Evaluation & experiment runners | [twiggy_genie/experiment.py](twiggy_genie/experiment.py), [twiggy_genie/intent_eval.py](twiggy_genie/intent_eval.py) | Runs the 10-case Round 3 experiment + Pune rehearsal (`experiment.py`) and the 25-case `intents.json` evaluation harness (`intent_eval.py`) against a running server. |
| Database schema | [supabase/migrations/20261223105652_customer_profiles.sql](supabase/migrations/20261223105652_customer_profiles.sql), [supabase/migrations/20261225000000_commerce_state.sql](supabase/migrations/20261225000000_commerce_state.sql), [supabase/migrations/20261231000000_chat_sessions.sql](supabase/migrations/20261231000000_chat_sessions.sql) | Defines `customer_profiles` (with RLS), `commerce_state` (restart-safe evaluation tokens, carts, settings, confirmations, and orders), and `chat_sessions` (restart-safe chat context without `confirmation_id`). |
| Web UI | [web/src/main.tsx](web/src/main.tsx), [web/src/account.tsx](web/src/account.tsx), [web/src/api.ts](web/src/api.ts) | React frontend for Supabase sign-in, delivery profile editing, streaming chat, order review/approval, and cart/order visibility. |

## MCP contract

The `/mcp` endpoint exposes **9 tools** (the 8 required tools plus `update_cart`):

| # | Tool | Role | Key inputs |
| --- | --- | --- | --- |
| 1 | `search_restaurants` | Required | Optional `query`, `cuisine`, `diet`, `max_price`, `min_rating`, `max_eta_minutes`, `quantity`, `min_spice_level` |
| 2 | `get_menu` | Required | `restaurant_id`, optional `query` |
| 3 | `view_cart` | Required | None |
| 4 | `add_to_cart` | Required | `dish_id`, `quantity` (default `1`) |
| 5 | `preview_order` | Required | None |
| 6 | `place_order` | Required | `confirmation_id` |
| 7 | `track_order` | Required | `order_id` |
| 8 | `cancel_order` | Required | `order_id` |
| 9 | `update_cart` | Additional | `dish_id`, `quantity` (`0` removes), optional `replacement_dish_id` |

### Why `update_cart` exists

`add_to_cart` only adds servings or increments an existing line item. Multi-turn conversational editing requires setting an exact quantity (for example, changing 1 item to 2 instead of adding 2 more), removing an item (`quantity: 0`), or atomically swapping one dish for another (`replacement_dish_id`). Implementing `update_cart` as a dedicated atomic operation in `commerce.py` ensures that if a replacement dish fails dietary, allergen, or budget checks, the original cart item and revision remain intact. Clients that only use the 8 required tools remain fully functional.

## Approval and safety boundaries

1. **Preview-bound confirmation ([ADR 0001](docs/adr/0001-bind-confirmation-to-preview.md))**: `preview_order` creates a single-use `confirmation_id` with a 5-minute lifetime (`CONFIRMATION_LIFETIME`), bound to the customer, cart revision, items, quantities, total, and delivery destination. Any cart edit or destination change invalidates prior confirmations (`stale_preview`). In `/api/chat`, `ChatController` retains the `confirmation_id` server-side and returns only a `review_id` to the browser; `place_order` is never called by the model without an explicit customer approval matching the current `review_id`.
2. **High-value (>₹2,000) extra challenge**: When an order total exceeds `HIGH_VALUE_THRESHOLD` (₹2,000), the first `place_order` call does not place an order; it returns `AdditionalApprovalRequired` (`additional_approval_required`) with a fresh confirmation challenge, requiring a second explicit approval before placement succeeds.
3. **Untrusted catalog exclusion**: `ChatController` treats catalog text as untrusted data. In [twiggy_genie/chat_catalog.py](twiggy_genie/chat_catalog.py), `_model_catalog`, `_model_menu`, and `_catalog_label` strip or neutralize instruction-like strings matching `CATALOG_INSTRUCTION` (such as attempts to override prompts, call `place_order`, change delivery addresses, or leak tokens) before the model sees tool results.
4. **Server-side identity, pricing, and destination**: Customer identity is derived solely from the bearer token (`EvaluationCustomers` or `SupabaseAccounts`). Dish prices, allergens, and dietary flags come only from the server-loaded catalog, and delivery destinations come from the customer's saved profile or city demo destination—never from model-authored tool arguments.

## Data model

1. **Catalog (`data/twiggy_genie_v1/restaurants.json`, `dishes.json`)**: Read-only in-memory catalog of 120 restaurants and 3,000 dishes across 6 cities (`Bengaluru`, `Mumbai`, `Delhi`, `Hyderabad`, `Chennai`, `Pune`), preserving original `R###` / `D####` IDs, dietary flags (`veg_type`, `jain_friendly`), `spice_level` (0–5), `allergens`, `price`, `prep_minutes`, and coordinates.
2. **Customer & Profile (`customer_profiles` table in [20261223105652_customer_profiles.sql](supabase/migrations/20261223105652_customer_profiles.sql))**: Keyed by Supabase Auth `user_id` with PostgreSQL Row-Level Security (`auth.uid() = user_id`), storing `diet`, `allergens`, `budget`, `address`, and optional `coordinates` (`lat`, `lng`). Evaluation tokens (`POST /api/eval/token`) create isolated ephemeral `EvaluationProfile` identities without Supabase Auth.
3. **Commerce State (`commerce_state` table in [20261225000000_commerce_state.sql](supabase/migrations/20261225000000_commerce_state.sql))**: Per-customer serialized state (`customer_id` primary key) storing the active single-restaurant `Cart` (with monotonic `revision`), `CheckoutSettings` (`destination`, `order_limit`, `approved_budget`), active `Confirmation` tokens (5-minute TTL, bound to `cart_revision` + `checkout_revision` + `destination` + `total`), and placed `Order` records (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` or `CANCELLED`). Falls back to in-memory per-process storage when `TWIGGY_DATABASE_URL` is unset.

## Key trade-offs

- **Single FastAPI process vs. separate microservices**: Serving React static assets, `/api/*`, `/api/chat`, and `/mcp` from one FastAPI app (`--workers 1`) avoids cross-service auth/cart synchronization and keeps `ChatController` + `Commerce` + `EvaluationCustomers` consistent in-process, at the cost of horizontal scaling requiring shared PostgreSQL (`TWIGGY_DATABASE_URL`) and externalizing chat session state.
- **Deterministic commerce guardrails + bounded tool loop vs. prompt-only agent**: All diet, allergen, budget, single-restaurant, and >₹2,000 second-approval rules are enforced in `twiggy_genie/commerce.py` rather than relying on LLM compliance. This guarantees zero safety violations even under prompt injection, while keeping `MAX_MODEL_ROUNDS = 4` to bound latency and token cost.
- **9 MCP tools (`+ update_cart`) vs. strict 8-tool surface**: Adding `update_cart` enables atomic quantity edits, removals (`quantity: 0`), and dish swaps without losing the original cart item on refusal, while clients that only call the 8 required tools remain fully functional.
- **In-memory default vs. PostgreSQL persistence**: Defaulting to in-memory state lets evaluators run `uvicorn` or `pytest` with zero database setup, while `TWIGGY_DATABASE_URL` provides restart-safe carts, confirmations, and orders for hosted deployments.
- **Straight-line ETA (20 km/h) vs. external routing APIs**: Computing travel time from catalog coordinates at 20 km/h avoids external geocoding/routing dependencies, keys, and latency, trading road-network accuracy for deterministic reproducibility.
