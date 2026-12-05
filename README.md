# Duespan

Duespan is a full-stack lending simulator for a fixed-rate INR installment loan. It follows one loan from application and underwriting through a simulated disbursement, repayment, reconciliation, and closure. Borrowers, reviewers, operations staff, and auditors use separate, role-scoped views.

The interesting case is a worker that stops after the simulator commits a transfer but before the application posts it. A restarted worker looks up the same operation, checks the evidence, and posts the result once. The append-only ledger records money in integer paise.

| Borrower loan statement | Auditor journal detail |
| --- | --- |
| ![Borrower statement with dated amount due and installment schedule](docs/screenshots/borrower-loans.png) | ![Read-only journal with exact debit and credit postings](docs/screenshots/audit-journal-mobile.png) |

Screenshots show the running application with synthetic records.

## Architecture

```mermaid
flowchart LR
    Browser["Browser"] --> Caddy["Caddy · same-origin HTTPS"]
    Caddy --> Next["Next.js · TypeScript UI"]
    Caddy -->|"/api/v1"| API["Django REST Framework"]
    subgraph PG["One PostgreSQL instance"]
      App[("Application tables and ledger")]
      Rail[("Simulator schema")]
    end
    API -->|"Scoped runtime role"| App
    Worker["Django settlement worker"] -->|"Claim, post and reconcile"| App
    Worker -->|"Independent connection and commit"| Rail
```

- The borrower submits an application. A reviewer makes the credit decision using frozen inputs and a versioned affordability policy. The borrower accepts an unexpired offer with fixed terms.
- An accepted offer creates a loan awaiting funding. A verified simulator settlement activates it and creates the installment schedule.
- Repayment allocates interest before principal. Closure requires zero receivables, complete reconciled evidence, and no unresolved attributable operations.

[Architecture and design decisions](docs/ARCHITECTURE.md) · [API](docs/API.md) · [Data and ledger](docs/LEDGER.md) · [Settlement and recovery](docs/SETTLEMENT.md) · [Security boundaries](docs/SECURITY.md)

## Run locally

Use Docker with Compose v2 and PowerShell 7 from the repository root.

```powershell
./scripts/init-local.ps1
docker compose up -d --build --wait
```

Open [Duespan on localhost](https://localhost:8443). Caddy generates a local CA. The browser verification container trusts it for tests. For interactive use, trust the public CA certificate only in a local development browser or profile. The application binds its HTTPS port to loopback.

Sign in as `borrower-a`, `reviewer-a`, `operations-a`, or `auditor-a` using the generated `DUESPAN_FIXTURE_PASSWORD` from your local ignored `.env` file. [Demo walkthrough](docs/DEMO.md) · [Setup, tests, and CI](docs/VERIFICATION.md)

Stop services and keep their data with `docker compose stop`.

## Scope

The product uses synthetic identities, a deterministic affordability policy, and simulated INR movements. It models one loan product and a single PostgreSQL failure domain. Real lending, payment integrations, and production availability require separate design and review.

Duespan is maintained by [Dikshita Sarma](https://github.com/dikshitasarma23). This portfolio edition begins at a reviewed source snapshot of the project.
