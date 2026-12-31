# Twiggy Genie

Authenticated food-ordering agent over the 120-restaurant, 3,000-dish dataset with a Streamable HTTP MCP server (`/mcp`, 9 tools), shared Commerce API (`/api/*`), and React UI. See [ARCHITECTURE.md](ARCHITECTURE.md) for the diagram, data model, approval boundaries, and trade-offs.

## Three-line submission description

Twiggy Genie is a FastAPI + React food-ordering service over the 120-restaurant, 3,000-dish dataset with a Streamable HTTP MCP server (`/mcp`, 9 tools) and shared Commerce API (`/api/*`).
All dietary, allergen, spending-limit, single-restaurant, >₹2,000 second-approval, and preview-bound checkout rules are enforced deterministically in server code, with untrusted catalog text sanitized before reaching the LLM.
Next, we would persist chat sessions and pending approvals in PostgreSQL across restarts, add budget-counted retries with a fallback model, and resolve the remaining `needs_review` cases in the 25+ intent harness.

## Feature status

| Area | Status |
| --- | --- |
| Streamable HTTP MCP (`/mcp`, 8 required + `update_cart`) | Done & tested (`tests/test_mcp_http.py`, `tests/test_checkout.py`) |
| Shared Commerce HTTP API (`/api/*`) | Done & tested (`twiggy_genie/commerce.py`) |
| Search, diet/allergen checks, ETA & alternatives | Done & tested (`tests/test_catalog_eval.py`) |
| Chat controller & catalog injection defense | Done & tested (`tests/test_chat_controller_guards.py`, `tests/test_chat_catalog_safety.py`) |
| React UI, Supabase Auth, order items & history | Done & tested (`tests/test_web_account.py`) |
| PostgreSQL persistence (`TWIGGY_DATABASE_URL`) | Implemented (`survive_restart` test gated on `TWIGGY_TEST_DATABASE_URL`) |
| Docker & GHCR publish | Configured ([`Dockerfile`](Dockerfile), [`compose.yaml`](compose.yaml), [workflow](.github/workflows/ghcr-publish.yml)) |
| Hosted Azure Container Apps | Live (`orderproof-mcp`); incognito Supabase Auth UI, budget guard, empty-cart edit, `stale_preview`, cross-user isolation, and all 9 MCP tools verified |

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12–3.14. Extract `twiggy_genie_v1` into `data/twiggy_genie_v1/` (or set `TWIGGY_CATALOG_DIR`). No API key or Supabase login is needed for local `/mcp` and `/api/*`.

```powershell
uv sync --locked
uv run --locked uvicorn twiggy_genie.app:app
```

**With Docker:** `docker compose up --build` (binds `http://127.0.0.1:8000`, single worker, read-only catalog mount).

**With PostgreSQL:** Apply [`20261225000000_commerce_state.sql`](supabase/migrations/20261225000000_commerce_state.sql), set `TWIGGY_DATABASE_URL` in `.env`, and run with `uvicorn --env-file .env`. Keep credentials out of browser config, images, and logs.

**With React + Supabase Auth:** Apply [`20261223105652_customer_profiles.sql`](supabase/migrations/20261223105652_customer_profiles.sql), set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` in `.env`, then:

```powershell
npm ci --prefix web && npm run typecheck --prefix web && npm run build --prefix web
uv run --locked uvicorn twiggy_genie.app:app --env-file .env
```

**LLM config (`.env`):** Set `LLM_API_KEY`, `LLM_BASE_URL` (OpenAI-compatible endpoint), and `LLM_MODEL` (for Gemini, Azure OpenAI, or any OpenAI-compatible provider). Automatic SDK retries are disabled (`max_retries=0`) to avoid uncounted requests and unexpected billing; every request sent to the provider counts against `TWIGGY_CHAT_MODEL_REQUEST_LIMIT`.

## Evaluator access (no login needed)

Issue an isolated bearer token with `POST /api/eval/token` (each call creates a fresh customer and cart):

```powershell
$profile = @{ diet = 'veg'; allergens = @('peanut'); city = 'Pune'; budget = 500 }
$token = (Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/api/eval/token' `
    -ContentType 'application/json' -Body ($profile | ConvertTo-Json)).token
