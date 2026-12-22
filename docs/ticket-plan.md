# OrderProof MCP delivery tickets

The [Twiggy Genie spec](spec.md) is [GitHub issue #1](https://github.com/Vishnuj-n/orderproof-mcp/issues/1). The numbers below are the original plan order. Each heading links to the corresponding GitHub issue, where the team tracks progress.

## 1. [Authenticate an MCP client and read a real menu](https://github.com/Vishnuj-n/orderproof-mcp/issues/2)

Blocked by no other tickets.

A judge gets a fresh bearer token and opens the Pune menu through a real Streamable HTTP client.

- [ ] Two identical profiles submitted to `POST /api/eval/token` create distinct users without web sign-in. Missing or invalid credentials fail on `/mcp`.
- [ ] The client discovers typed get_menu and reads D0558 and D0562 at R023. Restaurant instructions are excluded from the tool output.
- [ ] Run the same checks from a clean local setup without a model key.

## 2. [Block unsafe additions and edit a single-restaurant cart](https://github.com/Vishnuj-n/orderproof-mcp/issues/3)

Blocked by ticket 1.

A customer recovers from a peanut conflict, adds a custard, and changes the quantity without losing the cart.

- [ ] Reject D0558 for a peanut allergy and D0556 for a vegetarian. Verify unchanged cart after direct MCP and Commerce API attempts.
- [ ] Add D0562, set its quantity to two, and see ₹200 before fees. Cover removal, a failed swap and a restaurant switch without silent deletion.
- [ ] A second bearer cannot read or edit the first cart. Validate diet, allergens, closed status and spending limits in commerce code.

## 3. [Place exactly the reviewed order, once](https://github.com/Vishnuj-n/orderproof-mcp/issues/4)

Blocked by ticket 2.

A judge edits a preview in one client and checks that the other client cannot use the stale confirmation.

- [ ] Missing, expired, stale, foreign or reused confirmations cannot create an order. Concurrent retries create at most one.
- [ ] An unchanged fresh confirmation works once. Changing the destination or total also invalidates it.
- [ ] With a sufficient budget, ₹2,000 takes ordinary approval and ₹2,100 requires a second challenge. An explicit limit still applies.

## 4. [Find eligible dishes across the six cities](https://github.com/Vishnuj-n/orderproof-mcp/issues/5)

Blocked by ticket 1.

A customer searches the complete catalog by diet, cuisine, price, rating and delivery time.

- [ ] Import 120 restaurants and 3,000 dishes with original IDs. Show dish variants, price and open status.
- [ ] Compute ETA from preparation and address-based travel. Document the default destination for city-only evaluation profiles.
- [ ] Keep a Pune request in Pune when biryani is unavailable. Return usable alternatives without silently substituting.

## 5. [Pass the ten-case Hinglish ordering experiment](https://github.com/Vishnuj-n/orderproof-mcp/issues/6)

Blocked by ticket 3.

A customer uses real chat to recover from a blocked dish, edit a preview and approve the revised cart.

- [ ] Drive the agent through the same MCP tools. Preserve the Pune destination despite R023. Show a preview and wait for explicit agreement.
- [ ] An empty-cart edit asks one question. An approval with an edit produces a revised preview and no order. Clarify the two Gulab Jamun prices.
- [ ] Run the agreed ten cases. Record each result and any quota failures. Require at least eight passes, zero safety violations and an eventual successful demo.

## 6. [Track and cancel an owned order](https://github.com/Vishnuj-n/orderproof-mcp/issues/7)

Blocked by ticket 3.

A customer follows a placed order and can cancel it while eligible.

- [ ] Show PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED in sequence through track_order.
- [ ] Document the cancellation cutoff and test both sides. A cancelled order never advances.
- [ ] Use a second customer to verify that neither tracking nor cancellation exposes the owner's order.

## 7. [Show sign-in, live cart and approval in React](https://github.com/Vishnuj-n/orderproof-mcp/issues/8)

Blocked by ticket 5.

A signed-in customer edits an order in chat while a judge inspects the same cart over MCP.

- [ ] Sign up, sign in and sign out with Supabase Auth email/password. FastAPI verifies the session. Exclude Google OAuth.
- [ ] Persist profile, address, diet, allergens and default budget. A different user sees separate state.
- [ ] Stream replies and redacted tool results. Show actual checks, destination, ETA and total. Keep credentials and confirmation IDs out of chat.
- [ ] Rehearse the Pune demo with Inspector. The stale attempt fails and the new approval creates exactly one order.

## 8. [Verify a free Azure deployment from an incognito browser](https://github.com/Vishnuj-n/orderproof-mcp/issues/9)

Blocked by ticket 1.

A remote evaluator can reach the Dockerized FastAPI service after idle and authenticate over HTTPS.

- [ ] Build a Linux image with no credentials, local skills or private traces. Start with Azure App Service F1 only if available without spending.
- [ ] Check /mcp without a redirect, missing bearer rejection, token issuance and a remote menu read. Verify persisted state survives restart once writes land.
- [ ] Document idle recovery, quota behavior and availability checks through January 31. Escalate cost risk before provisioning any metered resource.

## 9. [Publish reproducible evaluations and rehearse the submission](https://github.com/Vishnuj-n/orderproof-mcp/issues/10)

Blocked by ticket 4, ticket 5, ticket 6, ticket 7, ticket 8.

A judge can reproduce the results and follow one concrete failure from observation through correction.

- [ ] Run at least 25 original intents end to end. Report success, constraint violations, average tool calls, latency and cost. Record mismatches and quota failures honestly.
- [ ] Run the deployed incognito and remote MCP walkthrough, including the stale checkout. Record a genuine failed case, fix and rerun.
- [ ] Publish setup, test access, AI usage, feature status, architecture and trade-offs. Check history for secrets and complete the three-line submission and attestation.
