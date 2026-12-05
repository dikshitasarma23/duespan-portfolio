"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError, eligibleLoans, loan, recoverFinancialCommand, sendCommand, transfer, transfers,
  type Loan, type LoanRow, type PendingCommand, type Session, type Transfer,
} from "./api";
import { formatDate, formatDateTime, formatMoney, label } from "./format";

const descriptions = {
  TRANSFER_PENDING: "Authorization is recorded. The transfer is awaiting simulator confirmation.",
  SETTLEMENT_UNCERTAIN: "The outcome is not yet verified. Recovery checks the original transfer reference.",
  TRANSFER_NOT_SENT: "The simulator confirmed that no funds moved.",
  INVALID_RAIL_ACCOUNTS: "The simulator rejected the account configuration. No funds moved.",
  INSUFFICIENT_SIMULATED_FUNDS: "The simulator had insufficient funds. No funds moved.",
  CONFLICTING_EVIDENCE: "The evidence could not be matched. The original transfer is under investigation.",
  SCHEDULE_MISMATCH: "The accepted terms could not be matched to the schedule. The loan is still pending.",
  TRANSFER_RECOVERED: "The original funding transfer was recovered and applied.",
  TRANSFER_CONFIRMED: "Funding settled and activated the loan.",
};

export function TransferStatus({ record, staff = false }: { record: Transfer; staff?: boolean }) {
  const repayment = record.kind === "repayment";
  const heading = repayment ? "Repayment status" : "Disbursement status";
  const state = record.recovered ? "Recovered" : record.status === "unknown" ? "Outcome uncertain"
    : record.status === "definitively_failed" ? "Failed · no funds moved" : label(record.status);
  const paymentMessage = record.status === "confirmed"
    ? record.recovered ? "The original payment was recovered and applied." : "The payment was confirmed and applied."
    : null;
  return <section className="transfer-status" aria-label={heading}>
    <div className="m2-heading"><h3>{heading}</h3><span className="status-label" data-status={record.recovered ? "recovered" : record.status} role="status">{state}</span></div>
    <p>{(repayment ? paymentMessage : null) ?? descriptions[record.message_code as keyof typeof descriptions] ?? state}</p>
    <dl className="record">
      <div><dt>Transfer amount</dt><dd>{formatMoney(record.amount_paise)}</dd></div>
      <div><dt>Authorized</dt><dd>{formatDateTime(record.requested_at)}</dd></div>
      {record.settled_at && <div><dt>Settled</dt><dd>{formatDateTime(record.settled_at)}</dd></div>}
      {staff && <>
        <div><dt>Operation reference</dt><dd>{record.id}</dd></div>
        <div><dt>Worker attempts</dt><dd>{record.attempts}</dd></div>
        {record.attention && <div><dt>Attention</dt><dd>Evidence checks only</dd></div>}
        {record.rail_reference && <div><dt>Simulator reference</dt><dd>{record.rail_reference}</dd></div>}
        {record.journal_id && <div><dt>Funding journal</dt><dd>{record.journal_id}</dd></div>}
      </>}
    </dl>
  </section>;
}

export function LoanSettlement({ record }: { record: Loan }) {
  const funding = record.settlement_history.find((item) => item.kind === "disbursement");
  const latestPayment = record.settlement_history.find((item) => item.kind === "repayment");
  return <>
    {funding && <TransferStatus record={funding} />}
    {latestPayment && <TransferStatus record={latestPayment} />}
    {record.closed_at && <p className="notice">Closed on {formatDateTime(record.closed_at)} · statement position {record.closed_cutoff}</p>}
    {record.state === "active" && record.schedule.length > 0 && record.schedule.every((item) => item.remaining_paise === 0) &&
      <p className="notice">Paid in full. Closure is pending reconciliation.</p>}
  </>;
}

