# Operations

## Environment

Copy `.env.example` and set values for your host. Keep secrets out of git.

Production settings:

```bash
ASSISTANT_ENV=production
ASSISTANT_AUTH_MODE=oidc
ASSISTANT_OIDC_JWKS_URL=https://login.microsoftonline.com/<tenant>/discovery/v2.0/keys
ASSISTANT_OIDC_ISSUER=https://login.microsoftonline.com/<tenant>/v2.0
ASSISTANT_OIDC_AUDIENCE=<client-id>
ASSISTANT_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/assistant
ASSISTANT_LLM_PROVIDER=openai
OPENAI_BASE_URL=http://127.0.0.1:11434/v1
OPENAI_API_KEY=ollama
ASSISTANT_MODEL=llama3.1:8b
```

Install the PostgreSQL driver with `pip install -e ".[postgres]"`. Install a live model client with `pip install -e ".[live]"`.

For Entra ID, set `ASSISTANT_OIDC_SUBJECT_CLAIM=oid`. Map that value to `users.external_id`.

## First run

```bash
python -m enterprise_assistant.cli migrate
python -m enterprise_assistant.cli groups create --id research --name Research
python -m enterprise_assistant.cli users create --id u_admin --external-id <oid> \
  --name "Admin" --email admin@example.test --roles admin
python -m enterprise_assistant.cli users create --id u_alice --external-id <oid> \
  --name "Alice Martin" --email alice@example.test --roles researcher
python -m enterprise_assistant.cli groups add-member --group research --user u_alice
python -m enterprise_assistant.server
```

Production does not create tables or seed data on start. Run `migrate` first. Use `seed` only for a staging demo.

## Checks

- `GET /healthz` returns process liveness.
- `GET /readyz` checks the database and the required tables.
- `GET /metrics` returns Prometheus text. These are gauges of retained rows.
- Request logs include a request id. A chat run also logs its trace id.
- Request bodies are capped by `ASSISTANT_MAX_REQUEST_BYTES`.

## Limits and budgets

Key settings are in `.env.example`. Defaults are 8 steps, 12 tool calls, 12000 result chars, 0.50 USD per run, 300 s run time, 20 chat calls per minute and 5 USD per user per day. A value of 0 disables that limit.

The daily budget reserves cost under a user row lock. A final model reply can still go over the per-run cap. Set a margin or a provider spend limit if you need a hard cap.

## Retention

```bash
python -m enterprise_assistant.cli prune
```

This removes old runs, spans and audit rows. It also expires old approvals and reservations. Conversation history has no automatic retention yet. Users can delete their own conversations.

## Backups

Back up the database with your normal database tools. The dashboard and CSV exports are derived files.

## Free integrations

See [integrations.md](integrations.md). The checked build needs no paid key.
