# Twiggy Genie build plan

## Fixed decisions

Use one Python FastAPI application, the official Python MCP SDK, Pydantic, Supabase email/password authentication and PostgreSQL. Skip Google OAuth. Keep one restaurant per cart. Follow the [nine-tool contract and ten scenarios](round-3-proposal.md) and the [agreed demo](demo.md). Try Gemini 3.1 Flash-Lite on the free tier. No spending or use of purchased or promotional credits is authorized. Ask before enabling anything that can incur a charge.

Plan for four focused hours each day, with six as the ceiling. Preserve 27 December IST for submission. If time shrinks, drop Jev, additional providers and visual polish first. Keep the required simulator, streaming chat, tool trace, visible cart, Hinglish demo and at least 25 end-to-end sample evaluations.

## Delivery decisions

- Serve the built React application from FastAPI. Use React with JavaScript and Vite for the chat, cart and checks. Stream sanitized tool events to the page. Python owns ordering decisions and state.
- Run locally with uv and Uvicorn. Test the same app in one Linux Docker image for deployment. Keep persistent state in PostgreSQL. Keep API keys, credentials, local environment files and raw traces out of the image and public repository.
- Start with [Azure App Service Linux F1](https://learn.microsoft.com/en-us/azure/app-service/quickstart-custom-container) if available for the account and region. Use a public image containing only reviewed public files. Verify cold start, the exact /mcp path, streaming, same-account edits and incognito login before submission. Do not accept a paid default or provision a paid registry, monitoring workspace or automatic upgrade.
- The F1 [quota rules](https://learn.microsoft.com/en-us/azure/app-service/web-sites-monitor) can stop the app until reset. [Supabase Free](https://supabase.com/pricing) can pause after a week of inactivity. Plan a meaningful end-to-end availability check twice weekly through 31 January, including login, a database read and a direct MCP tool call. No monitoring is scheduled yet. Evaluate recovery if the project pauses.
- Use [Google AI Studio](https://aistudio.google.com/rate-limit) to verify the actual free project limits. Measure calls per conversation before running the full suite. Bound model requests per turn and per user, limit output tokens, and keep aggregate daily allowance for judging. Serialize cart writes. Return a clear retry message on rate limiting, preserving the cart and never retrying checkout automatically.
- Direct calls to the nine MCP tools and normal commerce requests use zero hosted model calls. Keep those usable when the chat quota runs out. Record quota failures in evaluations. Never silently replace the model or simulate a successful chat. Keep OpenRouter and Azure inference disabled by default.
- An [Azure budget](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/tutorial-acm-create-budgets) triggers alerts and cannot guarantee a $1 cutoff. [Container Apps Consumption](https://azure.microsoft.com/en-us/pricing/details/container-apps/) is a possible alternative only with separate approval for metered usage.

## Execution order

| IST | Target | Evidence to save |
| --- | --- | --- |
| 22 Dec, first 60–90 min | Review public files and dataset redistribution, initialize Git, configure Python and tests, expose the eval token route and one real MCP tool. Verify free model access separately. | Two fresh identities, authenticated menu read, rejected missing token, first local commit. Create the public repository once authorized. |
| 23 Dec, 4–6 h | Finish the two experiment blocks. Test the Pune flow, checkout transaction, user isolation and model handling of edits. | Ten recorded outcomes, zero safety violations and at least eight successes. Keep actual failures. |
| 24 Dec, 4–6 h | Complete remaining tools, filters, ETA, simulator, login, full import and hosted smoke test. Start the required evaluation harness from the experiment. | All nine tools discoverable remotely, one order tracked and one cancelled. Record actual quota consumption. |
| 25 Dec, 4–6 h | Build the single page, streaming chat, checks, preview and Hinglish recovery. Start 25+ official evaluations early enough for quota resets. | Incognito rehearsal, complete tool traces with credentials redacted, first results. |
| 26 Dec, 4–6 h | Resolve failures, run final evaluations, verify redeployment, write README and ARCHITECTURE. Freeze features that evening. | Report task success, constraint violations, average tool calls, latency and cost. Preserve a real before/after example. |
| 27 Dec | Rehearse, verify the live links after idle, check repository history and secrets, finish the AI usage log, three-line description and attestation. | Submit before 11:59 PM IST. Confirm an availability plan through 31 January. |

If the first session is short, finish the real authenticated menu read and commit it. Continue checkout before UI work. Keep meaningful commits across five days. Track delivery under [the parent issue](https://github.com/Vishnuj-n/orderproof-mcp/issues/1).
