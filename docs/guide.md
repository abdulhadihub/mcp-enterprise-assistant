# Project guide: how the enterprise MCP assistant works

A code-level walkthrough for anyone who needs to understand, run, change or explain this repository.

The [README](../README.md) is the front page and quickstart. This guide is the deep dive: the mental model, the full request lifecycle, the code map, the permission rules, the evidence pipeline and the gaps. The original CNAM deployment is **not** in this repository. This is a clean-room reconstruction with synthetic data; the original code, prompts, tenant data, evaluation set and metrics are covered by a confidentiality agreement.

**Suggested reading path**

- 20 minutes: sections 1–4, 6.1 and 12.
- Before changing code: sections 5, 7, 9 and 11.
- Before explaining the design: sections 3, 6, 8 and 12.

---

## 1. What the project does

In one sentence: **it lets a user ask a natural-language question, lets an LLM choose tools, executes those tools over MCP against two internal systems, and returns an answer based only on the records that user is allowed to see.**

| Capability | What the user sees | Where it lives |
|---|---|---|
| Ask a question | A question in plain language, e.g. “Which Acme opportunities are still open?” | `cli.py` → `agent.py` |
| Discover tools | The agent lists tools from both MCP servers at the start of every run | `agent.py` `open_tool_client` |
| Read CRM data | Contacts and opportunities filtered by ownership and role | `crm.py`, `server.py` |
| Read documents | Search results and document contents filtered by item ACL | `sharepoint.py`, `server.py` |
| Change a record | Change one opportunity’s stage, only for the owner or a sales manager | `crm.py`, `server.py` |
| Enforce access | Hidden records look like they do not exist; every tool call is audited | `auth.py`, `server.py`, `crm.py`, `sharepoint.py` |
| Produce evidence | JSONL traces, an audit log, an eval result and a dashboard | `tracing.py`, `evaluation.py`, `report.py` |
| Bridge to process analysis | Export traces as a case-centric event log | `process.py` |
| Run offline | A deterministic provider replays a plan; no API key needed | `llm.py`, `cli.py` |
| Run with a real model | Any OpenAI-compatible endpoint (OpenAI, Azure-compatible, Ollama, vLLM) | `providers.py` |
| Verify the behavior | 26 tests, including real HTTP/MCP integration tests | `tests/` |

The two MCP servers expose six tools:

- CRM: `search_contacts`, `get_contact`, `list_opportunities`, `update_opportunity_stage`
- SharePoint: `search_documents`, `get_document`

The agent exposes them to the LLM as `crm_search_contacts`, `crm_get_contact`, `crm_list_opportunities`, `crm_update_opportunity_stage`, `sharepoint_search_documents` and `sharepoint_get_document`.

The only write tool in the whole system is `update_opportunity_stage`.

## 2. What the project does not do

The limitations are deliberate. They are the difference between a reference implementation and a production system.

| Area | Not included | Why it matters |
|---|---|---|
| Original system | The original CNAM code, prompts, model configuration, tenant data, evaluation set, dashboards and metrics | Do not present this repository as the original deployment or use its numbers as the original results |
| Identity | OIDC/OAuth, Entra ID, a real identity provider, token revocation, token exchange, a server-side user directory check, an admin role | The demo uses a shared HS256 secret and trusts the claims in a signed token |
| Integrations | Real CRM APIs, Microsoft Graph / SharePoint APIs, pagination, retries, rate limits, external side effects | Both systems are in-memory substitutes with synthetic records; state resets on restart |
| Persistence | A database, durable state, migrations, transactions | CRM and document changes exist only for the life of the server process |
| Agent runtime | Conversation history, durable sessions, streaming, parallel tool execution, human approval, multi-agent orchestration, tool resources/prompts, sandboxed code execution, a vector database or RAG | Each run starts from the system prompt and one user request; the only capability is the six tools |
| Service/UI | A chat UI, login page, container image, deployment manifests, authentication on the dashboard or on FastAPI’s `/docs` and `/openapi.json` endpoints | The deliverable is a CLI, a local server and a static HTML report |
| Security hardening | Prompt-injection defenses beyond instructions, DLP/PII redaction, output filtering, rate limiting, quotas, tamper-evident audit, confirmation enforced server-side for writes | The server enforces data access; it does not sanitize the text of documents returned to the model |
| Evidence | Live model-quality results, a statistically meaningful dataset, CI, load tests, a browser test | The scripted eval is a plumbing regression test, not a model-quality benchmark |
| Process intelligence | Process-mining algorithms, a process dashboard, conformance checking | The process-log export is an extension that prepares data for tools such as Celonis, pm4py or ProM; it is not process mining itself |
| Low-code workflows | The workflow layer from the original internship scope | The linked [README](../README.md) lists this in “Reproduced vs. reconstruction” |

