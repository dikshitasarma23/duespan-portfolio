# Duespan

Duespan is a full-stack simulator for a fixed-rate INR personal loan. It follows the full loan lifecycle from application and staff underwriting through funding, repayment, reconciliation, and closure. All identities and money movements are synthetic.

The central engineering problem is keeping loan state and accounting correct when a financial operation is retried, runs concurrently, or is interrupted. If the simulator commits a transfer and the worker stops before posting it, a restarted worker can recover the original transfer and book its financial effects once.

## At a glance

- **PostgreSQL enforces the accounting boundary.** Journals balance in integer paise, booked lines are append-only, and unique economic references prevent duplicate booking.
- **Django owns decisions and writes.** The modular monolith stores reproducible affordability assessments, enforces role and object permissions, and coordinates loan changes with financial postings and audit records.
- **Settlement evidence commits independently.** A separate worker process checks authoritative simulator evidence before funding or crediting a repayment.

Start with the [architecture](#system-architecture) or [run the demo](#run-locally). The linked [hosted run](https://github.com/dikshitasarma23/duespan-portfolio/actions/runs/47571656029) passed 65 PostgreSQL tests.

## Application screenshots

These are captures of the running application with synthetic records. Click either image for the full capture.

| Borrower loan statement | Auditor journal detail on mobile |
| --- | --- |
| [![Borrower view with a dated amount due and an installment schedule](docs/screenshots/borrower-loans.png)](docs/screenshots/borrower-loans.png) | [![Auditor view showing exact debit and credit lines](docs/screenshots/audit-journal-mobile.png)](docs/screenshots/audit-journal-mobile.png) |

## Table of contents

- [Features by role](#features-by-role)
- [Loan lifecycle](#loan-lifecycle)
- [System architecture](#system-architecture)
- [Technology stack](#technology-stack)
- [Project structure](#project-structure)
- [Database and accounting](#database-and-accounting)
- [Concurrency and recovery](#concurrency-and-recovery)
- [API overview](#api-overview)
- [Run locally](#run-locally)
- [Security design](#security-design)
- [Testing and CI](#testing-and-ci)
- [Deployment architecture](#deployment-architecture)
- [Known limitations](#known-limitations)
- [Future improvements](#future-improvements)

## Features by role

| Role | What the workspace supports |
| --- | --- |
| Borrower | Draft and submit an application, read assessment explanations, review and accept an offer, inspect the repayment schedule, and submit a permitted full or partial payment against installments already due. Receipts show confirmed allocations. |
| Underwriting reviewer | Claim an application, inspect frozen evidence and affordability reasons, and record a decision with a rationale within the policy’s eligibility rules. |
| Operations | Authorize simulated disbursement, inspect pending and confirmed transfers, investigate statement-to-ledger discrepancies, and record or escalate exception evidence. |
| Auditor | Browse scoped activity and read-only journal evidence, including references, accounts, and individual debit and credit lines. |

## Loan lifecycle

1. **Apply and assess.** Submission freezes the requested principal, income, obligations, and product and policy versions. The affordability evaluator checks inputs and product bounds, then compares existing monthly obligations plus the largest proposed installment against monthly income. It stores a result and reason codes. The reviewer records the staff decision.
2. **Accept an offer.** An approval produces fixed terms. Acceptance checks the borrower, offer identity, terms version, revision and expiry. A successful acceptance creates a loan awaiting disbursement.
3. **Fund and activate.** An operations user authorizes funding. The worker verifies the simulator transfer before posting the disbursement, creating the installment schedule, and activating the loan in one application transaction.
4. **Service.** A confirmed repayment applies to the oldest due installment first, allocating interest before principal within each installment. A partial repayment leaves the remainder due. The loan view distinguishes amounts due or overdue from outstanding principal.
5. **Reconcile and close.** The worker matches independent statement evidence to operations and postings. Closure requires zero receivables, a complete reconciled statement cutoff covering the loan’s movements, and no unresolved operation or exception attributable to the loan.

[Affordability evaluator](backend/origination/affordability.py) · [Demo walkthrough](docs/DEMO.md)

## System architecture

```mermaid
flowchart LR
    Browser["Browser"] -->|"HTTPS · one origin"| Caddy["Caddy"]
    Caddy -->|"UI routes"| Next["Next.js"]
    Caddy -->|"/api/v1/*"| API["Django REST API"]
    Worker["Django settlement worker · separate process"]
    subgraph PG["Shared PostgreSQL 18 instance"]
        App[("Application data · queue · ledger")]
        Rail[("Simulator schema")]
    end
    API -->|"Runtime connection"| App
    Worker -->|"Worker connection"| App
    Worker -->|"Simulator connection · independent commit"| Rail
```

Caddy serves Next.js and routes API calls to Django under one HTTPS origin. Django is a modular monolith with origination, ledger, and settlement modules. The separate worker process calls Django services directly and uses PostgreSQL to claim durable work.

The simulator writes to its own schema through a separate database connection and role, and commits independently of the application. That lets a test stop the worker after the simulator commits but before the application posts the journal, then verify recovery on restart. Both components share one PostgreSQL instance, so the simulation does not reproduce independent database or infrastructure failures.

[Architecture and design decisions](docs/ARCHITECTURE.md)

## Technology stack

| Layer | Stack |
| --- | --- |
| Web | Next.js 16 App Router, React 19, TypeScript 5.9 and Node.js 24 |
| API and worker | Python 3.13, Django 5.2, Django REST Framework 3.18 and psycopg 3.3 |
| Data | PostgreSQL 18 with Django migrations and SQL constraints, triggers and posting functions |
| Runtime | Docker Compose, Caddy 2, and Gunicorn in the deployment rehearsal |
| Verification | Django’s test runner with PostgreSQL, Playwright and axe-core, GitHub Actions, Gitleaks, npm audit and pip-audit |

Exact application dependency versions are recorded in the [backend requirements](backend/requirements.txt) and [frontend lockfile](frontend/package-lock.json).

## Project structure

```text
backend/
  duespan/              Settings, URL routing and HTTP errors
  origination/          Identity and scope, assessments, decisions and offers
  ledger/               Accounts, journals and posting constraints
  settlement/           Operations, simulator, servicing and reconciliation
frontend/
  app/                  App Router pages and role-scoped UI
  browser/              Playwright workflow and accessibility checks
infra/
  db/                   PostgreSQL role and simulator provisioning
  deployment/           Rehearsal proxy, bootstrap and smoke check
  Caddyfile             Local HTTPS routing
scripts/                Local environment setup and verification utilities
docs/                   Technical contracts, demo guide and screenshots
.github/workflows/      Hosted verification
compose.yaml            Local application stack
compose.rehearsal.yaml  Isolated deployment rehearsal
```

## Database and accounting

| Record family | What it preserves |
| --- | --- |
| Application, submission, assessment, decision and offer | Editable drafts alongside frozen evidence, review decisions and exact offered terms |
| Loan and installment | Accepted terms, lifecycle state, due dates and scheduled principal and interest |
| Command receipt, operation and work item | Original request identity, durable settlement intent, simulator identity and worker lease |
| Account, journal and journal line | Scoped financial postings with immutable booked lines and a unique economic reference per journal |
| Statement movement, reconciliation run, match and exception | Independent evidence, cutoff coverage, matched postings and unresolved differences |

All stored monetary amounts are integer paise. The amortization calculation uses decimal arithmetic and rounds to paise. The last installment absorbs principal rounding so the scheduled principal equals the accepted principal.

For a confirmed **₹12,000 disbursement**, the journal debits loan principal receivable and credits simulated cash by **1,200,000 paise** each. A confirmed repayment debits simulated cash and credits interest and principal receivables according to the installment allocation. Verified inbound cash that cannot be matched is credited to unapplied receipts in suspense. That posting preserves the cash evidence without crediting a borrower’s balance.

PostgreSQL ACID transactions bind each application-side posting to its state changes and audit evidence. Deferred constraints check journal balance at transaction end, unique economic references reject duplicate booking, and triggers and database privileges protect booked history. Domain services also enforce eligibility, expected revisions, evidence matching, allocation rules and closure guards. [Data and ledger contract](docs/LEDGER.md)

## Concurrency and recovery

1. **Save intent.** Django records the command and work item in the same transaction. Retrying with the original idempotency key and matching request fingerprint recovers its outcome. A conflicting payload cannot reuse that key as a new command.
2. **Claim work.** A worker uses `SELECT FOR UPDATE SKIP LOCKED` and commits a time-limited lease. Consequential updates also lock the affected loan or application row.
3. **Obtain evidence.** The worker queries or submits to the simulator using the original operation ID. The simulator commits via its own PostgreSQL connection. A request accepted for processing can still be pending or uncertain.
4. **Apply once locally.** The worker locks and rechecks the loan, operation and lease. It validates settlement evidence and atomically books the journal, applies the loan or installment changes, and records the audit event.

If the worker dies between steps 3 and 4, a worker can reclaim the expired lease and read the committed simulator movement by its original ID. The same operation identity protects the simulator transfer, while the journal’s economic reference protects application posting. Missing or conflicting evidence stays visible for investigation.

Reconciliation captures an independent statement cutoff, validates coverage, and compares references, positions, direction, accounts, currency and amounts. Missing, duplicate, unmatched or conflicting evidence is surfaced as exceptions. The cutoff and unresolved exceptions feed the loan closure guard. [Settlement, reconciliation and recovery](docs/SETTLEMENT.md)

## API overview

The JSON endpoints use the `/api/v1` prefix. Routes in the table are relative to that prefix.

| Area | Representative endpoints |
| --- | --- |
| Session | `GET /session`, `POST /session/login`, `POST /session/logout` |
| Origination | `GET /applications`, `POST /applications`, `POST /applications/{id}/submit` |
| Underwriting and offers | `GET /review-queue`, `POST /applications/{id}/claim`, `POST /applications/{id}/decision`, `POST /applications/{id}/accept` |
| Servicing | `GET /loans/{id}`, `POST /loans/{id}/disbursements`, `POST /loans/{id}/repayments`, `GET /loans/{id}/receipts/{receipt_id}` |
| Recovery and evidence | `GET /operations/{id}`, `GET /command-outcomes/{command}`, `GET /reconciliation/runs`, `GET /reconciliation/exceptions`, `GET /audit/events`, `GET /audit/journals/{id}` |

The client bootstraps session and CSRF state with `GET /session` and sends `X-CSRFToken` on unsafe requests. Business commands take a UUID `Idempotency-Key`. Commands that update versioned records check `expected_revision`. A financial `202 Accepted` means the operation was durably queued. The operation endpoint reports the actual settlement state. [API and error contracts](docs/API.md) · [URL definitions](backend/duespan/urls.py)

## Run locally

Install Git, PowerShell 7, and Docker with the Compose plugin and a running Docker engine. Compose builds the Node.js and Python environments.

```powershell
git clone https://github.com/dikshitasarma23/duespan-portfolio.git
cd duespan-portfolio
./scripts/init-local.ps1
docker compose up -d --build --wait
```

The initializer creates an ignored `.env` with local secrets. Compose initializes PostgreSQL roles, applies migrations, seeds demo users, and starts the API, UI, worker, and HTTPS router. Open [https://localhost:8443](https://localhost:8443). If the browser does not trust Caddy’s local CA, copy its public certificate and import it into a local development browser or trust store.

```powershell
docker compose cp router:/data/caddy/pki/authorities/local/root.crt ./duespan-local-ca.crt
```

Use `borrower-a`, `reviewer-a`, `operations-a`, or `auditor-a`. The local `DUESPAN_FIXTURE_PASSWORD` value in your ignored `.env` is shared by the synthetic accounts. Keep the password out of command output and version control. [Demo walkthrough](docs/DEMO.md)

Use `docker compose ps` to check the stack and `docker compose stop` to stop it while retaining its data.

## Security design

- **Same-origin Django sessions.** Secure, HttpOnly, host-only session cookies use SameSite=Lax. Django checks CSRF on unsafe browser requests. Login rotates the session and CSRF token. Caddy supplies trusted proxy headers, and the local HTTPS ingress binds to loopback.
- **Server-side authorization.** Django checks current grants and scope alongside ownership, reviewer assignment and relevant lifecycle guards. Role-scoped response projections limit the evidence each workspace receives. Auditor views are read-only.
- **Shared login throttling.** PostgreSQL-backed counters synchronize across Django processes. Database roles separate API runtime, worker, migration, simulator access and ledger ownership. Runtime cannot mutate posted history directly or access the simulator schema.

[Security boundaries](docs/SECURITY.md)

## Testing and CI

Run the Django suite against isolated PostgreSQL test databases after starting the local stack.

```powershell
docker compose run --rm --no-deps migrate python manage.py test -v 2
```

To run the frontend checks directly, use Node.js 24.

```powershell
cd frontend
npm ci
npm run typecheck
npm run build
```

The [hosted verification run](https://github.com/dikshitasarma23/duespan-portfolio/actions/runs/47571656029) passed **65 Django/PostgreSQL tests**, migration checks, TypeScript, and the Next.js production build. The Python and npm audits reported no known vulnerabilities, and the Git history scan found no leaks in that run. Tests cover concurrent commands, ledger permissions, shared login throttling, crash recovery, reconciliation, and closure. Browser checks run separately using Playwright against a disposable Compose stack, with workflow and accessibility coverage. [Verification commands and browser setup](docs/VERIFICATION.md) · [CI workflow](.github/workflows/ci.yml)

## Deployment architecture

The repository includes a local [deployment rehearsal](compose.rehearsal.yaml) with Caddy ingress, Next.js, Gunicorn serving Django, PostgreSQL on persistent storage, and a long-running settlement worker. A one-shot migration service runs separately from the app runtime, and the rehearsal isolates the database network. The application is available as a local synthetic demo. There is no hosted application deployment in this repository, and the CI workflow has no deployment job.

## Known limitations

- One fixed-rate INR product and synthetic identities. There are no live lending, identity verification, credit bureau or payment provider integrations.
- Repayment applies to amounts already due. Early payoff, restructuring and collections are outside the implemented lifecycle.
- The shared PostgreSQL instance is a single point of failure for the API, worker and simulator.
- Local tests cover key workflows and accessibility checks. Hosted recovery, restoration, operational controls, and independent financial and security review remain outside the verified demo scope.

## Future improvements

The following are unimplemented.

- Add reviewed servicing flows for early payoff and other loan adjustments.
- Add hosted operational monitoring and validate worker recovery and database restoration in the target environment.
- Extend cross-browser and assistive-technology coverage, and add repeatable load and failure testing for a hosted topology.

Maintained by [Dikshita Sarma](https://github.com/dikshitasarma23).
