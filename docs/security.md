# Security

The API, the MCP servers and the database are separate trust points. The model is not trusted.

## Checks

- Auth uses OIDC and JWKS in production. Development uses short-lived HMAC tokens. Production refuses dev auth.
- The token proves the user. Roles and groups come from the database.
- Each MCP tool checks the token, the user and the data rule. Tool input has no user id.
- Hidden records return `not_found`. The audit log stores the real reason.
- Admin can manage users, groups and ACLs. Admin has no data access by default.
- A funding stage change needs a proposal and a user confirmation. The write checks access again and rejects a stale stage.
- Approval, user, group, ACL and conversation writes store their audit record in the same transaction.
- Chat and tool rate limits are per user. The daily model budget uses database reservations.
- Tool results and documents are untrusted data. The system prompt tells the model this. The server still enforces access.
- Spans and audit records hide sensitive keys and email addresses. They do not store document content.
- Health, readiness and metrics are public. Other API routes need a bearer token.