Several of these are important enough to repeat:

- **The model is not trusted with identity.** It never receives the JWT and it cannot pass a user id as a tool argument. The server rebuilds the caller from the bearer token on every call.
- **The tool list is not filtered by role.** Every user sees the same six tool schemas. Authorization happens when a tool runs, not when tools are discovered. A support user can see the CRM tool names; calling them returns no data.
- **Hidden records are filtered out of searches.** Inaccessible contacts, opportunities and documents are not even returned as ids. Direct fetches return `not_found`.
- **The write is authorized, but “only when the user asked” is a prompt rule, not a server rule.** The server enforces visibility/ownership; the instruction “change a stage only when the user explicitly asks” lives in the system prompt and tool description. A production system would add confirmation and/or an approval step.

## 3. The mental model

Three boundaries matter:

```text
User ──request──▶ Agent ──MCP tools──▶ MCP servers ──policy──▶ Synthetic stores
                    │                      │
                    │                      └── audit.jsonl (one line per tool call)
                    └── traces.jsonl (one trace per run)
                         │
                    eval / dashboard / event-log export
```

1. **The model chooses what to call.** It gets the system prompt, the user request, the tool schemas and the tool results. It cannot choose an identity or widen the caller’s access.
2. **The MCP server decides what the caller may see or change.** Each HTTP request carries the bearer token. The server validates it and calls the domain store with a `User` object rebuilt from the token.
3. **The store owns the policy.** CRM visibility and ownership live in `CrmStore`; document ACLs live in `SharePointStore`. The LLM is not the authorization layer.
4. **The runtime records evidence.** The agent writes one trace event stream per run; the servers write one audit row per tool invocation, including denials. Both share the trace id.

### Who knows what

| Component | Knows | Does not know / receive |
|---|---|---|
| User | Their identity | The token internals (in the demo, the CLI mints it for them) |
| Agent process | Token, trace id, message history, tool results, provider | The raw data stores and the audit log |
| LLM (live provider) | System prompt, request, tool schemas, tool results | The JWT; the store internals; the audit log |
| MCP server | Token → user, its synthetic data, audit | The upstream LLM conversation |
| Agent trace | Request, model/token counts, tool arguments and statuses, timings, answer preview | Full tool-result payloads and full prompt text |
| Audit log | User, tool, decision, reason, arguments, latency, trace id | Prompt text and tool-result payloads |

Two caveats hidden in that table:

- In live mode, **the LLM provider receives the allowed tool results**. With a cloud model, that data leaves the local process. The sanitized demo uses synthetic records; a production design would need an explicit data-governance decision.
- The audit log stores tool **arguments** (for example `document_id` or a query), not tool results. The agent trace stores a 240-character answer preview but not the full message history.

The [README](../README.md) has the architecture diagram and the sequence diagram. The rendered diagram is [architecture.png](architecture.png).

## 4. The synthetic world and its rules

The data is deliberately small and inspectable.

### Users

| User | Name | Roles | Groups |
|---|---|---|---|
| `u_alice` | Alice Martin | `sales_rep` | `sales`, `emea` |
| `u_bob` | Bob Nguyen | `sales_rep` | `sales`, `apac` |
| `u_carol` | Carol Dubois | `sales_manager` | `sales`, `managers` |
| `u_dave` | Dave Okafor | `support` | `support` |

### CRM policy

| Role | Accounts | Opportunities | Contacts | Update stage |
|---|---|---|---|---|
| `sales_manager` | All | All | Contacts on visible accounts | All opportunities |
| `sales_rep` | Only accounts they own | Only opportunities they own | Contacts on visible accounts | Only opportunities they own |
| `support` / no role | None | None | None | None |

Details worth knowing:

- Accounts carry `owner_id`; contacts inherit visibility from their account; opportunities carry their own `owner_id`.
- A visible opportunity that is not owned by a sales rep is not visible either; under the current rules, a rep who cannot update usually gets `not_found` before the ownership check. The `Forbidden("not_owner")` branch exists for a future policy where a user might read a record but not edit it. Today the tests expect Bob’s write attempt to look like `not_found`.
- Search uses substring matching over name, email and account name. Results are sorted, and limits are clamped to 1–20. An empty query returns no results.
- Lists of opportunities can be filtered by account id and stage. An invalid stage is rejected with `invalid_stage`.
- Stages are `discovery`, `qualification`, `proposal`, `negotiation`, `won`, `lost`.
- Updating a stage sets `updated_at` to the current UTC date and updates the in-memory record.

