"use client";

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  ApiError, application, applications, commandOutcome, loan, reviewQueue, sendCommand,
  type Application, type ApplicationSummary, type Draft, type Loan, type PendingCommand,
  type QueueItem, type Session, type Terms,
} from "./api";
import { editableMoney, formatDate, formatDateTime, formatMoney, label, parseRupees, referenceSuffix } from "./format";
import { LoanSchedule, LoanSettlement } from "./settlement";
import { Repayment } from "./repayment";
import { RecordReferences } from "./record-references";

const fields = [
  ["requested_principal_paise", "Requested principal"],
  ["monthly_income_paise", "Synthetic monthly income"],
  ["monthly_obligations_paise", "Synthetic monthly obligations"],
] as const;

const emptyDraft: Draft = { requested_principal_paise: null, monthly_income_paise: null, monthly_obligations_paise: null };

function useOrigination(session: Session, reviewer = false, initialId?: string) {
  const [cases, setCases] = useState<ApplicationSummary[]>([]);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [casesCursor, setCasesCursor] = useState<string | null>(null);
  const [queueCursor, setQueueCursor] = useState<string | null>(null);
  const [selected, setSelected] = useState<Application | null>(null);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [recovery, setRecovery] = useState<PendingCommand | null>(null);
  const busy = useRef(false);
  const selection = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const queueRequest = reviewer ? reviewQueue(controller.signal) : Promise.resolve({ items: [], next_cursor: null });
    const selectedRequest = initialId ? application(initialId, controller.signal) : Promise.resolve(null);
    void Promise.all([applications(controller.signal), queueRequest, selectedRequest]).then(([own, available, initial]) => {
      setCases(own.items);
      setQueue(available.items);
      setSelected(initial);
      setCasesCursor(own.next_cursor);
      setQueueCursor(available.next_cursor);
    }).catch((cause) => {
      if (!controller.signal.aborted) setError(asError(cause));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => { controller.abort(); selection.current?.abort(); };
  }, [reviewer, initialId]);

  async function open(id: string) {
    if (busy.current || recovery) return;
    selection.current?.abort();
    const controller = new AbortController();
    selection.current = controller;
    setSelected(null);
    setError(null);
    setNotice("");
    setLoading(true);
    try {
      const record = await application(id, controller.signal);
      if (!controller.signal.aborted) setSelected(record);
    } catch (cause) {
      if (!controller.signal.aborted) setError(asError(cause));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  async function run(command: PendingCommand, retry = false) {
    if (busy.current || (recovery && !retry)) return false;
    busy.current = true;
    selection.current?.abort();
    setLoading(false);
    setPending(true);
    setError(null);
    setNotice("");
    try {
      let result;
      if (retry) {
        try { result = await commandOutcome(command); }
        catch (cause) {
          if (asError(cause).code !== "NOT_FOUND") throw cause;
        }
      }
      result ??= await sendCommand(command, session.csrf_token);
      const available = reviewer ? reviewQueue() : Promise.resolve({ items: [], next_cursor: null });
      const [record, own, next] = await Promise.all([application(result.target_id), applications(), available]);
      setSelected(record);
      setCases(own.items);
      setQueue(next.items);
      setCasesCursor(own.next_cursor);
      setQueueCursor(next.next_cursor);
      setRecovery(null);
      setNotice(actionMessages[command.name] ?? "Application updated.");
      return true;
    } catch (cause) {
      const problem = asError(cause);
      setError(problem);
      if (["AUTH_REQUIRED", "CSRF_FAILED"].includes(problem.code)) {
        window.location.reload();
        return false;
      }
      if (problem.code === "UNAVAILABLE" || problem.code === "TEMPORARY_UNAVAILABLE") {
        setRecovery(command);
      } else {
        setRecovery(null);
      }
      if (["STALE_REVISION", "OFFER_EXPIRED", "STATE_CONFLICT", "NOT_FOUND"].includes(problem.code)) {
        await Promise.allSettled([
          ...(selected ? [application(selected.id).then(setSelected).catch(() => setSelected(null))] : []),
          applications().then((response) => { setCases(response.items); setCasesCursor(response.next_cursor); }),
          ...(reviewer ? [reviewQueue().then((response) => {
            setQueue(response.items); setQueueCursor(response.next_cursor);
          })] : []),
        ]);
      }
      return false;
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  function act(name: string, path: string, data: object, method?: "PUT") {
    return run({ name, path, data, method, key: crypto.randomUUID() });
  }

  async function loadMore(kind: "cases" | "queue") {
    const cursor = kind === "cases" ? casesCursor : queueCursor;
    if (!cursor || loading || busy.current || recovery) return;
    busy.current = true;
    setLoading(true);
    setError(null);
    try {
      if (kind === "cases") {
        const result = await applications(undefined, cursor);
        setCases((existing) => [...existing, ...result.items.filter((item) => !existing.some(({ id }) => id === item.id))]);
        setCasesCursor(result.next_cursor);
      } else {
        const result = await reviewQueue(undefined, cursor);
        setQueue((existing) => [...existing, ...result.items.filter((item) => !existing.some(({ id }) => id === item.id))]);
        setQueueCursor(result.next_cursor);
      }
    } catch (cause) {
      setError(asError(cause));
    } finally {
      busy.current = false;
      setLoading(false);
    }
  }

  const feedback = (
    <div className="m2-feedback">
      {loading && <p role="status" className="notice">Loading applications…</p>}
      {pending && <p role="status" className="notice">Saving…</p>}
      {notice && <p role="status" className="notice">{notice}</p>}
      {error && <ErrorNotice error={error} />}
      {recovery && (
        <button className="secondary" type="button" disabled={pending} onClick={() => void run(recovery, true)}>
          Recover original request
        </button>
      )}
    </div>
  );

  return { cases, queue, casesCursor, queueCursor, selected, setSelected, loading,
    disabled: pending || !!recovery, act, open, loadMore, feedback };
}

const actionMessages: Record<string, string> = {
  create_application: "Draft created.", save_draft: "Draft saved. Review the details before submitting.",
  submit: "Application submitted for underwriting.", claim: "Case assigned to you.",
  decide: "Review decision recorded.", accept_offer: "Offer accepted. Your loan is awaiting disbursement.",
  withdraw: "Application withdrawn.",
};

function asError(cause: unknown) {
  return cause instanceof ApiError ? cause : new ApiError("UNAVAILABLE", "The request could not be confirmed.");
}

function ErrorNotice({ error }: { error: ApiError }) {
  const element = useRef<HTMLDivElement>(null);
  useEffect(() => { element.current?.focus(); }, [error]);
  return <div className="notice error" role="alert" tabIndex={-1} ref={element}>
    <p>{error.message}</p>
    {error.fields && <ul>{Object.entries(error.fields).map(([field, messages]) =>
      <li key={field}>{messages.join(" ")}</li>,
    )}</ul>}
  </div>;
}

function DraftForm({ initial, disabled, buttonLabel, onSave }: {
  initial: Draft; disabled: boolean; buttonLabel: string; onSave: (draft: Draft) => Promise<boolean>;
}) {
  const [invalid, setInvalid] = useState<ApiError | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const draft = { ...emptyDraft };
    for (const [field, caption] of fields) {
      try {
        draft[field] = parseRupees(String(values.get(field) ?? ""));
      } catch (cause) {
        setInvalid(new ApiError("INVALID_REQUEST", `${caption}: ${(cause as Error).message}`));
        return;
      }
    }
    setInvalid(null);
    await onSave(draft);
  }
  return <form className="m2-form" onSubmit={submit}>
    {invalid && <ErrorNotice error={invalid} />}
    <p className="supporting">Use synthetic amounts. Enter rupees with no more than two decimal places.</p>
    {fields.map(([field, caption]) => <div key={field} className="m2-field">
      <label htmlFor={field}>{caption} (₹)</label>
      <input id={field} name={field} inputMode="decimal" defaultValue={editableMoney(initial[field])} maxLength={17} />
    </div>)}
    <button type="submit" className="primary" disabled={disabled}>{buttonLabel}</button>
  </form>;
}

function DraftFacts({ draft }: { draft: Draft }) {
  return <dl className="record">{fields.map(([field, caption]) =>
    <div key={field}><dt>{caption}</dt><dd>{formatMoney(draft[field])}</dd></div>,
  )}</dl>;
}

function TermsFacts({ terms }: { terms: Terms }) {
  return <dl className="record">
    <div><dt>Principal</dt><dd>{formatMoney(terms.principal_paise)}</dd></div>
    <div><dt>Nominal annual interest</dt><dd>{(terms.annual_rate_bps / 100).toFixed(2)}%</dd></div>
    <div><dt>Monthly installments</dt><dd>{terms.term}</dd></div>
    <div><dt>Regular installment</dt><dd>{formatMoney(terms.regular_installment_paise)}</dd></div>
    <div><dt>Final installment</dt><dd>{formatMoney(terms.final_installment_paise)}</dd></div>
    <div><dt>Fees</dt><dd>{formatMoney(terms.fee_paise)}</dd></div>
    <div><dt>Total repayment</dt><dd>{formatMoney(terms.total_paise)}</dd></div>
  </dl>;
}

function CaseList({ items, title, disabled, action, more, selected, brief = false }: {
  items: { id: string; state: string; updated_at?: string }[]; title: string; disabled: boolean; action: (id: string) => void;
  more?: () => void;
  selected?: string;
  brief?: boolean;
}) {
  return <section className="case-list" aria-label={title}>
    <h3>{title}</h3>
    {items.length ? <ul>{items.map((item) => <li key={item.id}>
      <button className="case-link" type="button" disabled={disabled} aria-pressed={selected ? selected === item.id : undefined} onClick={() => action(item.id)}>
        {brief ? <span><strong>{selected === item.id ? "Selected application" : "Application"}</strong>
          <span className="case-reference secondary-reference">Ref. {referenceSuffix(item.id)}{item.updated_at ? ` · ${formatDate(item.updated_at)}` : ""}</span>
        </span> : <span className="case-reference">{item.id}</span>}
        <span className="status-label" data-status={item.state}>{label(item.state)}</span>
      </button>
    </li>)}</ul> : <p className="supporting">No applications in this view.</p>}
    {more && <button type="button" className="secondary" disabled={disabled} onClick={more}>Load more cases</button>}
  </section>;
}

function Confirm({ title, children, button, disabled, onConfirm, onCancel }: {
  title: string; children: ReactNode; button: string; disabled: boolean; onConfirm: () => void; onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return <section className="confirm-pane" aria-labelledby="confirm-action">
    <h3 id="confirm-action" tabIndex={-1} ref={heading}>{title}</h3>
    {children}
    <div className="m2-actions">
      <button type="button" className="primary" disabled={disabled} onClick={onConfirm}>{button}</button>
      <button type="button" className="secondary" disabled={disabled} onClick={onCancel}>Cancel</button>
    </div>
  </section>;
}

export function LoanSummary({ id, session, overview = false }: { id: string; session: Session; overview?: boolean }) {
  const [record, setRecord] = useState<Loan | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [attempt, setAttempt] = useState(0);
  const repaymentFocused = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    let interval: number | undefined;
    async function load() {
      try {
        const data = await loan(id, controller.signal);
        if (controller.signal.aborted) return;
        setRecord(data);
        setError(null);
        if (data.state !== "closed") interval = window.setTimeout(() => void load(), 5_000);
      } catch (cause) {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.code === "AUTH_REQUIRED") {
          window.location.replace("/sign-in?expired=1");
          return;
        }
        setError(asError(cause));
      }
    }
    void load();
    return () => { controller.abort(); window.clearInterval(interval); };
  }, [id, attempt]);
  useEffect(() => {
    if (!record?.schedule.length || overview || repaymentFocused.current || window.location.hash !== "#repayments") return;
    const heading = document.getElementById("repayments");
    heading?.focus();
    repaymentFocused.current = !!heading;
  }, [record, overview]);
  const loanPath = `/portal/loans/${encodeURIComponent(id)}`;
  return <section className="loan-statement" aria-label="Accepted loan">
    {error ? <><ErrorNotice error={error} /><button type="button" className="secondary" onClick={() => setAttempt(attempt + 1)}>Retry loan status</button></> : record
      ? <><section className="loan-hero" aria-label="Loan balance and status">
          <div>
            <h2 className="loan-amount-label">{record.schedule.length ? "Amount due" : "Accepted principal"}</h2>
            <p className="money">{formatMoney(record.schedule.length ? record.current_due_paise : record.terms.principal_paise)}</p>
            <p className="supporting">As of {formatDate(record.as_of_date + "T00:00:00+05:30")} IST</p>
            {!!record.schedule.length && <div className="m2-actions">
              <a className="primary" href="#schedule">View repayment schedule</a>
              {record.allowed_actions.includes("repay") && <a className="loan-hero-link" href={overview ? `${loanPath}#repayments` : "#repayments"}>Go to repayment</a>}
            </div>}
          </div>
          <div className="loan-hero-facts">
            <span className="status-label" data-status={record.state} role="status">{label(record.state)}</span>
            {!!record.schedule.length && <dl className="record">
              <div><dt>Principal outstanding</dt><dd>{formatMoney(record.principal_outstanding_paise)}</dd></div>
              <div><dt>Overdue amount</dt><dd>{formatMoney(record.overdue_paise)}</dd></div>
              <div><dt>Booked interest due</dt><dd>{formatMoney(record.booked_interest_due_paise)}</dd></div>
            </dl>}
          </div>
        </section>
        <div className="loan-statement-columns">
          <div className="loan-statement-flow">
            <LoanSchedule record={record} />
            {!overview && !!record.schedule.length && <Repayment key={record.id} record={record} session={session} refresh={() => setAttempt((value) => value + 1)} />}
          </div>
          <aside className="loan-statement-flow" aria-label="Loan terms and settlement">
            <section className="statement-panel">
              <h3>Loan terms</h3>
              <TermsFacts terms={record.terms} />
              <RecordReferences entries={[["Loan reference", record.id]]} />
            </section>
            {overview && !!record.schedule.length && <section className="statement-panel">
              <h3>Payment receipts</h3>
              {record.receipt_links.length ? <a href={`${loanPath}#repayments`}>View confirmed receipts</a>
                : <p className="supporting">No confirmed repayment receipts for this loan.</p>}
            </section>}
            <LoanSettlement record={record} />
          </aside>
        </div>
      </>
      : <p role="status" className="notice loan-detail-loading">Loading accepted loan…</p>}
  </section>;
}

export function ApplicationSpotlight({ application }: { application: Application | null }) {
  if (!application) return <section className="statement-panel" aria-labelledby="no-applications">
    <h2 id="no-applications">No applications yet</h2>
    <p className="supporting">Start a new application when you are ready to review your loan options.</p>
  </section>;

  const linkedLoan = application.state === "accepted" ? application.loan_id : undefined;
  const reviewingOffer = application.allowed_actions.includes("accept_offer") && !!application.offer;
  const editable = application.allowed_actions.includes("save_draft");
  const decision = linkedLoan ? "Offer accepted" : label(application.state);
  const displayedOffer = reviewingOffer || linkedLoan ? application.offer : undefined;
  const amount = displayedOffer?.principal_paise ?? application.draft?.requested_principal_paise;
  const amountLabel = displayedOffer ? linkedLoan ? "Accepted loan principal" : "Offered principal" : "Requested principal";
  const applicationPath = `/portal/applications/${encodeURIComponent(application.id)}`;
  const action = linkedLoan ? {
    title: "Review your loan", copy: "See the balance, repayment schedule and receipts for this loan.",
    href: `/portal/loans/${encodeURIComponent(linkedLoan)}`, label: "View linked loan",
  } : reviewingOffer ? {
    title: "Review your offer", copy: "Check the loan terms before deciding whether to accept.",
    href: `${applicationPath}/offer`, label: "Review offer",
  } : editable ? {
    title: application.state === "changes_requested" ? "Review requested changes" : "Continue your application",
    copy: "Review your saved information before you submit it.",
    href: applicationPath, label: "Review draft",
  } : {
    title: "View the application decision", copy: "Open the application to review its recorded status and details.",
    href: applicationPath, label: "View application",
  };

  return <section className="statement-panel application-spotlight" aria-labelledby="application-title">
    <div className="application-decision">
      <p className="eyebrow">Selected application</p>
      <h2 id="application-title">{decision}</h2>
      <p className="supporting">Updated {formatDate(application.updated_at)} IST</p>
    </div>
    <div className="application-next">
      {amount != null && <div><p className="supporting">{amountLabel}</p><p className="money">{formatMoney(amount)}</p></div>}
      <div><h3>{action.title}</h3><p className="supporting">{action.copy}</p>
        <a className="primary action-link" href={action.href}>{action.label}</a></div>
    </div>
    <RecordReferences entries={[["Application reference", application.id]]} />
  </section>;
}

export function BorrowerJourney({ session, initialId, featuredId, onActivity }: {
  session: Session; initialId?: string; featuredId?: string; onActivity: () => void;
}) {
  const workspace = useOrigination(session, false, initialId);
  const [mode, setMode] = useState<"details" | "create" | "edit">("details");
  const [confirmation, setConfirmation] = useState<"accept_offer" | "submit" | "withdraw" | null>(null);
  const record = workspace.selected;
  const offer = record?.offer;
  const actions = record?.allowed_actions ?? [];
  const disabled = workspace.disabled || workspace.loading;
  function open(id: string) { onActivity(); setMode("details"); setConfirmation(null); void workspace.open(id); }
  async function confirm() {
    if (!record || !confirmation) return;
    const payload = { expected_revision: record.revision, ...(confirmation === "accept_offer" && offer
      ? { offer_id: offer.id, terms_version: offer.terms_version } : {}) };
    const route = confirmation === "accept_offer" ? "accept" : confirmation;
    setConfirmation(null);
    await workspace.act(confirmation, `applications/${record.id}/${route}`, payload);
  }
  return <section className="m2 borrower-applications" aria-labelledby="borrower-applications">
    <div className="m2-heading">
      <h2 id="borrower-applications">Application history</h2>
      <button type="button" className="primary" disabled={disabled}
        onClick={() => { onActivity(); workspace.setSelected(null); setMode("create"); setConfirmation(null); }}>New application</button>
    </div>
    {workspace.feedback}
    <div className={featuredId && !record && mode === "details" ? "application-history-only" : "work-columns"}>
      <CaseList title="Your cases" items={workspace.cases} disabled={disabled} action={open} brief selected={record?.id ?? featuredId}
        more={workspace.casesCursor ? () => void workspace.loadMore("cases") : undefined} />
      <div className="case-content">
        {mode === "create" && <>
          <FocusHeading>New application draft</FocusHeading>
          <DraftForm initial={emptyDraft} disabled={disabled} buttonLabel="Create draft" onSave={async (draft) => {
            const saved = await workspace.act("create_application", "applications", { draft });
            if (saved) setMode("details");
            return saved;
          }} />
        </>}
        {mode === "edit" && record?.draft && <>
          <FocusHeading>Edit application draft</FocusHeading>
          <DraftForm key={record.id} initial={record.draft} disabled={disabled} buttonLabel="Save and review" onSave={async (draft) => {
            const saved = await workspace.act("save_draft", `applications/${record.id}`,
              { draft, expected_revision: record.revision }, "PUT");
            if (saved) setMode("details");
            return saved;
          }} />
        </>}
        {!record && !featuredId && mode === "details" && <p className="supporting">Select a case to review its details.</p>}
        {mode === "details" && record && <>
          <div className="m2-heading"><FocusHeading key={record.id}>{actions.includes("submit") ? "Review application" : "Application detail"}</FocusHeading>
            <span className="status-label" data-status={record.state}>{label(record.state)}</span></div>
          {record.draft && <DraftFacts draft={record.draft} />}
          {record.estimate && !offer && <section><h3>Indicative terms</h3><TermsFacts terms={record.estimate} /></section>}
          {record.borrower_outcome && <section>
            <h3>Assessment explanation</h3>
            <p><strong>{label(record.borrower_outcome.result)}</strong></p>
            <ul>{record.borrower_outcome.reasons.map((reason, index) => <li key={index}>
              {reason.message}{reason.field ? ` ${fields.find(([field]) => field === reason.field)?.[1] ?? ""}` : ""}
            </li>)}</ul>
          </section>}
          {offer && <section className="offer-terms">
            <h3>Simulated loan terms</h3>
            <p className="supporting">Terms version {offer.terms_version} · Expires {formatDateTime(offer.expires_at)}</p>
            {!initialId && <a href={`/portal/applications/${record.id}/offer`}>Open offer page</a>}
            <TermsFacts terms={offer} />
            {record.state === "expired" && <p className="notice">This offer has expired.</p>}
          </section>}
          {record.loan_id && <>
            <LoanSummary key={record.loan_id} id={record.loan_id} session={session} />
            <p><a href={`/portal/loans/${record.loan_id}`}>Open loan page</a></p>
          </>}
          {confirmation && <Confirm
            title={confirmation === "accept_offer" ? "Review acceptance" : confirmation === "submit" ? "Confirm submission" : "Confirm withdrawal"}
            button={confirmation === "accept_offer" ? "Accept simulated offer" : confirmation === "submit" ? "Confirm submission" : "Confirm withdrawal"}
            disabled={disabled} onConfirm={() => void confirm()} onCancel={() => setConfirmation(null)}>
            <p>{confirmation === "accept_offer" && offer
              ? `Accept the offer for ${formatMoney(offer.principal_paise)} with total repayment of ${formatMoney(offer.total_paise)}.`
              : confirmation === "submit" ? "Submit these saved inputs for underwriting." : "Withdraw this application from review."}</p>
          </Confirm>}
          {!confirmation && <div className="m2-actions">
            {actions.includes("save_draft") && <button type="button" className="secondary" disabled={disabled} onClick={() => setMode("edit")}>Edit draft</button>}
            {actions.includes("submit") && <button type="button" className="primary" disabled={disabled} onClick={() => setConfirmation("submit")}>Submit for underwriting</button>}
            {actions.includes("accept_offer") && <button type="button" className="primary" disabled={disabled} onClick={() => setConfirmation("accept_offer")}>Review acceptance</button>}
            {actions.includes("withdraw") && <button type="button" className="secondary" disabled={disabled} onClick={() => setConfirmation("withdraw")}>Withdraw application</button>}
          </div>}
          <Timeline record={record} />
          <RecordReferences entries={[["Application reference", record.id]]} />
        </>}
      </div>
    </div>
  </section>;
}

function FocusHeading({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return <h3 ref={ref} tabIndex={-1}>{children}</h3>;
}

function Timeline({ record }: { record: Application }) {
  if (!record.timeline?.length) return null;
  return <section><h3>Application history</h3><ol className="m2-timeline">
    {record.timeline.map((event) => <li key={event.id}>
      <strong>{label(event.action)}</strong> · {label(event.outcome)}
      <span className="supporting"> {formatDateTime(event.occurred_at)}</span>
    </li>)}
  </ol></section>;
}

export function ReviewerJourney({ session, initialId }: { session: Session; initialId?: string }) {
  const workspace = useOrigination(session, true, initialId);
  const record = workspace.selected;
  const evidence = record?.review_evidence;
  const disabled = workspace.disabled || workspace.loading;
  function claim(id: string) {
    const item = workspace.queue.find((entry) => entry.id === id);
    if (item) void workspace.act("claim", `applications/${id}/claim`, { expected_revision: item.revision });
  }
  return <section className="m2 reviewer-workspace" aria-labelledby="review-cases">
    <div className="m2-heading"><h2 id="review-cases">Case workspace</h2></div>
    {workspace.feedback}
    <div className="work-columns reviewer-columns">
      <div className="statement-panel review-queue">
        <section className="case-list" aria-label="Available to claim">
          <h3>Available to claim</h3>
          {workspace.queue.length ? <ul>{workspace.queue.map((item) => <li key={item.id} className="queue-item">
            <span className="case-reference">{item.id}</span>
            <button type="button" className="secondary" disabled={disabled} onClick={() => claim(item.id)}
              aria-label={`Claim case ${item.id}`}>Claim case</button>
          </li>)}</ul> : <p className="supporting">No unclaimed applications in your scope.</p>}
          {workspace.queueCursor && <button type="button" className="secondary" disabled={disabled}
            onClick={() => void workspace.loadMore("queue")}>Load more available cases</button>}
        </section>
        <CaseList title="Assigned to me" items={workspace.cases} disabled={disabled} selected={record?.id}
          action={(id) => void workspace.open(id)}
          more={workspace.casesCursor ? () => void workspace.loadMore("cases") : undefined} />
      </div>
      <div className="case-content">
        {!record && <div className="statement-panel reviewer-empty"><h3>Case evidence</h3>
          <p className="supporting">Claim a case or open an assigned application.</p></div>}
        {record && <>
          <div className="m2-heading statement-panel case-heading">
            <div><FocusHeading key={record.id}>Case detail</FocusHeading>
              <p className="case-reference">{record.id}</p></div>
            <div className="case-heading-actions"><span className="status-label" data-status={record.state}>{label(record.state)}</span>
              {!initialId && <a href={`/review/cases/${record.id}`}>Open case page</a>}</div>
          </div>
          {evidence && <section className="underwriting-proof" aria-label="Frozen underwriting evidence">
            <div className="statement-panel affordability-band">
              <div>
                <h3>Frozen underwriting evidence</h3>
                <p className="eyebrow">Affordability ratio</p>
                <p className="money">{evidence.ratio_percent_display === null ? "Unavailable" : `${evidence.ratio_percent_display}%`}</p>
                <p className="supporting">Policy v{evidence.policy_version} · Product v{evidence.product_version}</p>
              </div>
              <div className="affordability-context">
                <span className="status-label" data-status={evidence.result}>{label(evidence.result)}</span>
                <p>Recommended ≤ {evidence.recommended_max_percent}% · Eligible ≤ {evidence.eligible_max_percent}%</p>
                <ul>{evidence.reasons.map((reason, index) => <li key={index}>{label(reason.code.toLowerCase())}</li>)}</ul>
              </div>
            </div>
            <div className="review-proof-columns">
              <section className="statement-panel">
                <h3>Frozen inputs</h3>
                <DraftFacts draft={evidence.frozen_inputs} />
                <dl className="record"><div><dt>Largest monthly installment</dt><dd>{formatMoney(evidence.largest_installment_paise)}</dd></div></dl>
              </section>
              {evidence.review_history.length > 0 && <section className="statement-panel"><h3>Decision history</h3><ul className="evidence-list">
              {evidence.review_history.map((decision) => <li key={decision.decided_at}>
                <strong>{label(decision.disposition)}</strong><p>{decision.reason}</p>
                <span className="supporting">{formatDateTime(decision.decided_at)}</span>
                {decision.exception_reason && <p>Exception: {decision.exception_reason}</p>}
              </li>)}
              </ul></section>}
            </div>
          </section>}
          {evidence && record.allowed_actions.includes("decide") && <DecisionForm
            key={`${record.id}:${record.revision}`} record={record} disabled={disabled}
            onDecision={(data) => workspace.act("decide", `applications/${record.id}/decision`, {
              ...data, submission_id: record.submission_id, expected_revision: record.revision,
            })} />}
          <div className="statement-panel review-activity"><Timeline record={record} /></div>
        </>}
      </div>
    </div>
  </section>;
}

function DecisionForm({ record, disabled, onDecision }: {
  record: Application; disabled: boolean; onDecision: (data: Record<string, string>) => Promise<boolean>;
}) {
  const needsCorrection = record.review_evidence?.result === "needs_correction";
  const [decision, setDecision] = useState(needsCorrection ? "request_correction" : "decline");
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  const manual = record.review_evidence?.result === "manual_review";
  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    setDraft({ decision, reason: String(values.get("reason")), exception_reason: String(values.get("exception_reason") ?? "") });
  }
  return <section className="decision-pane statement-panel" aria-label="Staff decision">
    <h3>Staff decision</h3>
    <form className="m2-form" onSubmit={review} hidden={!!draft}>
      <div className="m2-field"><label htmlFor="decision">Decision</label>
        <select id="decision" value={decision} onChange={(event) => setDecision(event.target.value)}>
          <option value="request_correction" disabled={!needsCorrection}>Request correction</option>
          <option value="decline">Decline</option>
          <option value="approve" disabled={!record.review_evidence?.approval_permitted}>Approve</option>
        </select></div>
      <div className="m2-field"><label htmlFor="decision-reason">Decision reason</label>
        <textarea id="decision-reason" name="reason" required maxLength={500} /></div>
      {decision === "approve" && manual && <div className="m2-field"><label htmlFor="exception-reason">Exception reason</label>
        <textarea id="exception-reason" name="exception_reason" required maxLength={500} /></div>}
      <button type="submit" className="primary" disabled={disabled}>Review decision</button>
    </form>
    {draft && <Confirm title="Confirm staff decision" button="Record decision" disabled={disabled}
      onConfirm={() => { setDraft(null); void onDecision(draft); }} onCancel={() => setDraft(null)}>
      <p><strong>{label(draft.decision)}</strong> · {draft.reason}</p>
      {draft.exception_reason && <p>Exception: {draft.exception_reason}</p>}
    </Confirm>}
  </section>;
}
