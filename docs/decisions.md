# Design decisions

Short records of the choices that matter. These are reconstruction decisions; they are not claims that the original implementation made the same choices.

## ADR-1: Use MCP rather than giving the agent direct API clients

**Context.** The agent needs CRM and document capabilities, each with its own API shape, credentials and access rules. A single client could call both APIs directly.

**Decision.** Expose each system as a separate MCP server; the agent discovers tools at runtime and calls them over the protocol.

**Why.**

- One contract for every integration: tool discovery, schemas, errors and calls.
- The integration owns its authorization policy; the agent does not.
- Servers can be deployed, versioned and tested independently.
- Adding a capability does not require changing the agent's prompt with API details.

**Consequences.**

- An extra network hop and a protocol version to manage.
- Errors cross a process boundary and need a clear mapping.
- Tool descriptions must stay accurate; the model only knows what it is told.
- For a single, trivial function in one application this would be over-engineering.

## ADR-2: A hand-written agent loop, not an agent framework

**Context.** A framework would provide message types, retries, streaming, parallel tool calls and state management.

**Decision.** Keep the loop explicit: list tools, send the conversation, execute the returned calls, append the results, repeat until a final answer or the step limit.

**Why.**

- The control flow is the part an interviewer and a debugger need to understand.
- Every step emits a trace event; nothing is hidden in framework internals.
- The tool boundary is a protocol, so a framework could be added later without changing the servers.

**Consequences.**

- No built-in retries, streaming, parallel tool calls or structured memory.
- The provider adapter and message conversion are ours to maintain.
- The loop is deliberately short (~150 lines) and tested end to end.

## ADR-3: Authorization is enforced by the MCP server, never by the prompt

**Context.** The model's instructions can say "only show records belonging to the user", but instructions are not an access control.

**Decision.** The user's bearer token travels with each MCP request. The transport validates it, and every tool validates it again, derives the user from it, and applies record-level policy. Tool arguments never include a user id.

**Why.**

- Prompt injection must not be able to widen data access.
- A tool can be called by any client, not only our agent; the check has to sit next to the data.
- The audit record can attribute every allow/deny to a real principal.

**Consequences.**

- Each server carries policy code and must be kept in sync with the system of record.
- The agent process handles the user's token. A production design would prefer short-lived, audience-bound tokens or a token exchange so the agent is not a long-lived credential holder.
- User identity in the demo comes from a local JWT secret, not a real identity provider.

## ADR-4: Hidden records return `not_found`, not `forbidden`

**Context.** Returning "forbidden" confirms that a record exists.

**Decision.** A record outside the caller's visibility is indistinguishable from a record that does not exist. The real reason is kept in the audit log.

**Why.** It removes an existence oracle that can be used to probe for records.

**Consequences.** A user cannot tell "wrong id" from "you do not have access" unless they ask an administrator. The audit log is the place to investigate.

## ADR-5: Stateless Streamable HTTP with per-request authentication

**Context.** Streamable HTTP can keep a server-side session and bind identity to it.

**Decision.** Run the MCP servers in stateless mode with JSON responses.

**Why.**

- No session state to expire or leak between users.
- Horizontal scaling does not require sticky sessions.
- Every request is authenticated and authorized from its token.

**Consequences.**

- The token must be present on every request.
- No server-side session continuity or resumable streams.
- For a long-lived interactive session, stateful mode may be more efficient.

## ADR-6: Two MCP servers in one FastAPI process for the demo

**Context.** The original environment had its own deployment. A demo should start with one command.

**Decision.** Mount the CRM and SharePoint MCP apps behind one FastAPI process, each with its own tool namespace and its own session manager. The server boundary is still real: tools are registered on different MCP servers and the agent opens a separate MCP session to each.

**Why.** It keeps the quickstart simple without collapsing the protocol boundary.

**Consequences.** The two servers share a process and a JWT secret. Production would deploy them separately, with separate scopes and audiences.

## ADR-7: A deterministic provider for tests and the offline demo

**Context.** CI and a reviewer without an API key should still see the whole stack run.

**Decision.** Ship a scripted provider that replays a plan per case; keep an OpenAI-compatible provider for live runs.

**Why.** Reproducible traces, no network flakiness, no cost, and the same HTTP/MCP path is exercised.

**Consequences.** Scripted evaluation numbers prove the plumbing, not model quality. The eval output says so explicitly. Model-quality claims require a live run.

## ADR-8: JSONL traces and audit records

**Context.** An observability backend is infrastructure the demo does not need.

**Decision.** Append JSONL events for the agent and the servers, joined by a trace id, and build a static HTML dashboard from them.

**Why.** Zero dependencies, human-readable, easy to inspect in a code review, enough to answer "what happened in this run?"

**Consequences.** No sampling, retention, redaction or distributed tracing. Tool arguments are stored as-is. Production would emit OpenTelemetry spans with a redaction policy and a retention policy.

## ADR-9: In-memory stores seeded from JSON

**Context.** The reference must run offline with synthetic data.

**Decision.** Load users, CRM records and documents from JSON into memory at process start; writes mutate memory only.

**Why.** One command, fresh state per launch, no database or migrations.

**Consequences.** State is lost on restart and is not shared across workers. This is a demo substitute, not a persistence design.

## ADR-10: No confirmation step for writes in the reference

**Context.** The assistant can change an opportunity stage when the user explicitly asks.

**Decision.** Keep one write path and audit it, but do not implement a second confirmation round in this reference.

**Why.** It keeps the write authorization logic visible and testable.

**Consequences.** This is a gap for production: a prompt-injected document could in principle steer the model toward a write. A production design should separate "propose a change" from "execute a change", require an explicit user confirmation, add idempotency keys and record before/after values. The threat model calls this out.