### SharePoint policy

Documents carry an ACL of `user:<id>` and `group:<name>` entries.

- A user can see a document if it names them explicitly or one of their groups.
- A search that finds a hidden document simply omits it.
- A direct fetch of a hidden document returns `not_found`; the audit reason is `not_visible`.
- There is no role bypass: a sales manager sees a restricted document only if their group or user entry is in its ACL.

### What a denial looks like

When a direct fetch is hidden, `CrmStore` or `SharePointStore` raises `NotFound` with an internal reason. `_run_tool` records that reason in the audit log and raises `ToolError("not_found")` to the caller. The model sees only “not found,” never “you are not allowed to see this record.” That prevents the tool boundary from being used as an existence oracle.

Search results do not generate denial audit records: they are allowed calls that simply return fewer rows. A direct fetch of a hidden document does generate one.

## 5. Code map and reading order

The repository is small enough to read end-to-end. This is the order I would use.

| Order | File | What it owns | Start with |
|---|---|---|---|
| 1 | `data/users.json`, `data/crm_seed.json`, `data/sharepoint_seed.json` | The synthetic world: users, roles, groups, accounts, contacts, opportunities, documents and ACLs | The four users and seven documents |
| 2 | `src/enterprise_assistant/config.py` | Runtime settings, paths, default model, dev JWT secret, maximum steps | `Settings` and `load_settings` |
| 3 | `src/enterprise_assistant/models.py` | Shared data types: `User`, `ToolCall`, `ToolSpec`, `Message`, `LLMResponse` | The `User` type |
| 4 | `src/enterprise_assistant/auth.py` | Minting and verifying demo JWTs | `mint_token`, `verify_token` |
| 5 | `src/enterprise_assistant/crm.py` | CRM records, reads, writes and the entire CRM visibility/ownership policy | `_account_visible`, `_opportunity_visible`, `update_opportunity_stage` |
| 6 | `src/enterprise_assistant/sharepoint.py` | Document records and item-level ACL policy | `_visible`, `search_documents`, `get_document` |
| 7 | `src/enterprise_assistant/server.py` | The FastAPI host, two MCP servers, HTTP auth middleware, tool registration, the `_run_tool` wrapper and audit | `_run_tool`, `create_app`, `build_crm_server` |
| 8 | `src/enterprise_assistant/llm.py` | The provider protocol, token estimation and the deterministic `ScriptedProvider` | `complete`, `steps_from_plan` |
| 9 | `src/enterprise_assistant/providers.py` | The live OpenAI-compatible provider | `OpenAICompatibleProvider` |
| 10 | `src/enterprise_assistant/agent.py` | The explicit agent loop, MCP client lifecycle, tool namespacing, tracing and cost accumulation | `run_agent` |
| 11 | `src/enterprise_assistant/tracing.py` | Append-only JSONL traces and audit records | `Tracer`, `AuditLog` |
| 12 | `src/enterprise_assistant/pricing.py` | Per-million token prices and cost calculation | `PriceTable.cost` |
| 13 | `src/enterprise_assistant/evaluation.py` | Loading eval cases, running the agent, tool/answer/denial metrics | `run_evaluation`, `_tool_scores`, `_answer_ok` |
| 14 | `src/enterprise_assistant/report.py` | Aggregating traces and audit into the static dashboard | `build_report`, `_collect` |
| 15 | `src/enterprise_assistant/process.py` | Mapping traces to a case-centric event log and variant summary | `build_event_log`, `summarize_event_log` |
| 16 | `src/enterprise_assistant/local_server.py` | Spawning the server on a free port for CLI commands and tests | `run_local_server` |
| 17 | `src/enterprise_assistant/cli.py` | The `demo`, `eval`, `ask`, `report`, `process-log` and `mint-token` commands | The command functions, `_server` |
| 18 | `tests/` | 26 tests across the auth, policy, HTTP, MCP, agent, eval, report and process layers | `conftest.py` first |

If you only have time for four functions, read these:

1. `agent.py` → `run_agent`: the loop.
2. `server.py` → `_run_tool`: the authorization, error mapping and audit boundary.
3. `auth.py` → `verify_token`: who the caller is.
4. `crm.py` → `CrmStore._account_visible` / `_opportunity_visible`: what “allowed” means in the CRM.

Everything else exists to serve, configure, observe or test those four pieces.

## 6. Two request traces

### 6.1 A read: Alice asks about Acme

This is the `alice_acme_pipeline` eval case.

