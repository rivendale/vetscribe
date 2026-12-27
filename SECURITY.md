# Security Policy

VetScribe is a **100% local, single-user** desktop web app for organizing personal veteran notes, scans, and self-help claim preparation.

## Privacy & Threat Model
- **Zero cloud custody / not a HIPAA service:** No remote server receives, stores, or processes your documents. All files and SQLite records stay on your own computer (`~/vetscribe-vault` on macOS/Linux with mode `0700`; `%USERPROFILE%\vetscribe-vault` on Windows protected by user-profile ACLs).
- **Loopback-only binding:** Launchers bind uvicorn strictly to `127.0.0.1` (`validate_bind_host` permits only `127.0.0.1`, `::1`, `localhost`). `TrustedHostMiddleware` plus exact scheme/host/port `Origin` and `Sec-Fetch-Site` checks validate incoming HTTP requests.
- **Local-only LLM egress guard:** Optional LLM endpoints are restricted to loopback or literal RFC-1918 / IPv6 ULA private LAN addresses with redirects disabled and URL credentials forbidden.
- **Strict browser hardening:** `default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'`, `Cache-Control: no-store` on `/api/*`, and DOM-only rendering with zero `innerHTML` sinks.
- **Privacy-safe calendar exports:** Default `.ics` appointment downloads use generic `SUMMARY:VA Appointment` and omit care type and visit notes (clinic name and phone are included unless edited out).
- **Self-help notice (38 CFR § 14.629):** Not legal advice, medical advice, or accredited VA representation.

## Reporting a Vulnerability
Please open a private GitHub Security Advisory on `rivendale/vetscribe` (or contact the maintainers privately if advisories are not yet enabled). Never attach real medical records, SSNs, or claim numbers to public issues.
