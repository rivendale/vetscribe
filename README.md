# VetScribe

A **100% local, privacy-first** self-help tool for veterans to:
1. Transcribe handwritten injury notes, symptom journals, C&P exams, and buddy statements into **verifiable dual-layer searchable PDFs** (original scan intact + embedded `Ctrl+F` text layer + optional verification appendix).
2. Audit verified transcripts and current service-connected ratings against an offline public **38 CFR Part 4** catalog using **deterministic VA math** (38 CFR § 4.25 combined ratings, § 4.26 bilateral factor with veteran-favorable exclusion, § 4.16(a) TDIU screen, § 3.350(i) SMC-S screen) and an optional **local-only LLM**.
3. Track **Intent-to-File (`VA Form 21-0966`)** 1-year countdown, **MISSION Act 20/28-day** appointment wait standards, privacy-safe **`.ics` calendar exports**, condition evidence matrix, symptom/flare-up diary → **`VA Form 21-4138` draft**, and printable VA Visit Cheat Sheets.

> **Important Notice (38 CFR § 14.629 / Non-HIPAA Self-Help):** VetScribe is an open-source, MIT-licensed local organization utility provided AS-IS. It is **not** a hosted service, **not** a HIPAA Business Associate, and **not** legal advice, medical advice, or accredited VA representation. Bring verified PDFs and prep packets to an accredited VSO (DAV, VFW, American Legion, county VSO) or VA-accredited attorney/claims agent before filing.

![VetScribe local web UI showing the 5-tab workflow, offline 38 CFR Part 4 mapper, and self-help notice](docs/vetscribe-ui.png)

## Privacy Architecture
- **Vault isolation:** All scans, transcripts, PDFs, and SQLite data live strictly outside this repository at `~/vetscribe-vault` (`%USERPROFILE%\vetscribe-vault` on Windows; override via `VETSCRIBE_VAULT_DIR`), created with `0700` owner-only permissions on macOS/Linux; on Windows, protected by user-profile ACLs. SQLite uses `PRAGMA secure_delete = ON`.
- **Local-only egress guard:** Optional LLM endpoints are restricted to loopback (`127.0.0.1`, `localhost`, `::1`) or RFC-1918 private LAN/WSL2 bridge addresses with redirects disabled and URL credentials forbidden.
- **Zero-cloud fallback:** Works completely offline without any LLM via `tesseract` OCR + deterministic offline 38 CFR Part 4 matching.
- **Hardened local web UI:** Binds to `127.0.0.1` only, enforces strict Content Security Policy (`default-src 'self'; script-src 'self'`), `no-store` caching on `/api/*`, and DOM-safe rendering with zero `innerHTML` sinks.

## 60-Second Quick Start

**Prerequisites:** Python 3.11+, Git (for the pinned `localscribe` dependency), and optional Tesseract OCR for offline CPU fallback.

- **Windows (double-click):** `scripts\launch-windows.bat`
- **macOS (double-click):** `scripts/launch-macos.command`
  - *If downloaded as a ZIP:* run `chmod +x scripts/launch-macos.command` once in Terminal.
  - *If Gatekeeper blocks first launch (macOS 15+):* open **System Settings → Privacy & Security → Open Anyway**.
- **Linux / WSL2:**
  ```bash
  python3 -m venv .venv && . .venv/bin/activate
  pip install -e .
  bash scripts/run-local.sh
  # Opens http://127.0.0.1:8765 (vault at ~/vetscribe-vault)
  ```

> **Upgrading from a custom vault path?** Set `VETSCRIBE_VAULT_DIR=/path/to/your-vault` before launching, or move your existing folder to `~/vetscribe-vault` with VetScribe stopped so your saved records and Intent-to-File countdown stay visible.

## Optional: Connect Local Ollama / LM Studio (Better Handwriting Accuracy)

```bash
ollama pull qwen2.5vl:7b   # Handwriting & scan transcription (vision)
ollama pull qwen3:8b       # Evidence synthesis & 21-4138 draft helper (text)
```

Point **Local LLM Setup** at `http://127.0.0.1:11434/v1` (or your WSL2 host bridge IP `http://<wsl-host-ip>:11434/v1`). Public URLs and arbitrary DNS hostnames are blocked.

## Core Library & Official References

- **Shared OCR & Security Core:** Delegates local-only endpoint/vault guards, dual-layer searchable PDF rendering, and vision-LLM/Tesseract OCR transport to public MIT-licensed **[`rivendale/localscribe`](https://github.com/rivendale/localscribe)** (pinned by commit SHA in `pyproject.toml`).
- **Official Public Regulations:** Always verify current rating criteria on [eCFR Title 38](https://www.ecfr.gov/current/title-38) and official VA forms on [VA.gov](https://www.va.gov/find-forms/).

## Testing

```bash
PYTHONPATH=src pytest -v
```

## Contributing & Security

- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [MIT License](LICENSE)