1. The CLI loads the seed users and cases. For Alice it calls `mint_token` and gets a short-lived HS256 JWT carrying `sub=u_alice`, `roles=["sales_rep"]`, `groups=["emea","sales"]`, issuer, audience and expiry.
2. `run_agent` creates a trace id, starts a trace, and builds the initial messages: a system prompt containing Alice’s name, and her request.
3. It opens one authenticated MCP session to `/crm/mcp` and one to `/sharepoint/mcp`. It initializes each session, calls `tools/list`, and builds a registry. The remote tool `search_contacts` becomes the exposed name `crm_search_contacts`.
4. The provider returns a tool call: `crm_search_contacts(query="Acme")`. The provider could be a live model or, in this demo, a scripted replay.
5. `run_agent` records a `tool_call` event, finds the registered tool, and calls the CRM MCP session with the tool arguments. The `ToolClient` sends the call through the MCP client, with the bearer token and `X-Trace-Id` in the HTTP headers.
6. FastAPI’s middleware sees a request under `/crm`, checks the bearer token and verifies it. Inside the mounted MCP server, `_run_tool` calls `_require_user` and verifies the token **again** against the same signing key.
7. The tool body calls `CrmStore.search_contacts(user, "Acme", 5)`. The store walks its contacts, keeps only those on accounts visible to Alice, and returns two contacts. `_run_tool` writes an audit line with `decision="allowed"`.
8. The tool result travels back as MCP content. The agent appends a `tool` message, records `tool_result`, and goes back to the provider with the result.
9. The next provider step asks for `crm_list_opportunities`; the agent repeats the flow. It then calls `sharepoint_search_documents` and `sharepoint_get_document` to read the latest proposal. Each goes through the same middleware, token verification, ACL check and audit.
10. The provider returns a final answer with no tool calls. The loop records `run_end`, status `ok`, token counts, cost and an answer preview, and returns a `RunResult` containing the trace id and tool-call records.
11. If this was an eval run, `evaluation.py` compares the actual tool names with the expected ones, checks the answer keywords and counts denial audit lines for that trace id. If it was a demo run, the report builder aggregates the trace and audit into the dashboard.

The **scripted provider** is not choosing these calls. It replays the `plan` stored in the eval case. The value of the demo is that everything from step 3 onward is the real MCP path, against a real FastAPI/MCP server.

### 6.2 A write: Alice moves the Acme renewal

This is the `alice_update_stage` case.

1. The plan searches contacts, lists opportunities and calls `crm_update_opportunity_stage(opportunity_id="op_2001", stage="negotiation")`.
2. The server verifies the token, then `CrmStore.update_opportunity_stage` validates the stage, looks up the opportunity and confirms visibility.
3. It then checks that the user is a manager or owns the opportunity. Alice owns it, so the record is replaced in memory with `stage="negotiation"` and a new `updated_at`.
4. `_run_tool` writes an `allowed` audit line. The MCP result is the updated opportunity JSON.
5. The next provider step returns the final answer. The trace and audit are appended as usual.

A manager (`u_carol`) can perform the same write on an opportunity she does not own. A support user (`u_dave`) cannot see the record at all and gets `not_found`. Bob, who cannot see op_2001, also gets `not_found` rather than “forbidden”; the ownership branch is not reached.

### 6.3 A denial: Bob asks for a hidden document

This is the `bob_direct_doc_denied` case.

1. Bob’s token carries `sub=u_bob`, `roles=["sales_rep"]`, `groups=["apac","sales"]`.
2. The plan calls `sharepoint_get_document(document_id="doc_3002")`.
3. The document’s ACL is `{"user:u_alice", "group:managers"}`. Bob is neither. `SharePointStore.get_document` raises `NotFound("not_visible")`.
4. `_run_tool` records `decision="denied"`, `reason="not_visible"` and raises `ToolError("not_found")`.
5. The agent receives an error result, appends it as the tool message and records the failed `tool_result`. The model is told the item could not be found.
6. The final answer says the document is unavailable. The trace shows the failed call; the audit log has the real reason. The eval’s `expected_denial_cases` count sees that this trace had a denial.

For the `bob_secure_doc_denied` case, Bob **searches** for the document instead. The search returns an empty list and the model says it could not find it. There is no denial audit line, because the call itself was allowed; the filtering happened inside the data access method. Both cases produce a “not found” answer, but only the direct fetch is a denied tool call. The eval deliberately contains both.

## 7. Core mechanics

### 7.1 Auth: two layers, one identity

