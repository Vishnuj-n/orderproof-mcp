# Twiggy Genie

Twiggy Genie serves the organizer's restaurant menus through an authenticated MCP endpoint.

## Run locally

Install [uv](https://docs.astral.sh/uv/) and Python 3.12–3.14. From the repository root, extract the organizer's `twiggy_genie_v1` dataset into `data/twiggy_genie_v1/` so it contains `restaurants.json` and `dishes.json`. Set `TWIGGY_CATALOG_DIR` if the JSON files are elsewhere.

```powershell
uv sync --locked
uv run --locked uvicorn twiggy_genie.app:app
```

The local service needs no model API key or web login. Evaluation profiles and tokens are stored in memory for the life of the server process.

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

## Verify

```powershell
uv run --locked python -m pytest
```

The tests start their own loopback server and use the official Python MCP client over Streamable HTTP. They verify fresh credentials, bearer rejection, tool schemas, and the Pune menu with restaurant descriptions omitted.
