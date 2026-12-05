"use client";

import { useEffect, useRef, useState } from "react";
import { ApiError, borrowerLoans, type BorrowerLoanRow, type Session } from "./api";
import { label, referenceSuffix } from "./format";
import { LoanSummary } from "./origination";

export function BorrowerLoans({ session }: { session: Session }) {
  const [rows, setRows] = useState<BorrowerLoanRow[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const errorRef = useRef<HTMLParagraphElement>(null);
  const request = useRef<AbortController | null>(null);

  async function load(controller: AbortController, next?: string) {
    setLoading(true);
    setError("");
    try {
      const result = await borrowerLoans(controller.signal, next);
      if (controller.signal.aborted) return;
      setRows((current) => next ? [...current, ...result.items] : result.items);
      setCursor(result.next_cursor);
      if (!next) setSelected((current) => result.items.some((row) => row.id === current) ? current
        : result.items.find((row) => row.state === "active")?.id ?? result.items[0]?.id ?? null);
    } catch (cause) {
      if (controller.signal.aborted) return;
      if (cause instanceof ApiError && cause.code === "AUTH_REQUIRED") {
        window.location.replace("/sign-in?expired=1");
      } else {
        setError(cause instanceof ApiError ? cause.message : "Loans could not be loaded.");
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    void load(controller);
    return () => request.current?.abort();
  }, [attempt]);
  useEffect(() => { if (error) errorRef.current?.focus(); }, [error]);

  return <section className="loan-list" aria-label="Loan statements">
    {loading && <p role="status" className="notice loading-panel">Loading loans…</p>}
    {error && <><p role="alert" tabIndex={-1} ref={errorRef} className="notice error">{error}</p>
      <button type="button" className="secondary" onClick={() => setAttempt((value) => value + 1)}>Try again</button></>}
    {!loading && !error && rows.length === 0 && <p className="statement-panel supporting">No accepted loans are available for this account.</p>}
    {selected && <div className="loan-picker">
      <label htmlFor="selected-loan">Selected loan</label>
      <select id="selected-loan" value={selected} onChange={(event) => setSelected(event.target.value)}>
        {rows.map((row) => <option key={row.id} value={row.id}>{label(row.state)} · Ref. {referenceSuffix(row.id)}</option>)}
      </select>
      {cursor && !error && <button type="button" className="secondary" disabled={loading} onClick={() => {
      const controller = new AbortController();
      request.current?.abort();
      request.current = controller;
      void load(controller, cursor);
      }}>Load more loans</button>}
    </div>}
    {selected && <LoanSummary key={selected} id={selected} session={session} overview />}
  </section>;
}