- `auth.py` implements a **demo** token flow. `mint_token` creates an HS256 JWT with `sub`, `name`, `email`, `roles`, `groups`, `iss`, `aud`, `iat`, `exp` and `jti`. The default lifetime is 60 minutes.
- `verify_token` validates signature, issuer, audience and expiry, and requires `exp`, `iat`, `iss`, `aud` and `sub`. It reconstructs a `User` from the claims. It does not look the subject up in `users.json`.
- The HTTP middleware in `server.py` protects any path starting with `/crm` or `/sharepoint` and returns 401 for a missing or invalid token.
- Each MCP tool calls `_require_user`, which re-verifies the token from the request headers, then passes the resulting `User` to the domain method. This is defense in depth: if the middleware is bypassed or the app is mounted differently, the tool still checks.
- The server’s `create_app` calls `load_users` only to validate that the file parses. Authorization does not use that directory. In production, the token would come from an identity provider and roles/groups would be validated claims; the demo signs its own tokens with a shared secret.
- The default secret is in `config.py` and is intentionally insecure. Override `ASSISTANT_JWT_SECRET` for anything other than localhost.

The agent path is:

```text
CLI/eval → mint_token(user) → Authorization: Bearer <jwt> → MCP HTTP request
         → middleware verify → tool _require_user verify → store policy
```

The tool arguments never contain the user id. They contain only business identifiers or queries chosen by the model. The server supplies the identity from the token.

### 7.2 The agent loop

`run_agent` in `agent.py` is deliberately small and framework-free:

1. Create a trace and load the price table.
2. Build `system` and `user` messages.
3. Open authenticated MCP sessions to both servers and list their tools. Prefix every tool with its server name and reject duplicate names.
4. Repeat up to `ASSISTANT_MAX_STEPS` (default 8):
   - call `provider.complete(messages, specs)`;
   - accumulate tokens and cost;
   - if there are no tool calls, treat the content as the final answer and stop;
   - otherwise append the assistant message, execute each tool call in order, append the tool results, and continue.
5. Handle a model hallucinating an unknown tool as a per-call error (`unknown_tool`) rather than crashing.
6. Handle transport/protocol tools errors as a failed tool result (`tool_transport_error`) so the model can recover.
7. If the loop exhausts the step budget, return status `max_steps` and a short answer.
8. If opening an MCP session, listing tools or calling the provider raises, return status `error` and record `run_error`.
9. Always emit `run_end` with status, steps, model, token totals, cost, latency, tool-call count and an answer preview.

The provider is an injected dependency with one method, `complete(messages, tools)`. This is why the same loop can run with the deterministic provider, an OpenAI-compatible model, or a test double. There is no conversation store; each run starts with a fresh message list.

The `SYSTEM_PROMPT` tells the model to use tools, only state facts from tool results, treat `not_found` as unavailable, search before using identifiers, change stages only when explicitly asked, and not attempt to work around the filtered results. Those are behavioral instructions, not security controls.

### 7.3 MCP details

- **Transport:** Streamable HTTP. Both MCP servers are mounted apps under one FastAPI process: `/crm/mcp` and `/sharepoint/mcp`.
- **Server implementation:** the official MCP Python SDK `MCPServer`; tool schemas are derived from the typed Python function signatures.
- **Stateless mode:** each request is authenticated on its own; there is no per-user transport session state. The FastAPI lifespan explicitly starts each mounted server’s session manager.
- **Discovery:** the agent calls `tools/list` at the start of each run. It does not hardcode the tool list beyond the server paths and namespacing.
- **Only tools:** this repository registers MCP tools. It does not use MCP resources, prompts, sampling or elicitation.
- **Audit header:** the agent adds `X-Trace-Id` to its MCP HTTP requests so the server can put the same trace id on every audit line.

### 7.4 Evaluation

- `eval/cases.jsonl` has seven cases. Each case defines a user, a request, expected tool names, optional answer-contains checks, and a scripted `plan`.
- The scripted provider replays `plan`; the agent still executes the real MCP path. This is a **pipeline regression test**.
- Metrics: tool precision, recall and F1 (counted as multisets of tool names), keyword-based answer checks, expected-denial cases, observed expected denials, unexpected denials, tokens and cost.
- The eval harness does not compare the final answer semantically; it only checks the configured substrings. A live model run would exercise the same harness, and the `plan` would be ignored.
- The summary is written to `runs/eval.json`; the dashboard is built from traces and audit logs, not from the eval JSON.

The seven cases cover a sales-rep read, a restricted-document read, a search-based denial, a direct-fetch denial, a write, a support-user document denial and a manager-wide list. The README and `eval/cases.jsonl` are the source of truth for the exact cases.

### 7.5 Traces, audit and cost

