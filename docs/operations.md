# Hosted operations & availability

Internal runbook for keeping the public deployment accessible through 31 January.

- **Azure Container Apps:** `orderproof-mcp` (`rg-twiggy-genie`), image `ghcr.io/vishnuj-n/orderproof-mcp:latest`, read-only Azure Files mount at `/app/data/twiggy_genie_v1`.
- **Scale-to-zero:** `minReplicas: 0`, `maxReplicas: 1`, `cooldownPeriod: 300s`. First request after idle wakes the replica cleanly (short cold-start delay).
- **Cost & quota:** Keep `TWIGGY_CHAT_MODEL_REQUEST_LIMIT=0` unless live model spend is approved. Direct `/mcp` and `/api/*` calls use zero model quota.
- **Supabase Free pause risk:** Free-tier projects can pause after 7 days of inactivity; unpause from the Supabase dashboard if needed.
- **Twice-weekly check through 31 January:**
  1. `GET /` returns `200`.
  2. `POST /mcp` without bearer returns `401` with no redirect.
  3. Issue a token via `POST /api/eval/token` and call `get_menu` for `R023` over `/mcp`.
  4. Verify the Supabase project is active.
