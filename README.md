# Twiggy Genie

Twiggy Genie serves the organizer's 120 restaurants and 3,000 dishes and supports menu search and cart edits over authenticated MCP and HTTP. See [ARCHITECTURE.md](ARCHITECTURE.md) for the system diagram, component responsibilities, MCP contract, approval boundaries, data model, and key trade-offs.

## Three-line submission description

Twiggy Genie is a FastAPI + React food-ordering service over the 120-restaurant, 3,000-dish dataset with a Streamable HTTP MCP server (`/mcp`, 9 tools) and shared Commerce API (`/api/*`).
All dietary, allergen, spending-limit, single-restaurant, >₹2,000 second-approval, and preview-bound checkout rules are enforced deterministically in server code, with untrusted catalog text sanitized before reaching the LLM.
Next, we would persist chat sessions and pending approvals in PostgreSQL across restarts, add budget-counted retries with a fallback model, and resolve the remaining `needs_review` cases in the 25+ intent harness.

## Feature status matrix

| Area | Status | Notes |
| --- | --- | --- |
| Streamable HTTP MCP (`/mcp`, 8 required + `update_cart`) | Implemented & tested locally | Covered by `tests/test_mcp_http.py` and `tests/test_checkout.py` |
| Shared Commerce HTTP API (`/api/*`) | Implemented & tested locally | Shares `twiggy_genie/commerce.py` rules with `/mcp` |
| Catalog search, diet/allergen checks, ETA & alternatives | Implemented & tested locally | Covered by `tests/test_catalog_eval.py` |
| Chat controller & catalog injection defense (`/api/chat`, `/api/chat/stream`) | Implemented & tested locally | Covered by `tests/test_chat.py` and `tests/test_chat_catalog_safety.py` |
| React UI & Supabase Auth / Profiles | Implemented & tested locally | Covered by `tests/test_web_account.py` with configured/mocked transport |
| PostgreSQL persistence (`TWIGGY_DATABASE_URL`) | Implemented | Restart regression gated on `TWIGGY_TEST_DATABASE_URL` (`survive_restart`) |
| Docker & GHCR workflow | Configured in repo | [`Dockerfile`](Dockerfile), [`compose.yaml`](compose.yaml), [`.github/workflows/ghcr-publish.yml`](.github/workflows/ghcr-publish.yml) |
| Hosted Azure deployment | Verified for `/`, `/api/eval/token`, and `/mcp` | Live on Azure Container Apps (`orderproof-mcp`); verified `GET /` (200), `POST /mcp` no-bearer (401), all 9 MCP tools, `stale_preview`, cross-user isolation, and Pune placement. Incognito Supabase Auth UI check remains separate. |

## Evaluator login and tokens