- `Tracer` events: `run_start`, `llm_call`, `tool_call`, `tool_result`, `run_error`, `run_end`.
- `AuditLog` records: user, tool, decision (`allowed`, `denied`, `error`), reason, arguments, latency, timestamp and trace id.
- A denial from a hidden record is audited at the tool layer. A request rejected by the HTTP middleware is returned as 401 before any tool runs, so it is **not** in the audit log.
- The trace stores tool arguments and status/error, not the tool result payload. The full tool result is in the agent’s in-memory messages and, in live mode, is sent to the model provider.
- Cost is computed per step from `data/pricing.json`. The scripted provider estimates prompt/completion tokens from text lengths and reports `usage_source="estimated"`; because its model name (`scripted`) has no price entry, its cost is zero. A live provider reports real usage and may have a price entry; an unknown model also costs zero.

## 8. Notable engineering features

| Feature | Where to look | Why it matters |
|---|---|---|
| MCP as the only data boundary | `agent.py`, `server.py` | The model’s only way to touch enterprise systems is a registered tool; the servers own the data and policy |
| Two-layer token verification | `server.py`: middleware + `_require_user` | A build or path that bypasses one layer still hits the other |
| Identity comes from the token, not the prompt or tool args | `auth.py`, `server.py`, `agent.py` | The model cannot impersonate a user or widen access |
| Record-level policy in the domain stores | `crm.py`, `sharepoint.py` | Rules are testable units next to the data; they do not depend on the LLM |
| `not_found` for hidden records | `crm.py`, `sharepoint.py`, `server.py` | Avoids an existence oracle; keeps the real reason in the audit log |
| Explicit, framework-free agent loop | `agent.py` | The control flow is visible and easy to reason about; a step limit bounds the run |
| Provider abstraction | `llm.py`, `providers.py` | Deterministic demos/tests and live models share the same loop |
| Expected-denial evaluation | `evaluation.py`, `eval/cases.jsonl` | Proves that denials are audited, not just that answers look right |
| Trace/audit correlation by trace id | `tracing.py`, `agent.py`, `server.py` | One run can be reconstructed from model behavior through server decisions |
| Token/cost dashboard | `pricing.py`, `report.py` | Makes the quality/cost tradeoff visible |
| Process-log export | `process.py` | A small bridge from agent traces to process analysis (case, activity, timestamp) |
| Real HTTP/MCP tests | `tests/`, `conftest.py` | Tests exercise auth, the mounted servers, the MCP client and the loop, not just unit functions |
| Reproducible demo | `llm.py`, `local_server.py`, `cli.py` | The full stack runs with one command and no API key |

The design choice to emphasize in a review is: **the prompt is not the security boundary.** The LLM chooses tools; the server and the domain stores decide what those calls may do.

## 9. What happens when something fails

| Failure | What happens | Where to see it |
|---|---|---|
| Missing or invalid token at the HTTP boundary | 401 before the MCP tool runs | HTTP response; **no** audit line (the tool never ran) |
| Expired token | 401 at the middleware; if it expires mid-run, the next tool call is a transport/tool error | HTTP response or agent tool-error text |
| Hidden record fetched directly | Store raises `NotFound`; tool returns `not_found`; audit records the real reason | Audit `denied`, trace `tool_result` with error |
| Hidden record searched | Search omits it; call is allowed; no denial audit | Empty search result |
| Invalid opportunity stage | Store raises `InvalidStage`; tool returns `invalid_stage`; audit records `invalid_stage` | Audit `denied`; trace tool error |
| Non-owner write under current CRM rules | Not visible → `not_found` | Audit `not_visible`, not `not_owner` |
| Model invents a tool name | Agent records an `unknown_tool` failure locally; no server audit | Trace `tool_result` error |
| Tool transport/protocol error | `ToolClient.call` returns `tool_transport_error`; the agent feeds it back to the model | Trace `tool_result` error |
| Provider or MCP session raises | `run_agent` catches it, sets status `error`, records `run_error` and still writes `run_end` | Trace; CLI/agent return value |
| Provider never stops calling tools | Loop hits `max_steps`; status `max_steps`; short answer | `run_end` |
| Scripted plan ends early | The provider returns “(scripted provider: plan exhausted)” as a final answer | Trace/answer; eval keyword check may fail |
| Server subprocess fails to start | `run_local_server` raises with a tail of `runs/server.log` | CLI error; `runs/server.log` |
| FastAPI docs endpoints | Not covered by the bearer check because middleware only protects `/crm` and `/sharepoint` | `/docs`, `/openapi.json`, `/health` are public in the demo |

The distinction between “allowed but filtered” (search) and “denied” (direct fetch) is intentional and matters when reading the eval. The eval counts denied tool calls from the audit log, not from whether an answer looks negative.

## 10. Tests and how to use them as evidence

