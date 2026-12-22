# Twiggy Genie

Twiggy Genie serves the organizer's restaurant menus and supports cart edits over authenticated MCP and HTTP.

## Run locally

Install [uv](https://docs.astral.sh/uv/) and Python 3.12–3.14. From the repository root, extract the organizer's `twiggy_genie_v1` dataset into `data/twiggy_genie_v1/` so it contains `restaurants.json` and `dishes.json`. Set `TWIGGY_CATALOG_DIR` if the JSON files are elsewhere.

```powershell
uv sync --locked
uv run --locked uvicorn twiggy_genie.app:app
```

The local service needs no model API key or web login. Evaluation profiles, tokens, carts, and orders are stored in memory for the life of the server process.

## Configure the model client

Copy `.env.example` to `.env` if you do not already have one. Set `GEMINI_API_KEY` in `.env` to use Gemini. Gemini is the default when `LLM_PROVIDER` is unset, and `GEMINI_MODEL` can override the SDK setup's default model. To switch to Azure OpenAI, set `LLM_PROVIDER=azure` and fill in `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_BASE_URL` ending in `/openai/v1/`, and `AZURE_OPENAI_DEPLOYMENT` with your deployment name.

`twiggy_genie.llm.create_model_client()` returns the async OpenAI SDK client and its model or deployment name for Chat Completions. Environment variables override `.env`. The factory reads settings when called, and client construction makes no model request. The MVP menu service starts independently of the model client.

## Read a menu over MCP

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

## Edit a cart

Use the same bearer token on either interface to work with the same cart.

| Action | MCP tool | Commerce API |
| --- | --- | --- |
| Read the cart | `view_cart` | `GET /api/cart` |
| Add a dish or increase its quantity | `add_to_cart` | `POST /api/cart/items` |
| Set a quantity, remove a dish, or replace it | `update_cart` | `PATCH /api/cart/items` |

Pass `dish_id` and an optional positive integer `quantity` when adding. The quantity defaults to one. For example, add `{"dish_id":"D0562"}`, then edit with `{"dish_id":"D0562","quantity":2}` to get a ₹200 subtotal before fees. Set `quantity` to zero to remove a dish. To replace a dish, include `replacement_dish_id` and the positive quantity to add of that replacement.

Cart edits enforce catalog dietary restrictions, open status, and the default budget against the subtotal. A nonempty cart lists the completed checks in `passed_checks`. Refused edits preserve the cart and its revision. A cart holds dishes from one restaurant. Review the existing items and remove them before adding from a different restaurant.

## Preview and place an order

Use the same evaluation bearer for the cart, preview, and placement.

| Action | MCP tool | Commerce API |
| --- | --- | --- |
| Preview the current cart | `preview_order` | `POST /api/orders/preview` with no body |
| Place the reviewed order | `place_order` | `POST /api/orders` |
| List your placed orders | | `GET /api/orders` |

Review the items, quantities, destination, and total in the preview's `summary`. The simulation uses zero delivery fees. Submit only `confirmation_id` to place the reviewed order. If you edit the cart or change the destination, request a fresh preview. Each confirmation expires after five minutes and can be used once. MCP placement refusals include a structured `code` and `message`.

An order above ₹2,000 returns `result.kind` set to `additional_approval_required`. Review the summary again and submit the new confirmation ID after the second approval. A successful placement returns `result.kind` set to `placed` and clears the cart. Direct clients can verify that the approval sequence was followed. The service cannot verify who gave the approval.

Use `PATCH /api/checkout/settings` to update `destination` or set an `order_limit` in whole rupees. Send `{"order_limit":null}` to clear the explicit cap. The default budget still applies.

## Verify

```powershell
uv run --locked python -m pytest
```

The tests start a loopback server and use the official Python MCP client over Streamable HTTP. They cover credentials, the Pune menu, cart isolation, dietary and budget checks, shared cart edits, and checkout confirmations.
