# Decisions

| Area | Decision | Why |
|---|---|---|
| CRM use case | University research CRM for partner organisations, contacts and funding opportunities | The users are researchers and research staff, not sales users. |
| Data | Local SQL stores for CRM and documents, not a live Graph or CRM connector | The original client data is confidential. The local stores keep the same permission contract and run offline. |
| Database | SQLAlchemy with SQLite by default and PostgreSQL by URL | SQLite keeps local setup simple. PostgreSQL allows shared workers. |
| Migrations | Packaged Alembic migrations and an explicit migrate step | Production should not create or change tables by accident. |
| Auth | OIDC and JWKS in production, dev HMAC outside production | The service needs a real identity provider without a shipped secret. |
| Authority | Roles and groups come from the database, not token claims | A stale token must not keep access after a role change. |
| Data rule | Ownership for the CRM and ACL entries for documents | The rules match the research office model. |
| Hidden records | Return `not_found` for hidden and missing records | This avoids using errors to discover records. |
| Writes | The model proposes a funding stage change. The user confirms it | The model must not change funding data on its own. |
| Agent loop | Explicit loop, no agent framework | The code stays easy to inspect and trace. |
| Model access | One OpenAI-compatible adapter. Scripted provider for tests and demo | Local and hosted models work with the same code. Tests stay offline. |
| Limits | Timeouts, bounded retries, budgets, input checks and a run deadline | A slow or looping model must not run without a limit. |
| Tracing | Runs, spans and audit in the SQL database with redaction and retention | The data is queryable and does not leak raw document content. |
| API surface | HTTP API and CLI. No browser UI | Low-code callers and the CLI cover the current users. A UI needs a browser login flow. |
| Dependencies | Free and local options only for the checked build | The project must run without a paid API key. |
| Tests | Local subprocess servers, a local fake model endpoint and a local JWKS server | Tests cover real HTTP, MCP and JWT paths without cloud accounts. |