The suite has 26 tests. The integration tests use a real subprocess server through the `live` fixture in `tests/conftest.py`; each test that uses the fixture gets a fresh server with fresh in-memory state and a temporary `runs/` directory. The remaining tests exercise the stores, token helpers, report and event-log mapping in-process.

| Test file | What it proves |
|---|---|
| `test_auth.py` (5) | Minting carries roles/groups; expired, wrong-audience, tampered and wrong-secret tokens are rejected |
| `test_crm_policy.py` (6) | Contact/opportunity filtering by ownership; hidden records look not found; writes require visibility/ownership; invalid stages are rejected |
| `test_sharepoint_policy.py` (3) | Search ACL filtering; direct-access denial; group ACLs |
| `test_http_auth.py` (3) | `/health` is public; `/crm` and `/sharepoint` reject missing or invalid tokens |
| `test_mcp_integration.py` (4) | The mounted MCP servers filter by user, return `not_found` for hidden records, enforce ACLs and allow/deny writes over HTTP |
| `test_agent_e2e.py` (2) | The full scripted agent loop works over MCP; a denied tool is audited and fed back to the model |
| `test_eval.py` (1) | The eval harness passes on the scripted plans |
| `test_report.py` (1) | The dashboard is built from traces |
| `test_process.py` (1) | Traces map to a case-centric event log |

Run everything with:

```bash
pytest -q
```

What the tests do not cover: the live OpenAI-compatible provider, a real model's tool choice, browser behavior, concurrency, load and production identity. That is why a live eval is a separate, explicitly manual step.

The eval is not a quality benchmark in its current configuration. The scripted provider replays a known plan, so 7/7 answers and a tool F1 of 1.0 are a regression signal for the pipeline. To measure model quality, the code already supports an OpenAI-compatible provider through `eval --provider openai`; that run would be the evidence, and it would need a dataset larger than seven cases.

## 11. Running, inspecting and extending

### Run and inspect

```bash
python -m enterprise_assistant.cli demo      # scripted, off-line; starts the server
python -m enterprise_assistant.cli eval      # eval over eval/cases.jsonl; starts the server
python -m enterprise_assistant.cli report    # rebuild runs/dashboard.html
python -m enterprise_assistant.cli process-log
python -m enterprise_assistant.cli ask --user u_alice --request "Which Acme opportunities are still open?"
pytest -q
```

The README documents the installation and Makefile wrappers. A few behaviors matter when you inspect:

- By default, `demo` and `eval` start a fresh server process each time. CRM/document state resets; traces and audit logs are appended unless you remove `runs/`.
- `report` and `process-log` read existing runs; they do not start a server.
- `ask` always uses the live provider and starts a local server unless `--base-url` points at an already running one or `--no-serve` is used. It requires `OPENAI_API_KEY` or an `OPENAI_BASE_URL` such as a local Ollama/vLLM endpoint.
- `runs/server.log` contains the FastAPI/MCP server log from the last local server.
- The CLI prints the trace id prefix (`trace=...`); use the full id in `runs/traces.jsonl` and `runs/audit.jsonl`.

The generated artifacts are:

| Artifact | Producer | Purpose |
|---|---|---|
| `runs/traces.jsonl` | `Tracer` in `agent.py` | One line per run event: loop, tool calls, tokens, cost, status |
| `runs/audit.jsonl` | `_run_tool` in `server.py` | One line per tool invocation, including allowed/denied/error |
| `runs/eval.json` | `evaluation.py` / CLI | Per-case results and aggregate metrics |
| `runs/dashboard.html` | `report.py` | Static quality/cost/authorization report |
| `runs/process_event_log.csv` | `process.py` / CLI | Case-centric event log for process analysis |
| `runs/server.log` | `local_server.py` | Server output from a CLI-started server |

`runs/` is ignored by Git.

### Add a tool

1. Add a method to the relevant store (`crm.py` or `sharepoint.py`) with the permission rule inside it.
2. Register a tool with `@server.tool` in `build_crm_server` or `build_sharepoint_server`; give it a typed signature and a clear description; call it through `_run_tool` so it gets auth, error mapping and audit.
3. Add a test for the allowed case and the denied case. The agent discovers the tool automatically through `tools/list`; no agent change is needed. Restart the server and update the eval case if it belongs in the demo.

### Add a user or a document

- Add the user to `data/users.json` with roles/groups; mint tokens with `mint-token` or via a test. The server reads the file at startup. The token claims are what the server trusts, so the directory and the token must agree.
- Add a document to `data/sharepoint_seed.json` with `user:` / `group:` ACL entries. Restart the server.
- Add CRM records to `data/crm_seed.json`; accounts define owner-based contact visibility; opportunities carry their own owner.

