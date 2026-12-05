"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError, auditEvents, auditJournal, auditJournals, reconciliationException, reconciliationExceptions,
  reconciliationRuns, sendCommand, transfer, type AuditEvent, type Journal, type ReconciliationException,
  type ReconciliationRun, type Session,
} from "./api";
import { formatDate, formatDateTime, formatMoney, formatTime, label, referenceSuffix } from "./format";
import { RecordReferences } from "./record-references";

function errorMessage(cause: unknown) {
  if (cause instanceof ApiError && cause.code === "AUTH_REQUIRED") window.location.replace("/sign-in?expired=1");
  return cause instanceof Error ? cause.message : "This evidence could not be loaded.";
}

function EvidenceError({ error }: { error: string }) {
  const alert = useRef<HTMLParagraphElement>(null);
  useEffect(() => { if (error) alert.current?.focus(); }, [error]);
  return error ? <p role="alert" tabIndex={-1} className="notice error" ref={alert}>{error}</p> : null;
}

function evidenceValue(key: string, value: unknown) {
  if (typeof value === "number" && key.endsWith("_paise")) return formatMoney(value);
  if (key === "settled_at" && typeof value === "string") return formatDateTime(value);
  return String(value ?? "Unavailable");
}

function EvidenceComparison({ record }: { record: ReconciliationException }) {
  const application = record.application ?? {};
  const simulator = record.simulator ?? {};
  const keys = new Set([...Object.keys(application), ...Object.keys(simulator)]);
  const priority = ["amount_paise", "currency", "direction", "position", "reference", "settled_at"];
  const rows = [...priority.filter((key) => keys.has(key)), ...[...keys].filter((key) => !priority.includes(key))];
  return <>
    {!Object.keys(application).length && <p className="supporting comparison-note"><strong>Application evidence </strong><span>No record available.</span></p>}
    {!Object.keys(simulator).length && <p className="supporting comparison-note"><strong>Simulator evidence </strong><span>No record available.</span></p>}
    {rows.length > 0 && <div className="schedule-table comparison-table" role="region" aria-label="Application and simulator evidence" tabIndex={0}>
      <table><thead><tr><th scope="col">Field</th><th scope="col">Application</th><th scope="col">Simulator</th></tr></thead>
        <tbody>{rows.map((key) => <tr key={key}>
          <th scope="row">{key === "amount_paise" ? "Amount" : label(key)}</th>
          <td>{evidenceValue(key, application[key])}</td><td>{evidenceValue(key, simulator[key])}</td>
        </tr>)}</tbody>
      </table>
    </div>}
  </>;
}

function StatementCutoff({ run }: { run: ReconciliationRun }) {
  return <>
    <div className="cutoff-heading">
      <div><p className="eyebrow">Statement cutoff</p><p className="cutoff-position">Position {run.cutoff_position}</p>
        <p className="supporting">{formatDateTime(run.updated_at)}</p></div>
      <span className="status-label" data-status={run.complete ? "complete" : "incomplete"}>{run.complete ? "Complete" : "Incomplete"}</span>
    </div>
    {!run.complete && <p className="notice">Statement evidence staged through position {run.staged_through}.</p>}
    {run.complete && run.totals && <dl className="cutoff-summary">{Object.entries(run.totals).map(([kind, count]) =>
      <div key={kind}><dt>{label(kind)}</dt><dd>{kind.endsWith("_paise") ? formatMoney(count) : count}</dd></div>)}</dl>}
  </>;
}

