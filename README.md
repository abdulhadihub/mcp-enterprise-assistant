# Enterprise MCP assistant

**A sanitized, runnable reference implementation of an LLM assistant that reaches internal systems through self-hosted MCP servers.**

> **What this is, and what it is not.** This repository is a clean-room reconstruction of the design I worked on as an AI engineering intern at CNAM/CEDRIC. The original repository, prompts, tenant data, evaluation set and metrics are covered by a confidentiality agreement and are not included. Every person, company, record and document here is synthetic. Everything that belongs to this reconstruction rather than to the original environment is listed in [docs/assumptions.md](docs/assumptions.md).

For a complete code walkthrough — what the project does and does not do, the request lifecycle, the permission rules, the tests and a maintainer checklist — read [docs/guide.md](docs/guide.md).

---

## In one minute

- Two **self-hosted MCP servers** (CRM and SharePoint), each mounted on a FastAPI app and reachable over MCP Streamable HTTP.
- An **explicit agent loop**: send the request and tool schemas to an LLM, execute the returned tool calls over MCP, feed results back, repeat.
- **Server-side, per-user authorization**: every MCP request carries the user's bearer token; the server validates it and applies record-level rules. The model chooses a tool, never an identity.
- **Observability**: one trace per agent run, one audit line per tool invocation (including denials), joined by a trace id.
- **Evaluation**: a JSONL test set, tool-selection precision/recall/F1, answer checks, expected-denial checks, token/cost accounting, and a static dashboard.
- 26 tests covering token validation, permission rules, HTTP auth, MCP-level denials, the agent loop, evaluation, reporting and the event-log export.

## Architecture

```mermaid
flowchart TB
    U["User request"] --> A["Agent loop"]
    A -->|"messages + tool schemas"| L["LLM provider"]
    L -->|"tool calls"| A
    A -->|"MCP / Streamable HTTP<br/>bearer user JWT"| C["MCP server: CRM<br/>FastAPI"]
    A -->|"MCP / Streamable HTTP<br/>bearer user JWT"| S["MCP server: SharePoint<br/>FastAPI"]
    C --> C1["Verify JWT<br/>ownership policy"]
    S --> S1["Verify JWT<br/>document ACL"]
    C1 --> CD[("Synthetic CRM records")]
    S1 --> SD[("Synthetic document ACLs")]
    A --> T[("runs/traces.jsonl")]
    C --> AU[("runs/audit.jsonl")]
    S --> AU
    T --> R["Dashboard"]
    AU --> R
```

A single request, step by step:

```mermaid
sequenceDiagram
    actor U as User
    participant A as Agent
    participant L as LLM
    participant C as CRM MCP server
    participant S as SharePoint MCP server
    U->>A: "Which Acme opportunities are still open?"
    A->>L: system prompt + request + tool schemas
    L-->>A: tool call crm_search_contacts(query="Acme")
    A->>C: MCP tools/call + user JWT + trace id
    C->>C: verify JWT, filter by account ownership
    C-->>A: two visible contacts
    A->>L: tool result
    L-->>A: final answer
    A-->>U: answer
```

The diagram is deliberately boring: one agent process, two MCP servers, one identity per request. The interesting part is where the permission check lives.

A rendered version of the architecture is available at [docs/architecture.png](docs/architecture.png) (source: [docs/architecture.dot](docs/architecture.dot)).

### Reproduced vs. reconstruction

| Confirmed from the internship | Rebuilt here | Not reproduced |
|---|---|---|
| LLM assistant connected to internal tools | Explicit agent loop, provider adapter | Original prompts and model configuration |
| Self-hosted MCP servers built with FastAPI | Two MCP servers hosted in one FastAPI process | Original deployment topology |
| CRM and Microsoft 365 / SharePoint integration | In-memory CRM and SharePoint stand-ins with record/document ACLs | Real CRM APIs and Microsoft Graph |
| Per-user access permissions | Server-side JWT verification plus record-level policy | The original identity provider and permission model |
| Agent traces, test datasets, quality and cost dashboards | JSONL traces, audit log, 7-case eval set, static dashboard | Original traces, datasets, dashboards and metrics |
| Low-code automation workflows | Not included | Original workflow definitions and platform |

