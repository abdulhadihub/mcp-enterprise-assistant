# Optional integrations

The checked build needs no paid key or external account. Tests and the scripted demo run offline.

| Feature | Free option | What you set |
|---|---|---|
| Live model | Local Ollama, llama.cpp or vLLM | Base URL, model name and a dummy key |
| Live model | Free-tier OpenAI-compatible provider | Base URL, key and model name |
| OIDC | Local Keycloak or a free OIDC provider | Issuer, JWKS URL and audience |
| PostgreSQL | Local PostgreSQL | `ASSISTANT_DATABASE_URL` |
| Metrics | Local Prometheus and Grafana | Scrape `/metrics` |
| Microsoft 365 | CNAM or a developer tenant | App registration, Graph permissions and admin consent |
| CRM | HubSpot free or Salesforce Developer Edition | Account, API or OAuth details |

## Local model

```bash
ollama pull llama3.1:8b
export ASSISTANT_LLM_PROVIDER=openai
export OPENAI_BASE_URL=http://127.0.0.1:11434/v1
export OPENAI_API_KEY=ollama
export ASSISTANT_MODEL=llama3.1:8b
```

DeepSeek is supported but paid. No DeepSeek key is required.

## Microsoft 365 and SharePoint

The code has no Graph connector. The local document store is the current backend. A live connector needs an Entra app registration, delegated Graph permissions and tenant admin consent. Use a test site with synthetic documents. The CNAM email is only useful if the CNAM tenant lets you register an app and an admin grants consent.

## Real CRM

The code has no live CRM connector. A connector needs a free CRM account, API or OAuth credentials, and new adapter and test code.

## OIDC

Set `ASSISTANT_AUTH_MODE=oidc`, the issuer, the JWKS URL and the audience. A browser login is not included. Use a bearer token from your client or automation.
