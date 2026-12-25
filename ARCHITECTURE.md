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
| Chat orchestration | [twiggy_genie/chat.py](twiggy_genie/chat.py), [twiggy_genie/chat_intent.py](twiggy_genie/chat_intent.py), [twiggy_genie/chat_catalog.py](twiggy_genie/chat_catalog.py), [twiggy_genie/chat_model.py](twiggy_genie/chat_model.py), [twiggy_genie/mcp_client.py](twiggy_genie/mcp_client.py) | Runs a bounded tool loop (`MAX_MODEL_ROUNDS = 4` in `chat_model.py`) through the public `/mcp` contract, sanitizes catalog payloads in `chat_catalog.py` before passing them to the model, and manages server-held `ChatReview` confirmation bindings. |
| Model client factory | [twiggy_genie/llm.py](twiggy_genie/llm.py) | `create_model_client()` configures an `AsyncOpenAI` client for either Gemini (`gemini-3.5-flash-lite` default) or Azure OpenAI based on `.env` / environment variables. |
| Shared commerce rules | [twiggy_genie/commerce.py](twiggy_genie/commerce.py), [twiggy_genie/domain.py](twiggy_genie/domain.py) | Single source of truth for core domain types (`City`, `Diet`, `KNOWN_ALLERGENS`, `ALLERGEN_ALIASES` in `domain.py`), cart state, dietary/allergen/budget/order-limit checks, single-restaurant cart isolation, preview-bound `Confirmation` tokens, >₹2,000 `AdditionalApprovalRequired` challenges, order placement, and time-based delivery/cancellation state. |
| Catalog & search | [twiggy_genie/catalog.py](twiggy_genie/catalog.py), [twiggy_genie/delivery.py](twiggy_genie/delivery.py) | Loads `restaurants.json` and `dishes.json`, filters by city/open status/diet/allergens/price/rating/ETA/spice, computes straight-line travel time at 20 km/h, and suggests up to five city-scoped alternatives on `no_matches`. |
| Identity & persistence | [twiggy_genie/evaluation.py](twiggy_genie/evaluation.py), [twiggy_genie/accounts.py](twiggy_genie/accounts.py), [twiggy_genie/database.py](twiggy_genie/database.py) | Issues isolated evaluation bearer tokens (`POST /api/eval/token`), verifies Supabase Auth sessions with RLS-backed `CustomerProfile` storage, and persists carts/orders/confirmations in PostgreSQL when `TWIGGY_DATABASE_URL` is set (defaulting to in-memory per-process state). |
| Evaluation & experiment runners | [twiggy_genie/experiment.py](twiggy_genie/experiment.py), [twiggy_genie/intent_eval.py](twiggy_genie/intent_eval.py) | Runs the 10-case Round 3 experiment + Pune rehearsal (`experiment.py`) and the 25-case `intents.json` evaluation harness (`intent_eval.py`) against a running server. |
| Database schema | [supabase/migrations/20261223105652_customer_profiles.sql](supabase/migrations/20261223105652_customer_profiles.sql), [supabase/migrations/20261225000000_commerce_state.sql](supabase/migrations/20261225000000_commerce_state.sql) | Defines `customer_profiles` (with RLS) and `commerce_state` tables for restart-safe evaluation tokens, carts, settings, confirmations, and orders. |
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