The authorization flow and the trace/audit design are the parts I would defend in detail; the stores and the LLM provider are intentionally thin substitutes.

## Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m enterprise_assistant.cli demo
```

The `demo` command:

1. starts the FastAPI/MCP server on a free local port (fresh synthetic state),
2. mints a short-lived token per user,
3. runs seven scripted scenarios through the real HTTP + MCP path,
4. writes `runs/traces.jsonl`, `runs/audit.jsonl` and `runs/dashboard.html`.

Then:

```bash
python -m enterprise_assistant.cli eval    # metrics over eval/cases.jsonl
python -m enterprise_assistant.cli report  # rebuild the dashboard
pytest -q                                  # 26 tests
```

Run the server manually:

```bash
python -m enterprise_assistant.server
python -m enterprise_assistant.cli mint-token --user u_alice
# MCP endpoints:
#   http://127.0.0.1:8000/crm/mcp
#   http://127.0.0.1:8000/sharepoint/mcp
# Authorization: Bearer <token>
```

Live model instead of the deterministic provider (OpenAI or any OpenAI-compatible endpoint):

```bash
pip install -e ".[live]"
export OPENAI_API_KEY=...
python -m enterprise_assistant.cli ask \
  --user u_alice \
  --request "Which Acme opportunities are still open? Summarize the latest proposal."
```

For a local model, set `OPENAI_BASE_URL` (for example `http://127.0.0.1:11434/v1`) and `ASSISTANT_MODEL`.

## The tool surface

| Server | Tool | Access | What it does |
|---|---|---|---|
| CRM | `search_contacts` | read | Search visible contacts by name, email or account; returns account id and owner |
| CRM | `get_contact` | read | Fetch one contact by id |
| CRM | `list_opportunities` | read | List visible opportunities; optional account and stage filters |
| CRM | `update_opportunity_stage` | write | Change an opportunity's stage; owner or manager only |
| SharePoint | `search_documents` | read | Search visible documents; returns id, title, snippet |
| SharePoint | `get_document` | read | Read one visible document |

The model sees namespaced names such as `crm_search_contacts`; the prefix routes the call to the right MCP server. Tool schemas are discovered at runtime with `tools/list`; nothing is hard-coded in the LLM prompt.

## Authorization model

1. **Authentication.** The user authenticates to the identity provider and receives a short-lived JWT. The agent process receives that token for the request and forwards it to the MCP servers. It cannot mint tokens here, and no shared service account is used for user-data tools.
2. **Transport check.** FastAPI middleware verifies the bearer token on every request to `/crm` and `/sharepoint`; an invalid or missing token is rejected before the MCP server is reached.
3. **Per-tool check.** Every tool re-verifies the token and derives the `User` from it. The tool never accepts a `user_id` argument, so the model cannot impersonate another user.
4. **Record-level policy.** CRM visibility follows account/opportunity ownership for sales reps, with managers seeing all records. SharePoint visibility follows item-level ACL entries for the user or one of the user's groups.
5. **No existence oracle.** If a record exists but the caller may not see it, the tool returns the same generic `not_found` as for a missing record. The real reason (`not_visible`) goes to the audit log only.
6. **Audit.** Every invocation, including denials, is logged with user, tool, arguments, decision, reason, trace id and latency.

The important property: the prompt can be manipulated, but the model cannot widen its own access. Authorization is a property of the MCP server, not of the instruction.

## Why MCP

Directly wiring every API into the agent works for one system and one team. MCP gives a standard contract: a client discovers tools (and resources and prompts) from a server at runtime and calls them. Each integration can be deployed, versioned, scoped and tested on its own, and the agent does not need to know the CRM's REST shape. In this project it also gives a natural place to enforce authorization: the boundary between the model and the systems of record.

MCP distinguishes three capability types:

- **Tools** are model-invoked actions with input schemas; this is what the assistant uses for search, reads and the stage update.
- **Resources** are addressable, usually read-only content (for example a specific document URI).
- **Prompts** are reusable server-provided templates.

I used tools for everything because the model's queries are dynamic and every access should go through the same authorization and tracing path. A document resource could be added for direct, known-URI reads, but it would need the same per-user ACL enforcement.

