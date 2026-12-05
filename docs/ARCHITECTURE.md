# Architecture and design decisions

Duespan uses Next.js for the browser experience and a Django modular monolith for identity, origination, servicing, ledger, and settlement. Caddy serves the UI and the Django API under one HTTPS origin. The worker is a separate Django process and calls domain services directly. The application and simulator share a PostgreSQL server and use separate privileges and transaction boundaries.

| Area | Implementation |
| --- | --- |
| Presentation | The borrower works from Applications and Loans. Underwriting uses a claimable queue and frozen evidence. Operations handles funding and reconciliation exceptions. Audit exposes read-only activity and journals. See [frontend/app](../frontend/app). |
| Identity and origination | Django sessions, current access grants, versioned policy and product data, borrower drafts, immutable submissions and decisions, and offer acceptance. See [backend/origination](../backend/origination). |
| Ledger | PostgreSQL journals, posting checks and permission boundaries. See [backend/ledger](../backend/ledger). |
| Settlement and servicing | Durable intent, worker claims, independent rail lookups, amortization, repayment allocation, reconciliation and guarded closure. See [backend/settlement](../backend/settlement). |

## Design choices

- **Same-origin sessions.** The browser uses Django cookies and CSRF tokens. Backend views enforce current authorization and object scope. Next.js serves the UI and calls the API from the browser.
- **PostgreSQL for coordination.** An operation and its queued work commit together. Row locks, unique keys, leases, and idempotent posting coordinate concurrent requests and workers. PostgreSQL also supplies one consistent view for financial reads.
- **Independent simulator commit.** The worker closes its claim transaction before looking up or submitting a simulated transfer on the rail connection. An independently committed transfer can survive an application crash and be applied later.
- **Traceable decisions.** Submission freezes the inputs and policy versions. Deterministic affordability rules identify recommendation, manual review, correction or ineligibility. A scoped reviewer records the staff decision. Accepted loan terms are durable.

See the [API](API.md), [booking rules](LEDGER.md), and [recovery sequence](SETTLEMENT.md).
