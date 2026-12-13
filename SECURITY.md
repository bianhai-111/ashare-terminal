# Security Policy

## Supported Versions

| Version | Supported |
| :--- | :---: |
| `0.4.x` | ✅ |
| `< 0.4.0` | ❌ |

## Security Architecture

- **Local-First Binding**: The Web workbench (`--web`) binds strictly to `127.0.0.1` by default. Avoid exposing it directly to untrusted public networks without an authenticating reverse proxy.
- **Strict Read-Only GETs & CSRF Guard**: State-changing or metered API endpoints (such as `POST /api/audit/ai`) require `POST` and enforce same-origin local host checks (`Origin`/`Referer` validation).
- **Zero-`innerHTML` Frontend + CSP**: The Web UI sets strict HTTP security headers (`Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `COOP`, `CORP`) and builds all DOM nodes via safe `textContent` APIs without `.innerHTML`.
- **No Telemetry / No Secret Storage**: Optional LLM API keys (`DEEPSEEK_API_KEY` / `OPENAI_API_KEY`) are read purely from local environment variables and are never written to SQLite cache or returned in HTTP error responses.

## Reporting a Vulnerability

If you discover a security vulnerability (XSS, command injection, SSRF, header injection, secret leakage, etc.), please **do not** open a public issue with exploit details.

Instead, report it via GitHub Private Vulnerability Reporting (Security Advisories) on the repository, or contact the maintainer privately with:
1. Affected version and file/endpoint
2. Minimal reproduction steps
3. Suggested fix (if any)

We aim to acknowledge reports within 48 hours and release a patch promptly.
