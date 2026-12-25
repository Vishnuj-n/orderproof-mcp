# Coding standards

Apply these standards to changed code during review. Cite the relevant rule and the behavior affected by the diff. Use the [project glossary](GLOSSARY.md) for names.

## FastAPI and MCP

- Keep handlers focused on authentication, input validation, and response mapping. Put cart mutations and ordering decisions in the shared commerce code used by both transports. Follow [ADR 0002](docs/adr/0002-share-commerce-rules-across-clients.md).
- Resolve the customer from verified credentials. Read prices, cart state, and checkout details from server-owned records before accepting a write.
- Use Pydantic models at public boundaries. Keep response fields and machine-readable refusal codes consistent across callers so clients can act on them directly.
- Keep blocking I/O and synchronous lock acquisition off the event loop. Keep a write's validation and state change within the same transaction or critical section when requests can race.
- Persist exact base `EvaluationProfile` instances for `Order preview` confirmations (stripping subclass fields such as `SavedProfile.user_id`) so round-trip equality checks hold.

## React

- Keep drafts and other UI state in the closest component that needs them. Derive display values during render. Use server responses as the source of truth for carts, prices, checks, and orders.
- Start cart edits and checkout from explicit user actions. Use effects to synchronize external resources, such as chat streams, and clean up subscriptions or pending work when the component or request changes.
- Keep request and response handling near the feature it serves. Show pending and refused actions there, preserve usable state on refusal, and reconcile with the cart or order returned by the server.

## Verification

- For changes to shared commerce behavior, verify through the affected HTTP or MCP entry points. Check the resulting cart or order after refusals and retries, as well as the successful response.