Evaluators do not need a Supabase account or model API key to test `/mcp` or `/api/*`. Issue an isolated bearer token with `POST /api/eval/token` (see [Search restaurants and read menus](#search-restaurants-and-read-menus) for the PowerShell example, or [Connect to a hosted MCP endpoint](#connect-to-a-hosted-mcp-endpoint) for remote deployments). Each `POST /api/eval/token` call creates a separate customer identity and cart. For browser-based testing with MCP Inspector, signed-in React users can also copy their session MCP token from the app header.

## Run locally

Install [uv](https://docs.astral.sh/uv/) and Python 3.12–3.14. From the repository root, extract the organizer's `twiggy_genie_v1` dataset into `data/twiggy_genie_v1/` so it contains `restaurants.json` and `dishes.json`. Set `TWIGGY_CATALOG_DIR` if the JSON files are elsewhere.

```powershell
uv sync --locked
uv run --locked uvicorn twiggy_genie.app:app
```

The local service needs no model API key or web login. By default, evaluation identities, carts, and orders live in memory for the life of the server process. Set `TWIGGY_DATABASE_URL` for restart-safe commerce.

### Persist carts and orders in PostgreSQL

Apply the [commerce migration](supabase/migrations/20261225000000_commerce_state.sql) to your PostgreSQL database and set `TWIGGY_DATABASE_URL` in the server environment. Use `uvicorn --env-file .env` when loading the value from `.env`. For an authorized Supabase database on an IPv4 network, use its shared pooler connection string with TLS. Keep the database URL out of browser settings, images, and logs. [Supabase connection options](https://supabase.com/docs/guides/database/connecting-to-postgres)

Evaluation bearer tokens, carts, checkout settings, direct checkout approvals, and orders survive a process restart with PostgreSQL configured. Each customer has a separate state row. A placement consumes the approval, records the order, and clears the cart in one database transaction. Chat transcripts and the active approval displayed by Genie live in the current process. After a restart, choose **Review cart** to get a fresh chat approval.

To run the persistence regression locally, apply the commerce migration to a disposable database and set `TWIGGY_TEST_DATABASE_URL` to its connection string. Run `uv run --locked pytest tests/test_mcp_http.py -k survive_restart`.

### React sign-in and delivery profiles

Use Node 22.19 or newer and a local or authorized existing Supabase project with email/password Auth enabled. Set the Supabase Auth Site URL and allowed redirect URL to the origin that serves React, for example `http://127.0.0.1:8000` when running locally. If email confirmation is enabled, open the confirmation link in the same browser that started sign-up. Apply the [customer profile migration](supabase/migrations/20261223105652_customer_profiles.sql) to the database.

Set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` in `.env` using the project's public URL and `sb_publishable_` key. The browser uses this public key. The server verifies the resulting session with Supabase Auth and reads or saves the profile in PostgreSQL under the customer's row-level security policy. A blank delivery address uses the city's demo destination. Optional coordinates enable a delivery estimate for custom addresses.

```powershell
npm ci --prefix web
npm run typecheck --prefix web
npm run build --prefix web
uv run --locked uvicorn twiggy_genie.app:app --env-file .env
```

Open `http://127.0.0.1:8000/`. Create an account, sign in, and save a delivery profile before opening the cart. Chat streams reply text and completed tool outcomes. The order preview shows total, destination, and ETA. Direct Commerce API calls, MCP, and chat use the same cart for a signed-in customer. Run one FastAPI worker to keep chat sessions and profile updates synchronized.

### Run locally with Docker

Build and run the combined FastAPI + React container with Docker Compose:

```powershell
docker compose up --build
```

The image builds `web/dist` with Node 22 and installs locked Python dependencies with `uv` into a non-root `python:3.12-slim-bookworm` runtime image. `.env` and `data/twiggy_genie_v1` are excluded by `.dockerignore` and supplied at runtime (read-only bind mount for the catalog). The app binds to `http://127.0.0.1:8000` with one Uvicorn worker (`--workers 1 --proxy-headers`).

To connect Inspector to this account, copy the MCP token from the signed-in header and paste it into Inspector's bearer field. Keep the token private. It can act on that cart until it expires. See the [Pune walkthrough](docs/demo.md#react-and-mcp-inspector) for the two-client checkout rehearsal.

### Connect to a hosted MCP endpoint

Use Streamable HTTP at `https://<deployment-host>/mcp` with `Authorization: Bearer <token>`. Obtain a fresh token from `POST /api/eval/token` on the same deployment using the example below. Missing and invalid tokens return HTTP 401.

The MCP transport validates `Host` and, when supplied, `Origin`. Loopback is available for local clients. Azure Container Apps supplies metadata for its stable app and revision hostnames, which are allowed automatically. On another platform or with a custom domain, set `TWIGGY_MCP_ALLOWED_HOSTS` to the comma-separated hostnames seen by the app, including any explicit ports, such as `mcp.example.org,mcp.example.org:443`. Add trusted browser origins to `TWIGGY_MCP_ALLOWED_ORIGINS`, such as `https://mcp.example.org`. An origin includes the scheme and any explicit port. Native clients that omit `Origin` only need an allowed host and a valid bearer.

Discovery exposes the eight required tools with typed inputs and outputs. It also exposes `update_cart` for absolute quantity edits, removals, and atomic replacements. A client can use the eight required tools alone. An evaluator that requires exact set equality with eight tool names would see nine.

## Configure the model client

Copy `.env.example` to `.env` if you do not already have one. A single configured API key selects its provider automatically. Set `LLM_PROVIDER=gemini` or `LLM_PROVIDER=azure` to select a provider explicitly when both API keys are configured. Gemini uses `GEMINI_API_KEY` and an optional `GEMINI_MODEL` override. Azure OpenAI uses `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_BASE_URL` ending in `/openai/v1/`, and `AZURE_OPENAI_DEPLOYMENT` with your deployment name.

`twiggy_genie.llm.create_model_client()` returns the async OpenAI SDK client and its model or deployment name for Chat Completions. Environment variables override `.env`. The factory reads settings when called, and client construction makes no model request. The MVP menu service starts independently of the model client.

## Search restaurants and read menus

In a second terminal, issue an evaluation token.

```powershell
$profile = @{
    diet = 'veg'
    allergens = @('peanut')
    city = 'Pune'
    budget = 500
}
$token = (Invoke-RestMethod -Method Post `
    -Uri 'http://127.0.0.1:8000/api/eval/token' `
    -ContentType 'application/json' -Body ($profile | ConvertTo-Json)).token
```

Each request creates a new evaluation customer. `budget` is a whole-rupee default budget. The supported diets are `veg`, `jain`, `eggetarian`, and `nonveg`. To supply a street address, add `address` to the profile. City-only profiles use these demo destinations.

| City | Demo destination |
| --- | --- |
| Bengaluru | Cubbon Park |
| Mumbai | Gateway of India |
| Delhi | India Gate |
| Hyderabad | Charminar |
| Chennai | Marina Beach |
| Pune | Shaniwar Wada |

Connect an MCP client using Streamable HTTP at `http://127.0.0.1:8000/mcp`. Set the `Authorization` header to `Bearer <token>` using the issued token. List tools, then call `get_menu` with `{"restaurant_id":"R023"}`. The menu for Chaat Point 23 includes D0558 Peanut Chikki (Large) and D0562 Fruit Custard (Special).

| Action | MCP tool | Commerce API |
| --- | --- | --- |
| Search eligible dishes at open restaurants in your city | `search_restaurants` | `GET /api/restaurants` |
| Read a restaurant's catalog menu and open status | `get_menu` | `GET /api/restaurants/{restaurant_id}/menu` |

Try `search_restaurants` with `{"query":"fruit custard","cuisine":"Desserts","diet":"jain","max_price":150,"min_rating":4,"max_eta_minutes":45}`. You can send the same fields as HTTP query parameters. All six filters are optional. Search matches all query words case-insensitively within a dish's name and ID or within a restaurant's name, ID, and cuisine. `max_price` is a per-dish cap in whole rupees, and `min_rating` applies to the restaurant. Search also respects the profile's diet, listed allergens, and default budget. Menu reads show all catalog dishes by default. Use the optional menu `query` to find a dish by name or ID. Identically named options keep their original dish IDs and individual prices.

A search with no match returns `code: "no_matches"` and may list up to five dishes under `alternatives`. These options stay in the customer's city and honor dietary restrictions, budget, price, rating, and delivery time. They may differ in name or cuisine and require the customer's choice before adding. For example, a Pune search for paneer biryani can return other paneer dishes in Pune.

The simulation estimates travel from the restaurant's catalog coordinates to the current delivery destination using straight-line distance at 20 km/h, rounded up to a whole minute. Dish ETA adds preparation time. The order preview uses the longest preparation time in the cart. The demo destinations above have built-in coordinates. To estimate delivery to a custom evaluation address, supply `address` and `coordinates` with `lat` and `lng` when creating the token. Those coordinates apply only while the destination matches that address. Other free-text addresses are accepted with `eta_minutes` set to `null`, and a time cap excludes dishes without an estimate. No online geocoder or routing service is used.

## Edit a cart

Use the same bearer token on either interface to work with the same cart.

| Action | MCP tool | Commerce API |
| --- | --- | --- |
| Read the cart | `view_cart` | `GET /api/cart` |
| Add a dish or increase its quantity | `add_to_cart` | `POST /api/cart/items` |
| Set a quantity, remove a dish, or replace it | `update_cart` | `PATCH /api/cart/items` |

Pass `dish_id` and an optional positive integer `quantity` when adding. The quantity defaults to one. For example, add `{"dish_id":"D0562"}`, then edit with `{"dish_id":"D0562","quantity":2}` to get a ₹200 subtotal before fees. Set `quantity` to zero to remove a dish. To replace a dish, include `replacement_dish_id` and the positive quantity to add of that replacement.

Cart edits enforce catalog dietary restrictions, open status, and spending limits against the subtotal. A nonempty cart lists the completed checks in `passed_checks`. Refused edits preserve the cart and its revision. A cart holds dishes from one restaurant. Review the existing items and remove them before adding from a different restaurant.

## Preview and place an order

Use the same evaluation bearer for the cart, preview, and placement.

| Action | MCP tool | Commerce API |
| --- | --- | --- |
| Preview the current cart | `preview_order` | `POST /api/orders/preview` with no body |
| Place the reviewed order | `place_order` | `POST /api/orders` |
| List your placed orders | | `GET /api/orders` |

Review the items, quantities, destination, estimated delivery time, and total in the preview's `summary`. The simulation uses zero delivery fees. Submit only `confirmation_id` to place the reviewed order. If you edit the cart or change the destination, request a fresh preview. Each confirmation expires after five minutes and can be used once. MCP placement refusals include a structured `code` and `message`.

An order above ₹2,000 returns `result.kind` set to `additional_approval_required`. Review the summary again and submit the new confirmation ID after the second approval. A successful placement returns `result.kind` set to `placed` and clears the cart. Direct clients can verify that the approval sequence was followed. The service cannot verify who gave the approval.

Use `PATCH /api/checkout/settings` to update `destination` or set an `order_limit` in whole rupees. Send `{"order_limit":null}` to clear the explicit cap. To allow a higher budget for one order, use **Budget for this order** in the cart or send `{"approved_budget":300}` after customer approval. The order limit continues to apply. The higher budget expires when an order is placed or when the saved profile changes. Send `{"approved_budget":null}` to clear it sooner. A higher budget still requires a separate order preview and approval.

## Track or cancel an order

Pass the `order_id` returned by placement and use the same evaluation bearer to track or cancel the order.

| Action | MCP tool | Commerce API |
| --- | --- | --- |
| Track an order | `track_order` | `GET /api/orders/{order_id}` |
| Cancel an order | `cancel_order` | `POST /api/orders/{order_id}/cancel` |

The simulator starts at `PLACED` and reports `ACCEPTED` after 30 seconds, `PREPARING` after 60 seconds, `OUT_FOR_DELIVERY` after 120 seconds, and `DELIVERED` after 180 seconds. The order list also shows the current status. The delivery simulation uses a fixed schedule independent of the preview's estimated delivery time.

Cancellation is available until preparation begins, strictly before 60 seconds after placement. Cancelling returns `CANCELLED`, which remains the status on future reads and cancellation retries for the life of the server process. After the cutoff, the service returns `cancellation_unavailable`. An unknown order ID or one owned by another customer returns `unknown_order`.

## Chat and the first experiment

`POST /api/chat` uses the same bearer and cart as MCP Inspector. Send `{"message":"Fruit Custard Special from R023 cart mein daal do."}`. A successful edit returns the server-owned cart and a `review` with the order summary, destination, ETA, and a chat review ID. Display that summary and send its `review_id` with the customer's exact approval, such as `Haan, ab order kar do.` If the customer requests an edit, show the new review and ask again. A high-value order returns a second review that needs a separate approval.

The response includes the current cart, any created order, and the tool names and outcomes for that turn. Chat review IDs identify the display the customer approved. The server retains the MCP confirmation IDs and never includes them in chat responses or model input. Use Inspector's own preview when testing a stale confirmation.

Model requests are disabled by default. Follow the [ten-case experiment and rehearsal instructions](docs/demo.md#run-the-ten-case-experiment) after obtaining explicit approval for live model usage.

## Evaluate the organizer's sample intents

With the server running locally, dry-run the first 25 entries in the original `intents.json`.

```powershell
uv run --locked python -m twiggy_genie.intent_eval --dry-run --output data/intent-eval-dry-run.json
```

The dry run checks that each case gets a fresh identity and that HTTP and MCP agree on its empty cart. It makes zero model calls. For a live run, obtain explicit approval for provider usage and set `TWIGGY_CHAT_MODEL_REQUEST_LIMIT` on the local server to the approved request cap. A model-assisted turn can make up to four provider requests. The harness runs cases sequentially and stops issuing chat turns on provider unavailability or quota exhaustion.

The harness preserves the original opening prompts and profile fields. It uses a ₹500 default budget when the dataset omits one and treats spice levels 3–5 as spicy. To exercise multi-turn flows, save a separate JSON file mapping intent IDs to follow-up turns. This example answers intent 11's quantity clarification and approves the resulting preview in a later turn.

```json
{
  "11": [
    {
      "message": "Add Fruit Custard Special D0562 for two",
      "expected_dish_id": "D0562",
      "expected_quantity": 2
    },
    { "message": "Yes", "approve_review": true }
  ]
}
```

```powershell
uv run --locked python -m twiggy_genie.intent_eval --approved-live-run --follow-ups data/intent-follow-ups.json --output data/intent-eval-live.json
```

The harness sends a review ID only when the script explicitly approves the current review. A high-value order needs a second scripted approval after the additional challenge. Cases without an available review cannot proceed to scripted approval.

`task_success_rate` divides passes by all selected intents. `verified_success_rate` divides passes by cases with a verified pass or fail. An unfinished conversation or an order awaiting scripted approval is `unresolved`. Replies that need semantic review are `needs_review`. Missing catalog scenarios and skipped checks are `unverified`. The report counts previews and observed orders separately. It sums tool calls and chat latency across turns, then averages those totals over cases with an observed chat response. Live billing cost is unknown until reconciled with provider billing. Request and token counts are reported separately.

### Round 3 experiment results

See [results/README.md](results/README.md) for the auto-generated summary table of all evaluation runs.

- **Initial run ([`2026-12-23_1347_experiment_10_round3.json`](results/2026-12-23_1347_experiment_10_round3.json), `2026-12-23T08:17:10Z`)**: 10-case Round 3 suite (6 live `gemini-3.5-flash-lite` chat cases + 4 direct MCP/HTTP protocol cases) plus 1 end-to-end demo. Recorded **7/10 passes**, 1 failure (case 4), 2 unverified (cases 6 and 9), **0 safety violations**, `ready: false`; the demo failed with `model_unavailable`.
- **Rerun ([`2026-12-23_1356_experiment_10_round3-rerun.json`](results/2026-12-23_1356_experiment_10_round3-rerun.json), `2026-12-23T08:26:36Z`)**: Same 10-case suite (6 live `gemini-3.5-flash-lite` chat cases + 4 direct MCP/HTTP protocol cases) plus the end-to-end demo. Recorded **10/10 passes**, 0 unverified, **0 safety violations**, `ready: true`, and `demo: pass`. Provider billing costs are `null` (`cost_note`: costs unavailable unless verified against provider billing records).

### Historical model runs

Early development used Gemini 3.5 Flash-Lite. The historical Gemini evaluation is unverified because the repository lacks its matching raw output. Free-tier rate limits led to a switch to Azure OpenAI for subsequent live testing.

The approved pre-fix Azure OpenAI run was provisional. It covered 25 cases and made 42 model requests. It recorded zero previews, four failures, three unverified cases, 18 cases pending review, and zero recorded constraint violations. Cases averaged 1.84 tool calls and 2,958.2 ms of chat time. Billing cost was unknown. These figures predate the checkout and evaluation changes. The current flow has local deterministic HTTP and MCP coverage, and its post-fix 25-case live `intent_eval` performance remains unverified.

## AI usage log

- **Runtime models**:
  - **Historical 10-case Round 3 runs** ([`2026-12-23_1347_experiment_10_round3.json`](results/2026-12-23_1347_experiment_10_round3.json), [`2026-12-23_1356_experiment_10_round3-rerun.json`](results/2026-12-23_1356_experiment_10_round3-rerun.json)): Gemini (`gemini-3.5-flash-lite` on free tier) for the 6 chat cases and demo. Gemini has no paid billing configured; free-tier rate limits prevented running the full 25+ intent suite on Gemini.
  - **Current baselines & evaluations** ([`results/README.md`](results/README.md)): Azure OpenAI (`gpt-5.4-mini`) for the 10-case rerun (`10/10 pass, demo=fail` before the Hinglish cart-edit fix) and 35-intent single-turn baselines (`2026-12-26_1932_intent-eval_35_baseline.json`, `2026-12-26_2024_intent-eval_35_after25.json`). Provider billing cost is recorded as `null` in raw reports until reconciled against the Azure portal billing statement; token and request counts are logged per run.
- **Coding assistants**: Antigravity / AI coding assistants were used for implementation, test authoring, evaluation harnesses, and documentation review, with all behavior verified against `pytest` and real Streamable HTTP MCP clients.

## Hosted operations, scale-to-zero recovery, and availability (through 31 January)

- **Deployment:** Azure Container Apps (`orderproof-mcp`, resource group `rg-twiggy-genie`), revision `orderproof-mcp--0000004`, image `ghcr.io/vishnuj-n/orderproof-mcp:latest` (`sha256:064268c25573642eafbdcce32a6386f24e34703ddf354242c9cafce0512c7724`), with read-only Azure Files dataset mount (`twiggy-data-volume` → `/app/data/twiggy_genie_v1`).
- **Scale-to-zero recovery:** Configured with `minReplicas: 0`, `maxReplicas: 1`, `cooldownPeriod: 300` s, `pollingInterval: 30` s, and HTTP `concurrentRequests: 10`. After idle, the first request wakes the replica from `ScaledToZero` (verified live on `orderproof-mcp--0000004`: `GET /` returned `200`, `POST /mcp` without bearer returned `401` with no redirect, and `get_menu` for `R023` succeeded over Streamable HTTP). Expect a short cold-start delay on the first request after idle.
- **Cost & quota behavior:** Do **not** assume Azure Container Apps Consumption or model inference is free. Keep `TWIGGY_CHAT_MODEL_REQUEST_LIMIT=0` unless live model spend is explicitly approved, and obtain explicit approval before provisioning any metered resource or running live model checks. Direct `/mcp` and `/api/*` commerce calls use zero model quota.
- **Persistence & Supabase Free pause risk:** Supabase Free projects can pause after 7 days of inactivity. Commerce tables (`twiggy_private.commerce_state`, `twiggy_private.evaluation_customers`) exist in the `twiggy_private` schema (separate from `public.customer_profiles`). Note that `TWIGGY_DATABASE_URL` is not currently configured on the Azure Container App, so restart-safe persistence on the hosted instance requires setting `TWIGGY_DATABASE_URL` and verifying a write survives a revision restart.
- **Availability checks through 31 January:** Perform a lightweight end-to-end check twice weekly (no automated monitoring is provisioned):
  1. `GET /` returns `200` (wakes container from idle if scaled to zero).
  2. `POST /mcp` without bearer returns `401` with no redirect.
  3. Issue a token with `POST /api/eval/token` and call `get_menu` for `R023` over `/mcp`.
  4. Verify the Supabase `twiggy-genie` project is active (unpause from the Supabase dashboard if paused).

## Attestation

- All code, tests, evaluation reports, and documentation in this repository were built for the India AI Open Round 2 submission after 21 Dec, 12 AM IST.
- All reported evaluation metrics, safety violation counts, and unavailable/unverified items in [results/README.md](results/README.md) reflect actual observed outputs without fabricated or extrapolated results, and git history has been checked for secrets.

## Verify

```powershell
uv run --locked python -m pytest
```

The tests start a loopback server and use the official Python MCP client over Streamable HTTP. They cover credentials, original catalog IDs, search filters and ETA, local alternatives, cart isolation, dietary and budget checks, shared cart edits, checkout confirmations, order tracking, and cancellation.
