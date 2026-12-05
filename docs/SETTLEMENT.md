# Settlement, concurrency, and recovery

1. **Authorize.** Django checks the current grant and loan revision. A short application transaction records the command, its operation ID, the work item, and any required reservation.
2. **Claim.** A worker claims due work in PostgreSQL with a row lock and a lease, then commits the claim. Competing workers skip locked rows.
3. **Settle.** The worker queries or submits to the simulator using the original operation ID. The simulator writes through its own PostgreSQL connection and commits independently.
4. **Apply.** The worker rechecks the loan and lease under lock, validates the independently committed evidence, and posts the journal, updates state or allocations, and writes audit evidence in one application transaction.

An accepted operation can remain pending or uncertain. A restart reclaims expired work and looks up the original operation. A stable key and fingerprint distinguish a replay from a different command. Unique simulator and economic identities protect the transfer and its postings independently. Ambiguous HTTP responses use the original key to recover the intent.

Reconciliation stages an independently read statement through a captured cutoff, verifies coverage, then matches references, positions, directions, accounts, currency, and amounts. Verified unmatched inbound money uses suspense. Incomplete or conflicting evidence can hold closure. Staff can record what they verified or escalate an exception. A posting requires verified financial evidence.

| Interruption | Recovery |
| --- | --- |
| Response lost after the intent commits | Look up the original key and operation. |
| Worker stops before the simulator commits | Reclaim the lease and use the same operation identity. |
| Simulator commits before the application posts | Read the committed evidence, then apply the local transaction once. |
| Evidence differs or coverage is incomplete | Keep the discrepancy visible. Preserve booked history and hold closure where attributable. |

[Worker](../backend/settlement/worker.py) · [Simulator interface](../backend/settlement/rail.py) · [Reconciliation](../backend/settlement/reconciliation.py) · [Integration verification](VERIFICATION.md)
