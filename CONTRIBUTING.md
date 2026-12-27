# Contributing to VetScribe

Thanks for contributing! VetScribe stays intentionally local-first, non-HIPAA, and easy for veterans and auditors to inspect.

1. **Zero real records:** Never commit real medical notes, service records, SSNs, claim numbers, phone numbers, or vault files (`~/vetscribe-vault`). Use synthetic demo data only in tests and screenshots.
2. **Self-help scope (38 CFR § 14.629):** Keep disclaimers clear — VetScribe is an organization and math utility, never legal advice, medical advice, or accredited representation.
3. **Strict local-only security:** Keep LLM endpoints restricted to loopback / private LAN addresses, preserve `0700` vault isolation and `no-store` caching, and keep frontend rendering DOM-only (zero `innerHTML` sinks).
4. **Delegate shared OCR/PDF logic to [`localscribe`](https://github.com/rivendale/localscribe)** whenever changes are domain-neutral.
5. **Run before opening a PR:**
   ```bash
   PYTHONPATH=src pytest -v
   ```
