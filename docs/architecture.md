# Architecture

The service has an API, an agent loop, two MCP servers and one SQL database. The API and the MCP servers share one process in local use. You can also run the API as a separate process with `ASSISTANT_MCP_BASE_URL`.

## Request flow

1. A client sends an OIDC token to `POST /api/v1/chat`.
2. The API checks the token and loads the user from the database. It checks the rate limit and reserves the daily model budget. It stores the user message.
3. The agent loop logs a run and opens one MCP session per server with the same user token.
4. The model gets the question, the tool schemas and recent history.
5. The agent checks each tool call. The server checks the token, user access and tool rate limit.
6. Tool results go back to the model. The final answer, tool spans, token counts and cost are stored.
7. The API returns the run and any pending approvals.

## Main files

- `api.py` holds the HTTP routes.
- `agent.py` runs the model loop.
- `server.py` hosts the MCP servers.
- `crm.py` holds research CRM rules and queries.
- `sharepoint.py` holds document ACL checks.
- `approvals.py` handles funding stage proposals.
- `auth.py` checks tokens and loads users.
- `schema.py` and `db.py` hold database code.
- `tracing.py` stores runs, spans and audit records.
- `evaluation.py` runs the eval set.

## Access rules

- Researchers see the CRM records they own.
- Research managers see all CRM records.
- Support and admin users see no CRM records by default.
- Document access comes from user or group ACLs.
- The API lets a user see only their own conversations, runs and approvals.
- Hidden records look missing. The audit log holds the true reason.
- The model can propose a funding stage change. The user must confirm it.

## Data

- Users, groups and memberships.
- Organisations, contacts and funding opportunities.
- Documents and document ACLs.
- Approvals, conversations, messages, runs, spans, audit and cost reservations.

## Diagram

![Architecture](architecture.svg)

## Limits

The diagram shows the main calls. It does not show every retry or limit. See `security.md` and `operations.md` for the controls and the gaps.
