"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError, receipt, recoverFinancialCommand, sendCommand, type Loan, type PendingCommand, type Receipt, type Session,
} from "./api";
import { formatDateTime, formatMoney, parseRupees } from "./format";

export function Repayment({ record, session, refresh }: { record: Loan; session: Session; refresh: () => void }) {
  const storageKey = `duespan-repay:${session.user?.id}:${record.id}`;
  const [amount, setAmount] = useState<number | null>(null);
  const [saved, setSaved] = useState<PendingCommand | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [opened, setOpened] = useState<Receipt | null>(null);
  const [receiptLoading, setReceiptLoading] = useState(false);
  const submitLock = useRef(false);
  const errorRegion = useRef<HTMLParagraphElement>(null);
  const confirmation = useRef<HTMLHeadingElement>(null);
  const receiptHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    try {
      const existing = sessionStorage.getItem(storageKey);
      if (existing) setSaved(JSON.parse(existing));
    } catch {
      setError("The original payment details could not be loaded.");
    }
  }, [storageKey]);
  useEffect(() => { if (error) errorRegion.current?.focus(); }, [error]);
  useEffect(() => { if (amount) confirmation.current?.focus(); }, [amount]);
  useEffect(() => { if (opened) receiptHeading.current?.focus(); }, [opened]);

  function report(reason: unknown) {
    if (reason instanceof ApiError && reason.code === "AUTH_REQUIRED") {
      window.location.replace("/sign-in?expired=1");
      return;
    }
    setError(reason instanceof Error ? reason.message : "Duespan could not complete this action.");
  }

  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    try {
      const value = parseRupees(String(new FormData(event.currentTarget).get("amount")));
      if (!value || value > record.current_due_paise) throw new Error("Enter an amount up to the current due amount.");
      setAmount(value);
    } catch (reason) {
      report(reason);
    }
  }

  async function execute(command: PendingCommand, mode: "submit" | "recover" | "seal") {
    if (submitLock.current) return;
    submitLock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(command));
      setSaved(command);
      if (mode === "seal") {
        const outcome = await recoverFinancialCommand(command, record.id, session.csrf_token, true);
        setNotice("operation_id" in outcome && outcome.operation_id ? "The original request is recorded. Check the payment status."
          : "The unused request key was closed without a payment.");
      } else {
        let recorded = false;
        let sealed = false;
        if (mode === "recover") {
          try {
            const outcome = await recoverFinancialCommand(command, record.id, session.csrf_token);
            recorded = outcome.state === "accepted";
            sealed = outcome.state === "sealed_without_effect";
          } catch (reason) {
            if (!(reason instanceof ApiError) || reason.code !== "NOT_FOUND") throw reason;
          }
        }
        if (!recorded && !sealed) await sendCommand(command, session.csrf_token);
        setNotice(sealed ? "The unused request key was closed without a payment."
          : "Payment request recorded. Check repayment status for the settlement result.");
      }
      sessionStorage.removeItem(storageKey);
      setSaved(null);
      setAmount(null);
      refresh();
    } catch (reason) {
      if (reason instanceof ApiError && ["AMOUNT_EXCEEDS_DUE", "STALE_REVISION", "STATE_CONFLICT",
        "SEALED_WITHOUT_EFFECT", "IDEMPOTENCY_CONFLICT", "INVALID_REQUEST"].includes(reason.code)) {
        sessionStorage.removeItem(storageKey);
        setSaved(null);
        setAmount(null);
        refresh();
      }
      report(reason);
    } finally {
      submitLock.current = false;
      setBusy(false);
    }
  }

  async function openReceipt(id: string) {
    setError("");
    setReceiptLoading(true);
    try { setOpened(await receipt(record.id, id)); }
    catch (reason) { report(reason); }
    finally { setReceiptLoading(false); }
  }

  return <section className="transfer-status statement-panel repayment-panel" aria-label="Repayment servicing">
    <h3 id="repayments" tabIndex={-1}>Repayments and receipts</h3>
    {error && <p role="alert" tabIndex={-1} ref={errorRegion} className="notice error">{error}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    {busy && <p role="status">Checking the original payment request…</p>}
    {saved && <div className="action-evidence">
      <p>The previous request may already exist. Check it using the original payment key.</p>
      <div className="m2-actions">
        <button className="primary" type="button" disabled={busy} onClick={() => void execute(saved, "recover")}>Resume original payment</button>
        <button className="secondary" type="button" disabled={busy} onClick={() => void execute(saved, "seal")}>Check and close unused key</button>
      </div>
    </div>}
    {!saved && amount !== null && <section className="action-evidence" aria-label="Confirm synthetic repayment">
      <h4 ref={confirmation} tabIndex={-1}>Confirm synthetic repayment</h4>
      <p>{formatMoney(amount)} will apply to the oldest due installment first, with interest paid before principal.</p>
      <button className="primary" type="button" disabled={busy} onClick={() => void execute({
        path: `loans/${record.id}/repayments`, name: "repay", key: crypto.randomUUID(),
        data: { expected_revision: record.revision, amount_paise: amount, currency: "INR" },
      }, "submit")}>Submit repayment</button>{" "}
      <button className="secondary" type="button" onClick={() => setAmount(null)}>Cancel</button>
    </section>}
    {!saved && amount === null && record.allowed_actions.includes("repay") && <form className="m2-form" onSubmit={review}>
      <div className="m2-field"><label htmlFor="repayment-paise">Repayment amount (₹)</label>
        <input id="repayment-paise" name="amount" inputMode="decimal" autoComplete="off" required />
      </div>
      <button className="primary" type="submit">Review repayment</button>
    </form>}
    {receiptLoading && <p role="status">Loading receipt…</p>}
    {record.receipt_links.length > 0 && <ul className="evidence-list">{record.receipt_links.map((id) =>
      <li key={id}><button className="secondary" type="button" disabled={receiptLoading}
        onClick={() => void openReceipt(id)}>View receipt <span className="case-reference">{id}</span></button></li>)}</ul>}
    {opened && <section className="action-evidence" aria-label="Payment receipt">
      <h4 tabIndex={-1} ref={receiptHeading}>Payment receipt</h4>
      <p>{formatMoney(opened.amount_paise)} · Settled {formatDateTime(opened.settled_at)}</p>
      <dl className="record">{opened.allocations.map((row) => <div key={row.installment_number}>
        <dt>Installment {row.installment_number}</dt>
        <dd>Interest {formatMoney(row.interest_paise)} · Principal {formatMoney(row.principal_paise)}</dd>
      </div>)}</dl>
    </section>}
  </section>;
}
