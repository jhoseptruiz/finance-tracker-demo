# Finance Tracker (demo)

> **Demo repository.** A runnable version of a personal-finance app I built and run for my
> family. It uses only anonymized sample emails: names, account numbers and amounts were
> replaced with fake values. Deployment, real connectors' credentials and family data are not
> included.

Chilean banks email you after every card purchase or transfer, but they don't give you an API.
This app reads those emails, turns each one into a transaction with a **local** AI model (no
data leaves the machine), and shows a mobile-first budget app for each family member.

<!-- TODO: add screenshots: docs/screenshots/home.png, movements.png, inbox.png -->

## What it does

- **Email reader:** pulls bank notification emails from Gmail (read-only), checks they really
  come from the bank (sender allow-list + DKIM), and extracts amount, date, merchant, type and
  account. Known formats use deterministic templates; new formats go to a local LLM (Ollama).
- **Guard-railed AI:** the model has no tools and must answer with a fixed JSON schema, and
  every value it returns must appear verbatim in the email, which blocks prompt injection from
  email content. Deterministic rules then fix what the model can't know.
- **Duplicate detection:** the same payment often arrives as two different emails.
- **Credit-card statements:** reads the password-protected PDF statement and keeps only the
  totals, never the PDF.
- **Budget:** each income is split by the user's percentages (needs, fun, savings), with a
  "who owes me" view for purchases made for other people.
- **Learning by example:** classify a merchant once and new transactions from it follow.
- **Review inbox:** anything the app is unsure about waits for a person to confirm.
- **PWA** with Google sign-in behind Cloudflare Access in production.

## Security

This app holds read access to people's email, so it was built as if it would be attacked:

- Refresh tokens and quarantined emails encrypted with AES-256-GCM, key kept outside the database.
- Full emails are never stored; failed reads are quarantined encrypted for 7 days, then deleted.
- No bank passwords or scraping, by design.
- Fail-closed config: the API refuses to start without Cloudflare Access unless it's explicitly
  turned off for local development.
- Session cookies are `__Host-`, `HttpOnly`, `Secure`, `SameSite`, with idle and absolute expiry.
- Container runs as non-root, base image pinned by digest, dependencies installed with
  `--require-hashes`.
- CI runs gitleaks, Ruff, the test suite with coverage, Semgrep, Bandit, pip-audit, Trivy,
  hadolint, an OWASP ZAP baseline scan against the running app, and generates an SBOM.
- A pre-commit hook and a CI step block Chilean RUTs and real account numbers from the repo.

## Stack

Python 3.12, FastAPI, SQLite, httpx, PyJWT, cryptography, pypdf, Ollama (local LLM),
vanilla JavaScript PWA, Docker, GitHub Actions, uv.

## Run it

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run python scripts/demo_servidor.py
```

Open <http://localhost:8000/demo>. It builds a throwaway database from the sample emails in
`tests/fixtures/` and signs you in as the demo user. The sample dates are moved so the latest
transactions fall in the current month. Nothing connects to Gmail.

## Tests

```bash
uv run pytest -m "not ia"
```

161 tests cover the email reader (templates, AI responses replayed from recordings,
authenticity, duplicates), budgeting and classification, the API, sessions and security
headers, and regression cases from real (anonymized) emails. They run without Ollama.

## Repository layout

```
finanzas/
  lector/        email pipeline: authenticity → template or AI → rules → duplicates → save
  conectores/    Gmail (OAuth, read-only) and Notion import
  api/           FastAPI app, Google sign-in, sessions, security headers, PWA in estatico/
  presupuesto.py budget and "who owes me"
  clasificacion.py expense classes and learned rules per merchant
  cripto.py      AES-256-GCM encryption
scripts/
  demo.py              builds the demo database from the fixtures
  demo_servidor.py     runs the app locally with the demo data
  anonimizar.py        how the sample emails were anonymized (consistent, salted, irreversible)
  revisar_datos_personales.py  the check that keeps personal data out of git
tests/           pytest suite and anonymized fixtures
```

Code and comments are in Spanish, since the app is used in Chile.

## What I learned

- An LLM is useful for messy inputs, but the trustworthy part is everything around it:
  schemas, verbatim checks, deterministic rules and a human review queue.
- Treating email content as hostile input (spoofed senders, prompt injection) changes the design.
- Anonymizing real data for tests takes real work, but it lets the test suite run in public CI.

## Author

Jhosept Ruiz, Computer Engineering, Universidad del Bío-Bío.
