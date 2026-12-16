# Research MCP assistant

A reference build for a university research office. It connects an LLM to a research CRM and a document library through two self-hosted MCP servers.

The CRM tracks partner organisations, contacts and funding opportunities. Funding moves through six stages. The stages are prospect, outreach, proposal, submitted, awarded and declined.

All names, records and documents are synthetic. The original CNAM work, data and metrics are confidential and not included.

## What it does

- Two MCP servers. One for the research CRM. One for the document library.
- Per-user access checks inside the servers.
- A propose and confirm flow for funding stage changes.
- SQL storage for users, CRM data, documents, approvals, runs and audit.
- Budgets, retries, timeouts, input checks and trace data.
- HTTP API, CLI and a small evaluation set.
- Free local setup. No paid API key is needed for tests or the demo.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
python -m enterprise_assistant.cli demo
python -m enterprise_assistant.cli eval
```

`demo` and `eval` use `runs/demo.db` and `runs/eval.db`. They use a scripted provider. This checks the pipeline. It does not measure model quality.

## Run the service

```bash
python -m enterprise_assistant.cli seed
python -m enterprise_assistant.server
```

Use another shell to ask a question.

```bash
python -m enterprise_assistant.cli mint-token --user u_alice
python -m enterprise_assistant.cli ask --user u_alice \
  --request "List active Acme funding opportunities."
```

API docs are at `http://127.0.0.1:8000/api/docs`.

```bash
TOKEN=$(python -m enterprise_assistant.cli mint-token --user u_alice)
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/me
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"message":"List active Acme funding opportunities."}' \
  http://127.0.0.1:8000/api/v1/chat
```

In development the service creates a JWT secret at `runs/.dev-jwt-secret`. Production requires OIDC settings. See `docs/operations.md`.

## Live model

The model adapter accepts any OpenAI-compatible endpoint. For a free local model, install Ollama and pull a model that supports tool calls.

```bash
export ASSISTANT_LLM_PROVIDER=openai
export OPENAI_BASE_URL=http://127.0.0.1:11434/v1
export OPENAI_API_KEY=ollama
export ASSISTANT_MODEL=llama3.1:8b
python -m enterprise_assistant.cli ask --user u_alice \
  --request "List active Acme funding opportunities."
```

DeepSeek is also supported. It is optional and paid. See `docs/integrations.md` for free options.

## CRM model

- Organisations have an owner and a region.
- Contacts belong to an organisation.
- Funding opportunities have an owner, a stage and an amount.
- Researchers see their own records.
- Research managers see all records.
- Support and admin users see no CRM records by default.
- Hidden and missing records both return `not_found`. The audit log stores the real reason.
- Document access uses user or group ACLs.

The model can propose a funding stage change. It cannot apply the change. The owner or a research manager confirms it through the API or CLI. A stale or expired approval is rejected.

## MCP tools

| Server | Tool |
|---|---|
| CRM | `search_contacts` |
| CRM | `get_contact` |
| CRM | `list_funding_opportunities` |
| CRM | `propose_funding_stage_change` |
| Documents | `search_documents` |
| Documents | `get_document` |

There is no direct write tool. The assistant sees tool names with a server prefix, for example `crm_search_contacts`.

## API

The API needs a bearer token. Main route groups:

- `/api/v1/chat` and `/api/v1/conversations`
- `/api/v1/runs` and `/api/v1/runs/{trace_id}`
- `/api/v1/approvals`
- `/api/v1/admin/users`, `/groups`, `/documents/{id}/acl` and `/audit`
- `/healthz`, `/readyz` and `/metrics`

Errors use a small JSON shape with an `error`, a `detail` and a request id.

## Tests

```bash
pytest -q
ruff check src tests
```

The suite covers auth, OIDC checks, CRM and document access, approvals, MCP tools, the agent loop, API routes, budgets, migrations and maintenance. The current suite has 100 tests.

## Limits

- The CRM and document stores are local. There is no Microsoft Graph or external CRM connector.
- There is no browser UI. The API and CLI are the product surface.
- SQLite is the default. PostgreSQL uses the same schema, but was not live tested here.
- Rate limits are per process.
- No paid API key is required for the checked build. A real model run needs a model endpoint.

## Docs

- [Architecture](docs/architecture.md)
- [Security](docs/security.md)
- [Operations](docs/operations.md)
- [Decisions](docs/decisions.md)
- [Optional integrations](docs/integrations.md)
- [Process export](docs/process.md)

## Licence

MIT. See [LICENSE](LICENSE).
