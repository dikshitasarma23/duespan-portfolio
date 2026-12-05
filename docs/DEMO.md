# Demo walkthrough

Use the [local setup](../README.md#run-locally) first. All demo users share the password generated into your own ignored `.env` file. Sign out when switching roles.

| Role | Local user | Walkthrough |
| --- | --- | --- |
| Borrower | `borrower-a` | Create and submit a draft. Try ₹12,000 requested, ₹50,000 monthly income and ₹3,000 monthly obligations. After review, return to accept the offer and inspect the linked loan. |
| Reviewer | `reviewer-a` | Claim the submission, read frozen inputs and the affordability result, record a decision and reason. |
| Operations | `operations-a` | Open the accepted loan in the funding queue, authorize a simulated transfer and wait for confirmation. In Reconciliation, inspect statement cutoffs and exceptions. |
| Auditor | `auditor-a` | Open Activity and Journals to trace a decision or inspect exact debit and credit lines. |

For immediately usable loan and reconciliation evidence, seed a fresh synthetic scope while the continuous worker is stopped:

```powershell
docker compose stop worker
docker compose run --rm --no-deps migrate python manage.py seed_m4 m4-portfolio
docker compose up -d --no-deps worker
```

The seed output lists the scoped usernames and loan IDs. Use a fresh scope name beginning with `m4-` on each run. Use the borrower in that scope to inspect a funded loan with due installments, submit a simulated partial repayment, and inspect the confirmed receipt. A default borrower belongs to the default scope and sees that scope’s own loans.
