# Security notes and threat model

This is a reference implementation, not a security-certified system. The purpose of this document is to make the trust boundaries and the remaining gaps explicit.

## Trust boundaries

```mermaid
flowchart LR
    U["User"] -->|"request, token"| A["Agent"]
    A -->|"tool call + user token"| S["MCP server"]
    S -->|"policy check"| D[("Data store")]
    D -->|"filtered result"| S
    S -->|"result"| A
    A -->|"prompt + filtered data"| L["LLM provider"]
    L -->|"tool calls"| A
```

The LLM and its outputs are untrusted. Tool descriptions and tool results are untrusted input. The agent process is trusted to forward the user's token, but not trusted to make authorization decisions. The MCP server is the policy enforcement point.

## Threats and mitigations

| Threat | Mitigation in this repository | Remaining gap |
|---|---|---|
| Prompt injection in a user message asks the model to read another user's data | Server-side identity and record-level checks; tools never accept a user id; hidden records return `not_found` | The model can still try; audit records the denial |
| Indirect prompt injection in a document or tool result instructs the model to take an action | System prompt treats tool results as data; writes are limited to a safe allowlisted operation; authorization is enforced server-side | A malicious document can still influence the model's next tool call. No dedicated prompt-injection defence |
| Effective service account bypasses per-user permissions | Per-request bearer token; no shared service account for user-data tools | The agent process holds the token during the request. Production should use short-lived, audience-bound tokens or token exchange |
| Token replay or theft | Short-lived tokens; expiry, issuer and audience validated; tokens are not written to traces | Demo HS256 secret, no revocation list, no TLS in this local demo |
| Existence oracle via error messages | Invisible records look exactly like missing records | Not eliminated at the UI layer if the UI has other hints |
| Cross-user leakage through shared session state | Stateless MCP transport; per-request identity; no shared cache | The in-memory stores are shared process state, fine for the demo but not a multi-tenant design |
| Malicious or compromised MCP server / tool poisoning | Only two trusted servers are configured; tool schemas are reviewed in code | No server allowlist, signing or version pinning in the reference |
| Destructive write by the model | Owner/manager check; the tool description says to update only when the user asks; all writes audited | No confirmation step, no idempotency key, no before/after record |
| Audit tampering | Append-only JSONL; per-process write lock; records include user, tool, decision, reason, trace id | Local file, no central immutability, no retention policy |
| PII or confidential values in traces | None; tool arguments include business data | Traces store raw arguments and would need redaction and retention in production |
| Denial of service / cost abuse | `max_steps`, single-tool-call loop, timeout on HTTP client | No rate limits, quotas, per-user budgets or max tool-call count per step |
| Tool argument injection (e.g. LDAP/SQL/URL) | Tools call typed store methods, not raw queries | Real integrations must parameterize and validate external identifiers |
| Over-broad tool results | Tools return the fields needed by the model | Some records include emails and amounts; a production policy should minimize fields |

## What the demo proves

- A caller without a token cannot reach the MCP servers (HTTP 401).
- A valid caller sees only records allowed by ownership or ACL rules.
- A direct request for a hidden document returns `not_found` and produces an audit denial (`not_visible`).
- The model's tool choice cannot change the identity used by the server.
- A write is allowed only for the opportunity owner or a manager, and it is audited.

## What it does not prove

- That the model cannot be influenced by a malicious document.
- That the real Microsoft Graph or CRM permissions match the local simulation.
- That the identity provider's tokens cannot be stolen or replayed.
- That concurrent writes are serializable.
- That traces are safe to retain.

## Production checklist

- [ ] OIDC with JWKS; no shared HMAC secret.
- [ ] Per-server audience; short-lived tokens; refresh and revocation strategy.
- [ ] Token exchange / on-behalf-of if the agent must act for the user.
- [ ] TLS everywhere; secrets from a vault; no default secret.
- [ ] Real authorization tests against the CRM and SharePoint tenants.
- [ ] Confirmation and idempotency for writes; audit before/after values.
- [ ] Input validation and parameterization for every external call.
- [ ] Rate limits, per-user budgets and cost ceilings.
- [ ] Redaction and retention for traces; access control on audit logs.
- [ ] Prompt-injection testing; separate "propose" and "execute" tool surfaces.
- [ ] Dependency and MCP-server supply-chain review.
- [ ] Centralized monitoring and alerting on denial spikes and tool error rates.