export function ReconciliationWorkspace({ session }: { session: Session }) {
  const [runs, setRuns] = useState<ReconciliationRun[]>([]);
  const [runCursor, setRunCursor] = useState<string | null>(null);
  const [exceptions, setExceptions] = useState<ReconciliationException[]>([]);
  const [exceptionCursor, setExceptionCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReconciliationException | null>(null);
  const [filter, setFilter] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const evidenceHeading = useRef<HTMLHeadingElement>(null);
  const attestation = useRef<{ path: string; name: string; key: string; data: object } | null>(null);

  function query(cursor?: string) {
    const result = new URLSearchParams();
    if (filter) result.set("status", filter);
    if (cursor) result.set("cursor", cursor);
    return result;
  }
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    void Promise.all([reconciliationRuns(controller.signal), reconciliationExceptions(
      new URLSearchParams(filter ? { status: filter } : {}), controller.signal,
    )]).then(([statement, issues]) => {
      if (controller.signal.aborted) return;
      setRuns(statement.items); setRunCursor(statement.next_cursor);
      setExceptions(issues.items); setExceptionCursor(issues.next_cursor);
    }).catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [attempt, filter]);
  useEffect(() => { if (selected) evidenceHeading.current?.focus(); }, [selected]);

  async function open(id: string) {
    setWorking(true);
    setError("");
    setNotice("");
    try { setSelected(await reconciliationException(id)); }
    catch (cause) { setError(errorMessage(cause)); }
    finally { setWorking(false); }
  }

  async function more(kind: "runs" | "exceptions") {
    setWorking(true);
    setError("");
    try {
      const signal = new AbortController().signal;
      if (kind === "runs" && runCursor) {
        const next = await reconciliationRuns(signal, runCursor);
        setRuns((rows) => [...rows, ...next.items]);
        setRunCursor(next.next_cursor);
      } else if (exceptionCursor) {
        const next = await reconciliationExceptions(query(exceptionCursor), signal);
        setExceptions((rows) => [...rows, ...next.items]);
        setExceptionCursor(next.next_cursor);
      }
    } catch (cause) { setError(errorMessage(cause)); }
    finally { setWorking(false); }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || working) return;
    setWorking(true);
    setNotice("");
    setError("");
    const fields = new FormData(event.currentTarget);
    const body = {
      expected_revision: selected.revision, evidence_ref: selected.evidence_ref,
      reason: String(fields.get("reason")), action: String(fields.get("action")),
    };
    const path = `reconciliation/exceptions/${selected.id}/attestations`;
    let command = attestation.current;
    if (!command || command.path !== path || JSON.stringify(command.data) !== JSON.stringify(body)) {
      command = { path, name: "attest_exception", key: crypto.randomUUID(), data: body };
      attestation.current = command;
    }
    try {
      await sendCommand(command, session.csrf_token);
      attestation.current = null;
      setSelected(await reconciliationException(selected.id));
      setNotice("Evidence recorded. This does not resolve the exception or change the ledger.");
    } catch (cause) { setError(errorMessage(cause)); }
    finally { setWorking(false); }
  }

  return <div className="m2 reconciliation-workspace">
    <EvidenceError error={error} />
    {loading && <p role="status">Loading reconciliation evidence…</p>}
    <section className="statement-panel statement-cutoffs" aria-label="Statement cutoffs">
        <div className="m2-heading"><h3>Statement cutoffs</h3>
          <button className="secondary" disabled={loading} onClick={() => { setError(""); setAttempt((n) => n + 1); }}>Refresh evidence</button></div>
        {!loading && runs.length === 0 && <p>No statement run is available yet.</p>}
        {runs[0] && <StatementCutoff run={runs[0]} />}
        {(runs.length > 1 || runCursor) && <details className="cutoff-history">
          <summary>Other statement cutoffs</summary>
          <ul className="evidence-list">{runs.slice(1).map((run) => <li key={run.id}><StatementCutoff run={run} /></li>)}</ul>
          {runCursor && <button className="secondary" disabled={working} onClick={() => void more("runs")}>More statement runs</button>}
        </details>}
    </section>
    <div className="work-columns reconciliation-columns">
      <section className="statement-panel exception-queue" aria-label="Exception queue">
        <div className="m2-heading"><h3>Exception queue</h3><label>Status{" "}
          <select value={filter} onChange={(event) => setFilter(event.target.value)}>
            <option value="">All</option><option value="open">Open</option><option value="resolved">Resolved</option>
          </select></label></div>
        {!loading && exceptions.length === 0 && <p>No exceptions match this view.</p>}
        <ul className="evidence-list">{exceptions.map((issue) => <li key={issue.id}>
          <button className="case-link" disabled={working} aria-pressed={selected?.id === issue.id} onClick={() => void open(issue.id)}>
            <span>{label(issue.kind)}</span><span className="status-label" data-status={issue.status}>{label(issue.status)}</span>
            <span className="case-reference">{issue.evidence_ref}</span>
          </button>
        </li>)}</ul>
        {exceptionCursor && <button className="secondary" disabled={working} onClick={() => void more("exceptions")}>More exceptions</button>}
      </section>
    {selected ? <section className="statement-panel exception-detail" aria-label="Exception detail">
      <h3 ref={evidenceHeading} tabIndex={-1}>{label(selected.kind)}</h3>
      <p className="exception-state"><span className="status-label" data-status={selected.status}>{label(selected.status)}</span>
        <span>{selected.blocking ? "Needs review · closure blocked where attributable" : "Resolved by matching evidence"}</span></p>
      <EvidenceComparison record={selected} />
      {notice && <p role="status" className="notice">{notice}</p>}
      {selected.blocking && <form className="m2-form action-evidence" onSubmit={submit}>
        <div className="m2-field"><label htmlFor="evidence-action">Action</label>
          <select name="action" id="evidence-action"><option value="attest">Attest</option><option value="escalate">Escalate</option></select></div>
        <div className="m2-field"><label htmlFor="evidence-reason">Evidence reason</label>
          <textarea name="reason" id="evidence-reason" maxLength={500} required /></div>
        <button className="primary" disabled={working} type="submit">Record evidence</button>
      </form>}
      {selected.attestations?.length ? <ul className="evidence-list">{selected.attestations.map((row) =>
        <li key={row.id}>{label(row.action)} · {row.reason} · {formatDateTime(row.occurred_at)}</li>)}</ul> : null}
    </section> : <section className="statement-panel"><h3>Comparison evidence</h3>
      <p className="supporting">Select an exception to compare the application and simulator records.</p></section>}
    </div>
  </div>;
}

