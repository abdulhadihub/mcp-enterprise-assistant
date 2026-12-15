# Architecture

![Architecture](architecture.png)

## Goals

1. Answer internal questions from systems of record, with evidence from tool results.
2. Enforce per-user access at the system boundary, not in the prompt.
3. Make every model → tool → result step observable and evaluable.
4. Keep the integration contract independent of the model provider.

## Non-goals

This reference is not a production deployment. It does not include HA, a real identity provider, the real CRM or Microsoft Graph, a low-code workflow engine, or a persistence layer.

## Components

| Component | Responsibility | Does not do |
|---|---|---|
| FastAPI host | Mount both MCP servers, enforce bearer tokens at the edge, expose `/health` | Business logic |
| CRM MCP server | Publish four tools, verify identity, enforce ownership policy, audit | Decide which tool to call |
| SharePoint MCP server | Publish two tools, verify identity, enforce document ACLs, audit | Decide which document is relevant |
| Agent loop | Build the conversation, register discovered tools, call the LLM, execute tool calls, stop at a final answer or the step limit | Enforce access to data |
| LLM provider | Turn messages and tool schemas into a final answer or tool calls | See the user's token or the raw stores |
| CRM store / document store | Hold synthetic records and ACLs, implement filtering and mutations | Authenticate users |
| Auth | Mint demo JWTs, validate signature/issuer/audience/expiry | Act as an OIDC provider |
| Tracing | Write per-run events and per-call audit records | Ship traces to a backend |
| Evaluation | Run a JSONL dataset, compute tool/answer/denial metrics, write results | Judge semantic quality beyond simple checks |
| Dashboard | Aggregate traces/audit into a static HTML page | Provide live monitoring |
| CLI | Demo, eval, live ask, token minting, report | — |

## Request lifecycle

1. The user is authenticated by the identity provider (in the demo: a locally minted JWT). The agent receives the request and the token for that user.
2. The agent creates a trace id and opens one MCP session per server with `Authorization: Bearer <token>` and `X-Trace-Id`.
3. Each session initializes and calls `tools/list`. Tools are registered under a namespaced name (`crm_search_contacts`, `sharepoint_get_document`, …).
4. The system prompt, user request and tool schemas are sent to the LLM.
5. The LLM returns either a final answer or one or more tool calls.
6. For each call, the agent routes it to the owning server using `tools/call`. The server middleware checks the token; the tool checks it again, applies policy, performs the operation and writes an audit record.
7. Successful results (or error text) are appended to the conversation. The loop repeats.
8. A final answer ends the run. If the step limit is reached first, the run ends with `status=max_steps`. Every run ends with a `run_end` trace event.

The model is free to choose the order and number of tool calls. The agent's only orchestration rules are tool routing, a step limit, and treating errors as tool results.

## Authorization in detail

Token claims used here: `sub`, `name`, `email`, `roles`, `groups`, `iss`, `aud`, `exp`, `iat`, `jti`.

CRM policy:

| Operation | Rule |
|---|---|
| Search contacts | Account is owned by the user, or the user has `sales_manager` |
| Get contact | Same |
| List opportunities | Opportunity is owned by the user, or `sales_manager`; an explicit account must itself be visible |
| Update stage | Opportunity is visible and the user is its owner with `sales_rep`, or has `sales_manager`; stage must be one of the six allowed values |

SharePoint policy: a document is visible when its ACL contains `user:<id>` or `group:<group>` for one of the user's groups. There is no role bypass in the reference; managers see a document through the `managers` group, not through a special case.

Two different failures:

- **Invisible or missing** → `not_found` to the model; the audit record says `not_visible` or `not_found`.
- **Visible but not editable** → the reference records `forbidden`. In the current seed, a caller who can see an opportunity but is not allowed to edit it is rare because visibility and edit rights mostly coincide; the code path exists for a future read-only sales role.

## Failure modes

| Failure | Current behaviour |
|---|---|
| Missing/invalid token | HTTP 401 before the MCP route; no tool runs |
| Token valid, record hidden | Tool returns `not_found`; audit decision `denied`, reason `not_visible` |
| Invalid tool arguments | MCP schema validation fails; the model receives an error text |
| Unknown tool name from the model | `unknown_tool` recorded; the error is returned to the model |
| MCP server unreachable | Opening the session fails; the run ends with `status=error` and a `run_error` trace event |
| Tool call transport failure | Caught by the client; returned to the model as an error; `status` can still be `ok` |
| Unexpected exception inside a tool | Audit decision `error`; the model sees a generic tool error |
| Provider failure (network, quota) | Run ends with `status=error`; `run_error` event |
| No final answer within `max_steps` | Run ends with `status=max_steps` |
| Upstream timeout | The HTTP client has a 30 s timeout; a tool-level timeout becomes an error result. No retries yet |

## Multi-user concurrency

- Every request has its own token and its own MCP sessions. Nothing in the transport is shared between users.
- The stores are process-local and mutated in memory. This is fine for a single-process demo, but two concurrent runs that write the same opportunity would not be transactional.
- The audit log is append-only JSONL with a per-process lock around each write. In production it would go to a central log store with access controls.
- There is no rate limiting, tenant isolation or quota enforcement in the reference.

## Deployment sketch for production

```mermaid
flowchart TB
    IdP["Identity provider (OIDC)"] --> FE["Frontend / workflow"]
    FE -->|"user token"| AG["Agent service"]
    AG -->|"token exchange / on-behalf-of"| GW["MCP gateway / auth"]
    GW --> CRM["CRM MCP service"]
    GW --> M365["SharePoint MCP service"]
    CRM --> CRMAPI["CRM API"]
    M365 --> Graph["Microsoft Graph"]
    AG --> LLM["LLM provider(s)"]
    AG --> OTEL["OpenTelemetry collector"]
    CRM --> OTEL
    M365 --> OTEL
```

Changes from the reference: separate services, OIDC validation with JWKS, per-server audience and scope, token exchange instead of forwarding a raw user token, real APIs with their own authorization, a database for state, and OpenTelemetry for spans and metrics.

## Evaluation of the design

- **Correctness of access control** is tested directly (unit tests on stores, HTTP 401, MCP-level denial, audit reason) and indirectly (eval `expected_denial` cases).
- **Tool selection** is measured against expected tool multisets. This is the metric that becomes meaningful with a live model.
- **Answer quality** is currently a small keyword check. An LLM-as-judge plus human review would be the next step.
- **Latency and cost** are recorded per call and aggregated per run/user/tool in the dashboard.

## What the architecture does not solve

- Semantic relevance of retrieval. Search is substring matching; production would use Graph search or a hybrid retrieval layer.
- Long conversations and memory. Each request is a fresh conversation with no history.
- Human-in-the-loop approvals for writes.
- Prompt-injection defences beyond "the server enforces permissions". See [security.md](security.md).
- Multi-tenancy and data residency.
