# Data and ledger

| Model group | Purpose |
| --- | --- |
| Scope and access grant | Gives an active user one functional role and a bounded scope. |
| Application, submission, assessment, decision, offer | Stores editable drafts, freezes submitted evidence, records one staff decision per submission, and retains the terms that were offered. |
| Loan and installment | Stores accepted terms, lifecycle state, due dates and principal/interest amounts. Loan creation is unique for an accepted offer. The schedule starts after confirmed funding. |
| Financial operation, intent receipt and work item | Tracks the original command and simulator operation, amount, state, pending work, and claim lease. |
| Journal, line and account | Records unique economic references with append-only, balanced, scoped double-entry postings. |
| Statement movement, reconciliation run, match and exception | Tracks independent statement coverage, matched evidence, and blocking or unassigned discrepancies. |

Financial amounts use integer paise. The fixed-rate schedule corrects final-installment rounding so scheduled principal equals accepted principal. The borrower view distinguishes today’s amount due, overdue amount, booked interest and outstanding principal.

| Event | Debit | Credit |
| --- | --- | --- |
| Confirmed disbursement | Loan principal receivable | Simulated cash |
| Due interest recognition | Interest receivable | Interest income |
| Confirmed repayment | Simulated cash | Outstanding interest and principal receivables, in allocation order |
| Verified unmatched inbound cash | Simulated cash | Unapplied receipts |

The ledger validates balanced, scoped journals and protects booked lines against direct mutation. Economic references guard against duplicate booking. Domain transactions additionally enforce eligibility, current state, settlement evidence, allocation order, and closure requirements. Closure needs zero receivables, no unresolved attributable operation, and a complete reconciled cutoff covering the loan’s movements.

[Ledger implementation and migrations](../backend/ledger) · [Funding posting](../backend/settlement/migrations/funding_boundary.sql) · [Repayment and closure boundaries](../backend/settlement/migrations/m4_boundary.sql)