### Add an eval case

Add a JSONL object to `eval/cases.jsonl` with `id`, `user`, `request`, `expected_tools`, answer checks and a scripted `plan`. The plan is used by the scripted provider; the expected tools and denial flag are checked by the harness. If you add a live-model case, the plan is ignored.

### Change a policy

Policy lives in code, not in a configuration table:

- CRM: `CrmStore._account_visible`, `_opportunity_visible`, `search_contacts`, `list_opportunities`, `update_opportunity_stage`.
- SharePoint: `SharePointStore._visible`.
- Transport identity: `auth.verify_token` and `server.py` middleware.
- Audit semantics: `_run_tool`.

Change the store method and add tests at both the store level and the MCP level.

## 12. Understanding checklist

If you can answer these without opening the code, you own the core of the repository.

| Question | Short answer | Where to check |
|---|---|---|
| What is the one-sentence purpose? | An LLM uses server-authorized MCP tools to read or update synthetic enterprise records. | This guide, README |
| Who decides which tools to call? | The LLM provider; the scripted provider in the demo. | `agent.py` `run_agent` |
| Who decides which records the caller may see? | The MCP server and its domain store; the model receives already-filtered results. | `server.py`, `crm.py`, `sharepoint.py` |
| Where does identity come from? | A bearer JWT minted for the user; server middleware and `_require_user` verify it; the identity is rebuilt from claims. | `auth.py`, `server.py` |
| Why not pass the user id as a tool argument? | The model could choose someone else's id; the server must derive identity from the token. | This guide, `agent.py` |
| Why are there two auth checks? | Defense in depth: HTTP boundary and per-tool verification; a bypass or alternate mount still hits the tool check. | `server.py` |
| Why does a hidden record return `not_found`? | To avoid using access as an existence oracle; the real reason stays in the audit log. | `crm.py`, `sharepoint.py`, `server.py` |
| What does the model see? | System prompt, request, tool schemas and allowed tool results; not the token, stores or audit. | This guide, `agent.py` |
| What happens when a tool fails? | The agent receives an error result, records it and continues the loop; a top-level failure ends with status `error`. | `agent.py` `ToolClient.call` |
| Why is the scripted eval 7/7 not model quality? | The plan is replayed; it proves the pipeline works, not that a model chooses well. | `evaluation.py`, `llm.py` |
| Why is the demo cost zero? | The scripted model has no price entry; token counts are estimates; a live provider reports usage. | `pricing.py`, `llm.py` |
| What is the process log? | A case-centric CSV derived from trace events (`run_start`, `tool_result`, `run_end`); it is not a process-mining algorithm. | `process.py` |
| What would you not claim about this repo? | That it is the original CNAM deployment, production-ready, or evidence of live model quality. | Section 2 |

A good first exercise: run `python -m enterprise_assistant.cli demo`, pick the `alice_acme_pipeline` trace, and follow one tool call through the trace, the audit log and the MCP server code. A second exercise: add a hidden-document test for a new user and watch the audit reason differ from the model-visible error.

## 13. Glossary and further reading

- **MCP (Model Context Protocol):** the protocol between the agent (client) and the tool servers. This repo uses MCP tools over Streamable HTTP.
- **MCP server / client:** the CRM and SharePoint servers are MCP servers; the agent’s `ClientSession`s are clients.
- **Tool / tool call:** a typed function exposed by an MCP server; the LLM returns a tool call with a name and arguments.
- **JWT:** a signed token carrying user claims (`sub`, roles, groups, issuer, audience, expiry).
- **HS256:** the demo’s symmetric signing algorithm; production should use an identity provider and asymmetric verification.
- **Record-level policy / ACL:** rules attached to individual records (ownership) or documents (user/group ACLs).
- **Trace vs audit:** the agent trace describes the run; the audit describes server-side decisions. Both carry a trace id.
- **Scripted provider:** a deterministic provider that replays a planned sequence of tool calls and final answers; not a model-quality measurement.
- **Eval case:** a user, request, expected tools, answer checks and a scripted plan.
- **Process log:** a case/activity/timestamp table derived from agent traces for process analysis.

Further reading:

- [README](../README.md) — overview, quickstart, reproduced-vs-reconstruction table
- [Architecture](architecture.md) — the design at a glance
- [Decisions](decisions.md) — why the implementation is shaped this way
- [Security](security.md) — the authorization model and its boundaries
- [Process](process.md) — the trace-to-event-log bridge
- [Assumptions](assumptions.md) — what is synthetic and what is not reproduced
- [Tests](../tests/) — the executable specification

The code and tests are the source of truth. If a document and the code disagree, fix the document.