```

Connect via Streamable HTTP to `/mcp` with `Authorization: Bearer <token>`. Supported cities: `Bengaluru` (Cubbon Park), `Mumbai` (Gateway of India), `Delhi` (India Gate), `Hyderabad` (Charminar), `Chennai` (Marina Beach), `Pune` (Shaniwar Wada). Supported diets: `veg`, `jain`, `eggetarian`, `nonveg`. Signed-in React users can also copy their session token from the header.

## Tools & API

| Action | MCP tool | HTTP API |
| --- | --- | --- |
| Search eligible dishes | `search_restaurants` | `GET /api/restaurants` |
| Read restaurant menu | `get_menu` | `GET /api/restaurants/{id}/menu` |
| View cart | `view_cart` | `GET /api/cart` |
| Add dish | `add_to_cart` | `POST /api/cart/items` |
| Update / remove / replace dish | `update_cart` | `PATCH /api/cart/items` |
| Preview order (5-min expiry) | `preview_order` | `POST /api/orders/preview` |
| Place order (2nd approval > ₹2,000) | `place_order` | `POST /api/orders` |
| List / track order | `track_order` | `GET /api/orders` · `GET /api/orders/{id}` |
| Cancel order (< 60 s cutoff) | `cancel_order` | `POST /api/orders/{id}/cancel` |

Rules enforced in server code: single-restaurant cart, city/open/diet/allergen checks, saved default budget vs. optional hard cap (`PATCH /api/checkout/settings`), straight-line ETA (20 km/h + prep), order lifecycle (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, or `CANCELLED`), and single-use preview-bound confirmation IDs.

## Evaluations & results

Full tables and run notes live in [results/README.md](results/README.md) and [results/NOTES.md](results/NOTES.md).

- **35-intent baselines (Azure OpenAI `gpt-5.4-mini`):** [`baseline`](results/2026-12-26_1932_intent-eval_35_baseline.json) (2.26 mean tools, 2,634 ms, 0 safety violations) and [`after25`](results/2026-12-26_2024_intent-eval_35_after25.json) (3.20 mean tools, 2,853 ms, 0 safety violations, 0 fails).
- **Failure → fix → rerun:** Clef `classify_turn` over-blocked high-value orders 117–120 → narrowed in `twiggy_genie/clef.py` → `ab-clef-narrowed-8` passed 4/4 on 117–120.
- **Historical Round 3 (Gemini `gemini-3.5-flash-lite` free tier):** [`initial`](results/2026-12-23_1347_experiment_10_round3.json) (7/10, 0 safety violations) → [`rerun`](results/2026-12-23_1356_experiment_10_round3-rerun.json) (10/10, demo pass, 0 safety violations).
- **Costs:** Per-run costs in `results/*.json` remain `null` (not reported by the API or attributable to individual runs). Azure Cost Management (`ActualCost`, 1–28 Dec 2026, queried 28 Dec) shows **₹63.01 INR** total on the subscription (`Azure for Students`): **₹63.01** (`50.24` input + `12.47` output + `0.30` cached input) on the shared Foundry Models resource `ai_test/dayglance` (`gpt-5.4-mini`, Dec 20–28), **<₹0.01** (`₹0.00008`) on `rg-twiggy-genie` Storage, and **₹0.00** billed so far on Log Analytics, Bandwidth, and Container Apps (`orderproof-mcp`). Gemini Round 3 used the free tier. Note: recent usage may lag in Cost Management, and `dayglance` spend is resource-level (not split per eval run).

Dry-run the harness locally (zero model calls):

```powershell
uv run --locked python -m twiggy_genie.intent_eval --dry-run --output data/intent-eval-dry-run.json
```

See [docs/demo.md](docs/demo.md) for the Pune walkthrough and live experiment steps.

## AI usage log

- **Runtime models:** Gemini (`gemini-3.5-flash-lite`, free tier) for early Round 3 runs; Azure OpenAI (`gpt-5.4-mini` on `ai_test/dayglance`) for current 35-intent baselines and Clef A/B evals. Azure Cost Management (`ActualCost`, 1–28 Dec 2026) shows **₹63.01 INR** billed on `dayglance` and **<₹0.01** on `rg-twiggy-genie` Storage (`₹0.00` billed so far on Container Apps); per-run costs in `results/*.json` remain `null`.
- **Coding assistants:** Antigravity / AI coding assistants were used for code, tests, eval harnesses, and docs; behavior was verified against `pytest`, Langfuse traces, and real MCP/HTTP clients.

## Hosted deployment

- Hosted on Azure Container Apps (`orderproof-mcp`) and kept accessible through **31 January**.
- Scales to zero when idle, so the first request may have a short cold-start delay. See [docs/operations.md](docs/operations.md) for the runbook.

## Attestation

Built for the India AI Open Round 2 submission after 21 Dec, 12 AM IST. All metrics and safety counts in [results/README.md](results/README.md) reflect actual observed outputs without fabrication, and git history has been checked for secrets.

## Verify

```powershell
uv run --locked python -m pytest
```