export function LoanSchedule({ record }: { record: Loan }) {
  if (!record.schedule.length) return null;
  const overdueCount = record.schedule.filter((row) => row.status === "overdue").length;
  return <section className="loan-schedule statement-panel" aria-labelledby="schedule">
      <h3 id="schedule" tabIndex={-1}>Repayment schedule</h3>
      <p className="supporting">{overdueCount ? `${overdueCount} overdue ${overdueCount === 1 ? "installment" : "installments"} in this schedule` : `${record.schedule.length} scheduled installments`}</p>
      <div className="schedule-table" tabIndex={0} role="region" aria-label="Installments">
        <table>
          <thead><tr><th scope="col">Due date</th><th scope="col">Remaining</th><th scope="col">Status</th></tr></thead>
          <tbody>{record.schedule.map((row) => <tr key={row.number}>
            <th scope="row">{formatDate(row.due_date + "T00:00:00+05:30")}</th>
            <td>{formatMoney(row.remaining_paise)}</td>
            <td><span className="status-label" data-status={row.status}>{label(row.status)}</span></td>
          </tr>)}</tbody>
        </table>
      </div>
      <details className="installment-detail"><summary>Principal and interest by installment</summary>
        <div className="schedule-table" tabIndex={0} role="region" aria-label="Contractual installment amounts">
          <table><thead><tr><th scope="col">Due date</th><th scope="col">Principal</th><th scope="col">Interest</th><th scope="col">Total</th></tr></thead>
            <tbody>{record.schedule.map((row) => <tr key={row.number}>
              <th scope="row">{formatDate(row.due_date + "T00:00:00+05:30")}</th>
              <td>{formatMoney(row.principal_paise)}</td><td>{formatMoney(row.interest_paise)}</td>
              <td>{formatMoney(row.principal_paise + row.interest_paise)}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>
      <details className="installment-detail"><summary>View paid and remaining amounts</summary>
        <ul>{record.schedule.map((row) => <li key={row.number}>
          Installment {row.number} · {label(row.status)} · Paid {formatMoney(row.paid_principal_paise + row.paid_interest_paise)}
          {" · "}Remaining {formatMoney(row.remaining_paise)}
        </li>)}</ul>
      </details>
    </section>;
}

type SavedIntent = { command: PendingCommand; loanId: string };

export function OperationsWorkspace({ session, transferId }: { session: Session; transferId?: string }) {
  const storageKey = `duespan-disbursement:${session.user?.id}`;
  const [eligible, setEligible] = useState<LoanRow[]>([]);
  const [operations, setOperations] = useState<Transfer[]>([]);
  const [loanCursor, setLoanCursor] = useState<string | null>(null);
  const [transferCursor, setTransferCursor] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState<Loan | null>(null);
  const [operation, setOperation] = useState<Transfer | null>(null);
  const [saved, setSaved] = useState<SavedIntent | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const errorRef = useRef<HTMLParagraphElement>(null);
  const confirmRef = useRef<HTMLHeadingElement>(null);
  const pending = useRef(false);

  const report = useCallback((reason: unknown) => {
    if (reason instanceof ApiError && reason.code === "AUTH_REQUIRED") {
      window.location.replace("/sign-in?expired=1");
      return;
    }
    setError(reason instanceof Error ? reason.message : "This request could not be completed.");
  }, []);

  useEffect(() => {
    try {
      const raw = sessionStorage.getItem(storageKey);
      if (raw) setSaved(JSON.parse(raw) as SavedIntent);
    } catch {
      setError("Saved recovery information could not be loaded.");
    }
  }, [storageKey]);

  const load = useCallback(async (signal: AbortSignal) => {
    try {
      if (transferId) {
        setOperation(await transfer(transferId, signal));
      } else {
        const [loans, rows] = await Promise.all([eligibleLoans(signal), transfers(signal, filter)]);
        if (signal.aborted) return;
        setEligible(loans.items);
        setOperations(rows.items);
        setLoanCursor(loans.next_cursor);
        setTransferCursor(rows.next_cursor);
      }
    } catch (reason) {
      if (!signal.aborted) report(reason);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [filter, report, transferId]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    const interval = transferId ? window.setInterval(() => void load(controller.signal), 5_000) : undefined;
    return () => { controller.abort(); window.clearInterval(interval); };
  }, [load, transferId]);

  useEffect(() => { if (error) errorRef.current?.focus(); }, [error]);
  useEffect(() => { if (selected) confirmRef.current?.focus(); }, [selected]);

  async function inspect(id: string) {
    setError("");
    setBusy(true);
    try { setSelected(await loan(id)); }
    catch (reason) { report(reason); }
    finally { setBusy(false); }
  }

  async function execute(intent: SavedIntent, method: "authorize" | "replay" | "seal") {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      // Keep the original key across reload and reauthentication until a decisive response.
      sessionStorage.setItem(storageKey, JSON.stringify(intent));
      setSaved(intent);
      let id: string | undefined;
      if (method === "seal") {
        const outcome = await recoverFinancialCommand(intent.command, intent.loanId, session.csrf_token, true);
        id = "operation_id" in outcome ? outcome.operation_id : undefined;
        if (!id) setNotice("No authorization was recorded. The original key is closed.");
      } else {
        if (method === "replay") {
          try {
            const response = await recoverFinancialCommand(intent.command, intent.loanId, session.csrf_token);
            if ("result" in response) id = response.result?.operation_id;
            if (response.state === "sealed_without_effect") {
              sessionStorage.removeItem(storageKey);
              setSaved(null);
              setNotice("The original key is closed. No authorization was recorded.");
              return;
            }
          } catch (reason) {
            if (!(reason instanceof ApiError) || reason.code !== "NOT_FOUND") throw reason;
          }
        }
        id ??= (await sendCommand(intent.command, session.csrf_token)).operation_id;
      }
      sessionStorage.removeItem(storageKey);
      setSaved(null);
      setSelected(null);
      if (id) window.location.assign(`/operations/transfers/${id}`);
      else void load(new AbortController().signal);
    } catch (reason) {
      if (reason instanceof ApiError && ["STALE_REVISION", "STATE_CONFLICT", "SEALED_WITHOUT_EFFECT",
        "IDEMPOTENCY_CONFLICT", "INVALID_REQUEST"].includes(reason.code)) {
        sessionStorage.removeItem(storageKey);
        setSaved(null);
        setSelected(null);
        void load(new AbortController().signal);
      }
      report(reason);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function authorize() {
    if (!selected?.allowed_actions.includes("disburse")) return;
    const command = { name: "disburse", path: `loans/${selected.id}/disbursements`,
      key: crypto.randomUUID(), data: { expected_revision: selected.revision } };
    void execute({ command, loanId: selected.id }, "authorize");
  }

  async function loadMore(kind: "loans" | "transfers") {
    setError("");
    setBusy(true);
    const signal = new AbortController().signal;
    try {
      if (kind === "loans" && loanCursor) {
        const page = await eligibleLoans(signal, loanCursor);
        setEligible((list) => [...list, ...page.items]);
        setLoanCursor(page.next_cursor);
      } else if (transferCursor) {
        const page = await transfers(signal, filter, transferCursor);
        setOperations((list) => [...list, ...page.items]);
        setTransferCursor(page.next_cursor);
      }
    } catch (reason) { report(reason); }
    finally { setBusy(false); }
  }

  return <div className="m2 operations-workspace">
    {error && <p className="notice error" role="alert" tabIndex={-1} ref={errorRef}>{error}</p>}
    {loading && <p role="status">Loading disbursements…</p>}
    {busy && <p role="status">Checking the original authorization…</p>}
    {notice && <p role="status">{notice}</p>}
    {transferId ? <>
      <p><a href="/operations">Back to disbursements</a></p>
      {operation && <TransferStatus record={operation} staff />}
      <button className="secondary" onClick={() => { setError(""); void load(new AbortController().signal); }}>Refresh status</button>
    </> : <>
      {saved && <section className="transfer-status statement-panel" aria-label="Recover authorization">
        <h3>Recover authorization</h3>
        <p>Check the original key before authorizing another transfer.</p>
        <div className="m2-actions">
          <button className="primary" disabled={busy} onClick={() => void execute(saved, "replay")}>Resume original request</button>
          <button className="secondary" disabled={busy} onClick={() => void execute(saved, "seal")}>Check and close unused key</button>
        </div>
      </section>}
      {selected && !saved && <section className="transfer-status statement-panel" aria-label="Confirm simulated disbursement">
        <h3 tabIndex={-1} ref={confirmRef}>Confirm simulated disbursement</h3>
        <p>{formatMoney(selected.terms.principal_paise)} for loan <span className="case-reference">{selected.id}</span></p>
        <p>Authorization queues the transfer. The loan becomes active after verified settlement.</p>
        <div className="m2-actions">
          {selected.allowed_actions.includes("disburse") && <button className="primary" disabled={busy} onClick={authorize}>Authorize simulated transfer</button>}
          <button className="secondary" disabled={busy} onClick={() => setSelected(null)}>Cancel</button>
        </div>
      </section>}
      <div className="work-columns operation-columns">
        <section className="case-list statement-panel" aria-label="Eligible loans">
          <h3>Eligible loans</h3>
          {!loading && eligible.length === 0 && <p className="supporting">No loans are awaiting disbursement.</p>}
          <ul>{eligible.map((row) => <li key={row.id} className="queue-item">
            <span className="case-reference">{row.id}</span>
            <button className="secondary" onClick={() => void inspect(row.id)} disabled={busy || !!saved}
              aria-label={`Review funding for ${row.id}`}>Review funding</button>
          </li>)}</ul>
          {loanCursor && <button className="secondary" disabled={busy} onClick={() => void loadMore("loans")}>Load more loans</button>}
        </section>
        <section className="case-list statement-panel transfer-list" aria-label="Transfers">
          <div className="m2-heading"><h3>Transfers</h3><label>Filter status{" "}
            <select value={filter} onChange={(event) => { setLoading(true); setFilter(event.target.value); }}>
              <option value="">All statuses</option><option value="pending">Pending</option>
              <option value="unknown">Outcome uncertain</option><option value="definitively_failed">Failed</option>
              <option value="confirmed">Confirmed</option>
            </select>
          </label></div>
          {!loading && operations.length === 0 && <p className="supporting">No transfers match this view.</p>}
          {!!operations.length && <div className="transfer-table-head" aria-hidden="true"><span>Transfer</span><span>Amount</span><span>Status</span></div>}
          <ul>{operations.map((row) => <li key={row.id}>
            <a className="transfer-row" href={`/operations/transfers/${row.id}`}>
              <span><strong>{label(row.kind)}</strong><span className="case-reference">{row.id}</span></span>
              <strong className="transfer-amount">{formatMoney(row.amount_paise)}</strong>
              <span className="status-label" data-status={row.recovered ? "recovered" : row.attention ? "attention" : row.status}>{row.recovered ? "Recovered" : row.attention ? "Attention" : label(row.status)}</span>
            </a>
          </li>)}</ul>
          {transferCursor && <button className="secondary" disabled={busy} onClick={() => void loadMore("transfers")}>Load more transfers</button>}
        </section>
      </div>
    </>}
  </div>;
}