The servers run in **stateless HTTP mode with JSON responses**: each request is authenticated on its own and no identity or session state is kept in the transport. That is a deliberate fit for a multi-user tool boundary; the trade-off is that the token must be carried on every call.

## How a run is traced

Each run writes JSONL events to `runs/traces.jsonl`:

| Event | Fields |
|---|---|
| `run_start` | trace id, user, request, model |
| `llm_call` | step, model, prompt/completion tokens, cost, latency, tool-call count, usage source |
| `tool_call` | step, server, tool, arguments, tool-call id |
| `tool_result` | step, server, tool, success, error, latency |
| `run_end` | status, steps, tokens, cost, latency, answer preview |

The MCP servers write `runs/audit.jsonl` with user, tool, decision, reason, arguments and the same trace id. That join is what makes questions such as "did the model try something it was not allowed to do?" answerable without reading the LLM prompt.

## Evaluation

`eval/cases.jsonl` contains seven cases: cross-server reads, manager visibility, a write action, a document ACL denial, two searches that must return nothing, and a direct fetch of a hidden document.

```bash
python -m enterprise_assistant.cli eval
```

```text
case                             status   toolF1 answer denials  tokens
alice_acme_pipeline              ok         1.00    yes       0  5217
alice_secure_doc                 ok         1.00    yes       0  2590
bob_secure_doc_denied            ok         1.00    yes       0  1580
bob_direct_doc_denied            ok         1.00    yes       1  1563
alice_update_stage               ok         1.00    yes       0  3923
dave_comp_denied                 ok         1.00    yes       0  1578
carol_all_pipeline               ok         1.00    yes       0  2006

summary: cases=7 completed=7 answer_ok=100% mean_tool_f1=1.00
```

**Read this number correctly.** The default provider is deterministic: it replays each case's planned tool calls. So 7/7 and F1 = 1.00 are a regression test of the pipeline (agent → MCP → server → policy → trace → eval), not a claim about model quality. The same harness runs against a live provider with `--provider openai` and then measures the model's tool selection and answer accuracy. The original internship's dataset and results are not reproduced here, and no live model numbers are claimed.

The metrics computed per case are: completion status, tool-call multiset precision/recall/F1 against expected tools, required facts present in the answer, expected-denial cases where a server denial was actually observed, unexpected denials, steps, tokens, cost and latency.

## Cost

`data/pricing.json` holds per-million-token prices; `pricing.py` computes cost per LLM call and the trace records it. The dashboard aggregates total cost, cost per successful run and cost by user. The scripted provider marks usage as `estimated` (about four characters per token) and has no price, so a scripted run shows zero cost; a live provider supplies exact usage numbers. The point of this layer is the measurement and attribution loop, not the accuracy of the price table.

## From agent traces to a process view

Agent traces are already case-centric event data: one run is a case, each tool call is an activity, the trace id is the case id and the user is the resource. The repository exposes that mapping:

```bash
python -m enterprise_assistant.cli process-log
```

| Trace event | Event-log activity |
|---|---|
| `run_start` | `request_received` |
| `tool_result` | `tool:<server>.<tool>` |
| `run_end` | `response_sent` |

The CSV contains `case_id, activity, timestamp, resource, status, duration_ms, error, case_request, run_status, prompt_tokens, completion_tokens, cost_usd`. The command also prints case/variant counts and the most frequent transitions and writes `runs/process_summary.json`.

That is the bridge to process intelligence: the log can be loaded into Celonis, pm4py or ProM to discover the common flows (for example, "search the CRM, list opportunities, read the proposal, answer"), inspect variants, measure tool-level duration and see where denials occur. A normal assistant dashboard says whether a run succeeded; a process view says which *path* it took and where it deviates.

This is an extension of the reconstruction. The original internship work produced quality and cost dashboards; the event-log export is how I would connect that same trace data to process analysis. It is not an end-to-end business process log: cases are individual assistant runs, human steps are missing, and there is no start/end pair per activity yet. See [docs/process.md](docs/process.md).

## Design decisions and trade-offs

