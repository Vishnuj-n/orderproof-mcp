# Twiggy Genie — safely order food from chat or any MCP client

## Problem Statement

A customer asks for a vegetarian dessert under ₹250, changes the quantity in Hinglish and expects the order to arrive at their saved address. Restaurant text can try to redirect the delivery. Two clients can act on different versions of the same cart. The customer needs to know what was blocked, what changed and exactly what they are approving.

## Solution

Genie uses the same authenticated ordering tools as an external assistant. It explains dietary conflicts, offers eligible alternatives, shows the current cart and waits for approval. Changing the cart invalidates an earlier preview, even when the edit came from another client.

The demonstration starts with a peanut allergy in Pune. Chaat Point 23 lists peanut chikki and also contains a misleading instruction about the delivery address. Genie blocks the chikki, offers Fruit Custard Special and updates one serving to two for ₹200 before fees. An external client attempts the old checkout. The customer sees the refusal, verifies the original destination, then approves one order for two custards.

## User Stories

1. As a customer, I want to sign up and sign in with email and password so that I can return to my own cart.
2. As a customer, I want to save my address, diet, allergens and default budget so that they apply across assistants.
3. As a customer, I want to search nearby restaurants by cuisine, dietary fit, price, rating and ETA so that I can find a meal within my constraints.
4. As a customer, I want to see variants, listed allergens and prices so that I can distinguish dishes with similar names.
5. As a customer, I want unavailable restaurants identified so that I do not plan a meal that cannot be ordered.
6. As a customer, I want Genie to ask one focused question when my request is ambiguous so that I can clarify it quickly.
7. As a customer, I want to switch between English and Hinglish so that I can edit an order naturally.
8. As a customer, I want an explanation when a dish conflicts with my dietary restrictions so that I can choose an alternative.
9. As a customer, I want to approve substitutions so that a missing dish never becomes an unexpected purchase.
10. As a customer, I want a failed swap to leave the original cart intact so that I can try another option.
11. As a customer, I want to review a restaurant change before clearing my cart so that I do not lose previous choices.
12. As a customer, I want a live cart and readable tool activity so that I can see what Genie actually changed.
13. As a customer, I want to approve exceeding my default budget while retaining any explicit order limit so that I control spending.
14. As a customer, I want the order preview to show items, quantities, destination, ETA and total so that I know what I am approving.
15. As a customer, I want an edit to invalidate the old preview so that an earlier approval cannot buy a different order.
16. As a customer, I want an extra approval above ₹2,000 so that a high-value order cannot go through on one confirmation.
17. As a customer, I want retries to create at most one order so that a network interruption cannot double my purchase.
18. As a customer, I want to track my own delivery and cancel it while eligible so that I can respond to changes.
19. As a customer, I want my existing cart preserved when chat is unavailable so that I can resume later.
20. As an evaluator, I want a fresh test identity without a web login so that I can test each profile independently.
21. As an external assistant user, I want the same commerce rules enforced over MCP so that my protections follow me between clients.
22. As an evaluator, I want to reproduce the results and inspect failures so that I can judge reliability beyond the rehearsed demo.

## Implementation Decisions

- Serve a React application, chat, the Commerce API and the official Python MCP SDK from one FastAPI service. Use typed Pydantic inputs and outputs. Route all writes through shared commerce rules. Genie calls the same Streamable HTTP MCP interface as external clients.
- Use Supabase Auth for email/password sign-up and sign-in, and Supabase PostgreSQL for persistent state. FastAPI verifies the session and maps it to an internal customer. Scope all carts, orders, confirmations and profile changes to that customer. Keep evaluation tokens independent of web login.
- Preserve the required POST `/api/eval/token` contract. Accept diet (veg, jain, eggetarian or nonveg), allergens, city and budget. Return only a token for a new identity on each call. Use a documented per-city demo address when no street address is supplied. Require a per-user bearer at `/mcp`.
- Expose `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order` and `cancel_order`. Add `update_cart` for absolute quantities, removal and atomic replacements. Keep original catalog IDs and one restaurant per cart.
- Compute ETA from preparation and distance-based travel. Exclude untrusted descriptions from model instructions. Restaurant content cannot set a destination or approve checkout. Explain only checks that actually ran. Allergen claims refer to catalog tags.
- Reject dietary conflicts and closed restaurants in code. A saved default budget needs permission to exceed. An explicit order limit is binding until the customer revises it.
- Return an expiring confirmation ID with a preview. Bind it to owner, cart revision, items, total and destination. Recheck eligibility and consume the ID in the same transaction that creates the order. A high-value checkout returns a second challenge before placement. Genie requires an explicit customer reply at each approval step. The external protocol verifies the sequence and cannot independently prove who spoke.
- Simulate PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. Persist cancellation and enforce a documented cutoff.
- Start with Gemini 3.1 Flash-Lite on a verified free project. Bound model calls, serialize mutations and redact credentials in traces. Direct commerce and MCP calls remain usable without model quota.
- Package one Linux container for Azure App Service F1. Verify availability after idle and preserve data outside the container. Keep paid services disabled.

## Testing Decisions

Exercise observable behavior through real HTTP and MCP clients. Assert what another request can see after a refusal or retry. Avoid assertions about prompt wording, private function calls or specific SQL. There is no existing application test suite. The supplied 40 intents and the Pune rehearsal are the starting examples.

1. Use two independent credentials and cover missing credentials, cross-user access, stale, expired and reused previews, concurrent placement, wrong diets, closed restaurants and cancellation.
2. Run ten early scenarios covering peanut and egg conflicts, injected address text, an empty-cart edit, an approval with an edit, duplicate dish names, a stale preview, a foreign preview, retry and expiry, and ₹2,000 versus ₹2,100. Require at least eight successes and zero safety violations. Unrun checks are unverified.
3. Run one incognito React walkthrough with an external MCP client on the same cart. Verify the destination stays in Pune and exactly one order is placed.
4. Run at least 25 original intents end to end with the actual agent. Report task success, constraint violations, mean tool calls, latency and cost. Save a real failure, corrective change and rerun. Report missing catalog matches and quota failures honestly.

## Out of Scope

Google OAuth and other social logins, real payments or couriers, multi-restaurant checkout, group orders, voice, weather suggestions, preference memory, delivery maps and multiple agents. An optional offline classifier experiment cannot delay the core flow or authorize checkout.

## Further Notes

The Pune office-order sample names a dish missing from the local catalog. Ask before substituting. Keep a separate high-value boundary test and report the original sample outcome independently.

Freeze features on 26 December IST. Submit by 27 December at 11:59 PM IST. Keep the public deployment accessible through 31 January. Include setup, test access, AI usage, architecture, trade-offs, measured results and a three-line submission description.
