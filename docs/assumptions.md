# Provenance and assumptions

This repository is a **clean-room reference implementation** of the design behind my CNAM/CEDRIC internship project: an LLM assistant connected to enterprise tools through self-hosted MCP servers.

The original repository, prompts, tenant configuration, records, documents, agent traces, evaluation set and results are covered by a confidentiality agreement and are not included. No original code or data was copied into this repository. All names, companies, records and documents are synthetic.

## What the internship record confirms

From the project's CV entry:

- LLM assistants and low-code automation workflows were deployed.
- Self-hosted MCP servers were designed with FastAPI.
- The MCP servers connected agents to the CRM and Microsoft 365 / SharePoint.
- Per-user access permissions were implemented.
- Agent traces, test datasets and quality/cost dashboards were part of the work.

## What this repository rebuilds

- The MCP boundary: two servers, tool discovery and tool calls over Streamable HTTP.
- FastAPI hosting and the per-request authentication boundary.
- Record-level authorization for CRM records and item-level ACLs for documents.
- The agent loop and the provider boundary.
- Traces, audit records and a dashboard.
- A small evaluation harness and test set.
- A sanitized dataset, because the real one cannot be shown.

## What is missing

- The original code, prompts and system instructions.
- The real CRM endpoints and Microsoft Graph integration.
- The real tenant, users, permissions and documents.
- The low-code workflow definitions and the platform they ran on.
- The original test dataset, traces, dashboards and measured results.
- Any number quoted from the internship in a presentation.

## Reference choices that are not claims about the original system

These are engineering choices made to make the reconstruction runnable with no credentials:

| Area | Choice in this repository |
|---|---|
| Language and web stack | Python 3.11+, FastAPI, Uvicorn |
| MCP SDK | MCP Python SDK 2.x, Streamable HTTP, stateless, JSON responses |
| Agent loop | Hand-written loop, no agent framework |
| LLM access | Provider interface; OpenAI-compatible live provider; deterministic scripted provider |
| Authentication | Demo HS256 JWTs minted locally; production would use OIDC/JWKS |
| Identity propagation | Bearer token forwarded per request; production could use token exchange / on-behalf-of |
| Authorization | Local ownership and ACL rules; production would integrate CRM security roles and Graph permissions |
| Persistence | In-memory CRM and document stores seeded from JSON |
| Telemetry | JSONL traces and audit records; production would use OpenTelemetry plus a backend |
| Cost | Illustrative price table in `data/pricing.json` |
| Evaluation | Seven synthetic cases and simple keyword/tool checks |
| Process view | A trace-to-event-log exporter as an extension for process analysis |

## Rules used while reconstructing

1. Do not copy or paraphrase real client records, document contents, tenant identifiers or credentials.
2. Do not reproduce internal endpoints or hostnames.
3. Do not present reconstruction choices as facts about the original deployment.
4. Keep every component small enough to explain without notes.
5. Prefer a design that makes the security boundary visible over a feature-complete demo.