| Decision | Why | Cost of the choice |
|---|---|---|
| MCP instead of direct API calls | One runtime contract per integration; independent deployment and authorization boundary | An extra hop, protocol versioning and cross-process debugging |
| Explicit agent loop instead of an agent framework | The control flow is ~150 lines and every step is traceable; no hidden prompt or state | No built-in retries, parallel tool calls or streaming |
| Per-request stateless MCP | No identity/session cache; each call is authenticated | Token on every request; no server-side session continuity |
| Authorization inside each tool | The model must not be the enforcement point; record-level rules live next to the data | Policy duplicated per server and must be kept in sync |
| `not_found` for hidden records | Prevents using tool errors as an existence oracle | Users cannot distinguish "missing" from "not allowed"; audit carries the truth |
| JSONL traces instead of OpenTelemetry | Zero infrastructure, easy to read, enough to debug a demo | No distributed traces, sampling, retention or standard tooling |
| Deterministic provider in CI | The full stack runs with no API key and no flaky output | Cannot measure model quality |
| In-memory stores | One command, fresh state, no database | Not a persistence or concurrency design |

See [docs/decisions.md](docs/decisions.md) for the longer versions, [docs/architecture.md](docs/architecture.md) for the deployment view, and [docs/security.md](docs/security.md) for the threat model and production checklist.

## What I would do differently

- Replace the demo HS256 secret with OIDC/JWKS validation and per-request token exchange or on-behalf-of flow; give each MCP server its own audience and scope. Ideally the agent never holds a long-lived user token.
- Replace the synthetic ACLs with Microsoft Graph delegated permissions, and keep the local policy only as tests that compare against the tenant's real permissions.
- Make writes safe: an explicit confirmation step in the UI, idempotency keys, before/after audit records and compensating actions.
- Add timeouts, bounded retries with backoff, circuit breakers and rate limits on upstream integrations; today a failure becomes a generic tool error.
- Move to OpenTelemetry spans using the GenAI semantic conventions, with PII redaction and a retention policy. Traces currently store raw tool arguments.
- Grow the evaluation: more cases per intent, human-written expected answers, an LLM-as-judge score with human review, and a check that refusals are correct rather than just that answers are present.
- If the assistant is called from a low-code workflow, propagate the real user's identity through that workflow. A workflow running as a shared service account silently turns per-user permissions into a shared-data problem.
- Scale: split the servers into separate services, add a connection pool, parallelize independent tool calls and cache the tool catalogue.

## Repository layout

```text
src/enterprise_assistant/
  server.py        FastAPI host, two MCP servers, auth middleware, per-tool checks
  crm.py           CRM store, ownership policy, stage updates
  sharepoint.py    document store and item-level ACLs
  auth.py          JWT mint/verify
  agent.py         agent loop and MCP client
  llm.py           provider interface and deterministic provider
  providers.py     OpenAI-compatible provider (optional extra)
  evaluation.py    dataset runner and metrics
  report.py        dashboard builder
  tracing.py       traces and audit log
  pricing.py       token cost calculation
  process.py       trace-to-event-log export and variant summary
  local_server.py  subprocess helper for one-command demos
  cli.py
data/              synthetic users, CRM records, documents, prices
eval/cases.jsonl   evaluation cases
tests/             26 tests
docs/              assumptions, architecture, decisions, security, process, guide
```

## Limitations

- Synthetic data and in-memory stores; not a production system.
- Demo JWT secret in `config.py`; the default must not be used outside localhost.
- The scripted provider does not produce model-quality metrics. No live numbers are included.
- The real Microsoft Graph and CRM integrations are substituted by local stores.
- Tool arguments are written to traces without redaction.
- Only six tools and seven evaluation cases; the point is the harness and the control points, not coverage.

## Tests

```bash
pytest -q
```

The suite covers token expiry, audience and tamper checks; CRM ownership filtering; SharePoint ACL filtering; HTTP 401 without a valid token; MCP-level `not_found` for hidden records and writes; the full agent loop; denial auditing; the evaluation harness; dashboard generation; and event-log mapping.

## License

The sanitized reference implementation in this repository is released under the MIT License. See [LICENSE](LICENSE).

The original internship code, prompts, tenant data, evaluation set and metrics remain confidential and are not included.