const auditFields = ["actor", "action", "from", "to", "target"] as const;
const emptyAuditFilters = { actor: "", action: "", from: "", to: "", target: "" };

function auditFiltersFromUrl() {
  const params = new URLSearchParams(window.location.search);
  const fields = { ...emptyAuditFilters };
  for (const name of auditFields) fields[name] = params.get(name) ?? "";
  return fields;
}

function filterQuery(fields: typeof emptyAuditFilters) {
  const params = new URLSearchParams();
  for (const name of auditFields) if (fields[name].trim()) params.set(name, fields[name].trim());
  return params.toString();
}

const eventLabels: Record<string, string> = {
  accept_offer: "Offer accepted",
  claim: "Case claimed",
  create_application: "Application created",
  decide: "Decision recorded",
  disburse: "Disbursement requested",
  submit: "Application submitted",
};

const journalLabels: Record<string, string> = {
  cash: "Cash movement",
  fund: "Loan funding",
  interest: "Interest accrual",
  opening: "Opening entry",
};

function journalTitle(entry: Journal) {
  return journalLabels[entry.economic_reference.split(":")[0]] ?? "Journal entry";
}

function statementJournalPath(id: string) {
  return `/audit/journals/${encodeURIComponent(id)}`;
}

export function AuditWorkspace() {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [draft, setDraft] = useState(emptyAuditFilters);
  const [filters, setFilters] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const filtersPanel = useRef<HTMLDetailsElement>(null);
  const actionRequest = useRef<AbortController | null>(null);

  useEffect(() => {
    const restore = () => {
      actionRequest.current?.abort();
      setWorking(false);
      const next = auditFiltersFromUrl();
      const query = filterQuery(next);
      setDraft(next);
      setFilters(query);
      if (query && filtersPanel.current) filtersPanel.current.open = true;
    };
    restore();
    window.addEventListener("popstate", restore);
    return () => {
      window.removeEventListener("popstate", restore);
      actionRequest.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (filters === null) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setEvents([]);
    setCursor(null);
    void auditEvents(new URLSearchParams(filters), controller.signal)
      .then((timeline) => {
        if (controller.signal.aborted) return;
        setEvents(timeline.items);
        setCursor(timeline.next_cursor);
      })
      .catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [filters, attempt]);

  function apply(next: typeof emptyAuditFilters) {
    actionRequest.current?.abort();
    setWorking(false);
    setDraft(next);
    const query = filterQuery(next);
    window.history.replaceState(window.history.state, "", query ? `/audit?${query}` : "/audit");
    setEvents([]);
    setCursor(null);
    setFilters(query);
    setAttempt((value) => value + 1);
  }

  async function loadMore() {
    if (working || loading || !cursor) return;
    const controller = new AbortController();
    actionRequest.current = controller;
    setWorking(true);
    setError("");
    try {
      const query = new URLSearchParams(filters ?? "");
      query.set("cursor", cursor);
      const next = await auditEvents(query, controller.signal);
      if (controller.signal.aborted) return;
      setEvents((rows) => [...rows, ...next.items]);
      setCursor(next.next_cursor);
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorMessage(cause));
    } finally {
      if (!controller.signal.aborted) setWorking(false);
    }
  }

  async function openOperation(id: string) {
    if (working) return;
    const controller = new AbortController();
    actionRequest.current = controller;
    setWorking(true);
    setError("");
    try {
      const operation = await transfer(id, controller.signal);
      if (controller.signal.aborted) return;
      if (!operation.journal_id) throw new Error("This operation has no posted journal.");
      window.location.assign(statementJournalPath(operation.journal_id));
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorMessage(cause));
    } finally {
      if (!controller.signal.aborted) setWorking(false);
    }
  }

  const byDate = new Map<string, AuditEvent[]>();
  for (const event of events) {
    const day = formatDate(event.occurred_at);
    const sameDay = byDate.get(day);
    if (sameDay) sameDay.push(event);
    else byDate.set(day, [event]);
  }
  const activeCount = [...new URLSearchParams(filters ?? "")].length;
  return <div className="audit-workspace refined-audit">
    <p className="supporting audit-lead">Read-only financial and decision evidence for your scope.</p>
    <EvidenceError error={error} />
    {error && <button className="secondary" type="button" onClick={() => setAttempt((n) => n + 1)}>Reload evidence</button>}
    <section className="statement-panel audit-activity" aria-label="Audit timeline">
      <div className="m2-heading"><h2>Activity</h2><span className="status-label">Read-only</span></div>
      <details className="audit-filter-panel" ref={filtersPanel}>
        <summary><span>Filters</span>{activeCount > 0 && <span className="status-label">{activeCount} applied</span>}</summary>
        <form onSubmit={(event: FormEvent<HTMLFormElement>) => { event.preventDefault(); apply(draft); }}
          onReset={(event) => { event.preventDefault(); apply(emptyAuditFilters); }}
          className="audit-filters" aria-label="Audit filters">
          <label>Actor ID<input name="actor" inputMode="numeric" value={draft.actor} onChange={(event) => setDraft({ ...draft, actor: event.target.value })} /></label>
          <label>Action<input name="action" value={draft.action} onChange={(event) => setDraft({ ...draft, action: event.target.value })} /></label>
          <label>From<input name="from" type="date" value={draft.from} onChange={(event) => setDraft({ ...draft, from: event.target.value })} /></label>
          <label>To<input name="to" type="date" value={draft.to} onChange={(event) => setDraft({ ...draft, to: event.target.value })} /></label>
          <label>Target ID<input name="target" value={draft.target} onChange={(event) => setDraft({ ...draft, target: event.target.value })} /></label>
          <div className="audit-filter-actions">
            <button className="primary" type="submit">Apply audit filters</button>
            <button className="secondary" type="reset">Clear filters</button>
          </div>
        </form>
      </details>
      {loading && <p className="notice" role="status">Loading audit timeline…</p>}
      {!loading && !error && events.length === 0 && <p className="supporting audit-empty" role="status">
        {activeCount ? "No events match these filters." : "No events are available in this scope."}
      </p>}
      {[...byDate].map(([day, dayEvents]) => <section key={day} className="audit-day">
        <h3>{day}</h3>
        <ol className="audit-events">{dayEvents.map((row) => <li key={row.id}>
          <details className="audit-event">
            <summary><span className="audit-event-title">
              <span><strong>{eventLabels[row.action] ?? label(row.action)}</strong>
                <span className="supporting">{label(row.actor_label)} · {formatTime(row.occurred_at)}</span>
              </span><span className="status-label" data-status={row.outcome}>{label(row.outcome)}</span>
            </span></summary>
            <div className="audit-event-evidence">
              <dl className="record">
                {row.actor_id !== null && <div><dt>Actor ID</dt><dd>{row.actor_id}</dd></div>}
                <div><dt>Correlation</dt><dd><code>{row.correlation_id}</code></dd></div>
                <div><dt>Target</dt><dd><code>{row.target_id}</code></dd></div>
              </dl>
              {row.references.operation_id && <button className="secondary" disabled={working}
                onClick={() => void openOperation(row.references.operation_id)}>Inspect operation journal</button>}
            </div>
          </details>
        </li>)}</ol>
      </section>)}
      {cursor && !error && <button className="secondary" disabled={working || loading} onClick={() => void loadMore()}>More events</button>}
    </section>
  </div>;
}

export function AuditJournals({ id }: { id?: string }) {
  const [journals, setJournals] = useState<Journal[]>([]);
  const [entry, setEntry] = useState<Journal | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loadingList, setLoadingList] = useState(true);
  const [loadingDetail, setLoadingDetail] = useState(!!id);
  const [listError, setListError] = useState("");
  const [detailError, setDetailError] = useState("");
  const [listAttempt, setListAttempt] = useState(0);
  const [detailAttempt, setDetailAttempt] = useState(0);
  const pageRequest = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoadingList(true);
    setListError("");
    void auditJournals(controller.signal).then((list) => {
      if (controller.signal.aborted) return;
      setJournals(list.items);
      setCursor(list.next_cursor);
    }).catch((cause) => { if (!controller.signal.aborted) setListError(errorMessage(cause)); })
      .finally(() => { if (!controller.signal.aborted) setLoadingList(false); });
    return () => { controller.abort(); pageRequest.current?.abort(); };
  }, [listAttempt]);

  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    setLoadingDetail(true);
    setDetailError("");
    setEntry(null);
    void auditJournal(id, controller.signal)
      .then((journal) => { if (!controller.signal.aborted) setEntry(journal); })
      .catch((cause) => { if (!controller.signal.aborted) setDetailError(errorMessage(cause)); })
      .finally(() => { if (!controller.signal.aborted) setLoadingDetail(false); });
    return () => controller.abort();
  }, [id, detailAttempt]);

  useEffect(() => { if (entry) heading.current?.focus(); }, [entry]);

  async function moreJournals() {
    if (!cursor || loadingList) return;
    const controller = new AbortController();
    pageRequest.current = controller;
    setLoadingList(true);
    setListError("");
    try {
      const next = await auditJournals(controller.signal, cursor);
      if (controller.signal.aborted) return;
      setJournals((rows) => [...rows, ...next.items]);
      setCursor(next.next_cursor);
    } catch (cause) {
      if (!controller.signal.aborted) setListError(errorMessage(cause));
    } finally {
      if (!controller.signal.aborted) setLoadingList(false);
    }
  }

  return <div className="audit-workspace refined-audit">
    {id && <a href="/audit/journals" className="audit-back-link">Back to journals</a>}
    <div className={`work-columns journal-layout${id ? " journal-layout-selected" : ""}`}>
      <section className="statement-panel journal-entries" aria-label="Journal entries">
        <h2>Journal entries</h2>
        <EvidenceError error={listError} />
        {listError && <button className="secondary" type="button" onClick={() => setListAttempt((value) => value + 1)}>Reload journals</button>}
        {loadingList && <p className="notice" role="status">Loading journals…</p>}
        {!loadingList && !listError && !journals.length && <p className="supporting">No journals in this scope.</p>}
        <ul className="evidence-list journal-list">{journals.map((row) => <li key={row.id}>
          <a href={statementJournalPath(row.id)} className="journal-link" aria-current={row.id === id ? "page" : undefined}>
            <span><strong>{journalTitle(row)}</strong><span className="supporting">Ref. {referenceSuffix(row.economic_reference)}</span></span>
            <time dateTime={row.effective_date}>{formatDate(row.effective_date)}</time>
          </a>
        </li>)}</ul>
        {cursor && !listError && <button className="secondary" disabled={loadingList} onClick={() => void moreJournals()}>More journals</button>}
      </section>
      {id ? <section className="statement-panel audit-journal-detail" aria-label="Selected journal">
        {loadingDetail && <p className="notice" role="status">Loading journal postings…</p>}
        <EvidenceError error={detailError} />
        {detailError && <button className="secondary" type="button" onClick={() => setDetailAttempt((value) => value + 1)}>Reload journal</button>}
        {entry && <>
          <div className="m2-heading">
            <h2 ref={heading} tabIndex={-1}>{journalTitle(entry)}</h2>
            <span className="status-label">Read-only</span>
          </div>
          <dl className="record">
            <div><dt>Effective date</dt><dd>{formatDate(entry.effective_date)}</dd></div>
            <div><dt>Booked</dt><dd>{formatDateTime(entry.booked_at)}</dd></div>
            <div><dt>Currency</dt><dd>{entry.currency}</dd></div>
            <div><dt>Journal ref.</dt><dd>{referenceSuffix(entry.economic_reference)}</dd></div>
          </dl>
          <div className="schedule-table" tabIndex={0} role="region" aria-label="Journal postings">
            <table><thead><tr><th scope="col">Account</th><th scope="col">Side</th><th scope="col">Amount</th></tr></thead>
              <tbody>{entry.lines?.map((line) => <tr key={line.number}>
                <th scope="row">{line.account_code}</th><td>{line.side === "D" ? "Debit" : "Credit"}</td>
                <td>{formatMoney(line.amount_paise)}</td>
              </tr>)}</tbody>
            </table>
          </div>
          <RecordReferences entries={[["Journal reference", entry.economic_reference], ["Origin reference", entry.origin_id]]} />
        </>}
      </section> : <aside className="statement-panel journal-placeholder">
        <h2>Posting detail</h2>
        <p className="supporting">Choose a journal to inspect the debit and credit lines.</p>
      </aside>}
    </div>
  </div>;
}
