export type Session = {
  authenticated: boolean;
  csrf_token: string;
  user: { id: string; display_name: string; role: string } | null;
};

export type ApplicationSummary = {
  id: string;
  state: string;
  revision: number;
  updated_at: string;
  allowed_actions: string[];
};

export type Draft = {
  requested_principal_paise: number | null;
  monthly_income_paise: number | null;
  monthly_obligations_paise: number | null;
};

export type Terms = {
  currency: "INR"; principal_paise: number; annual_rate_bps: number; term: number;
  fee_paise: number; regular_installment_paise: number; final_installment_paise: number; total_paise: number;
};

export type Evidence = {
  policy_version: number; product_version: number; result: string; frozen_inputs: Draft;
  largest_installment_paise: number | null; ratio_percent_display: string | null;
  recommended_max_percent: number; eligible_max_percent: number; approval_permitted: boolean;
  reasons: { code: string; values: Record<string, string | number> }[];
  review_history: { disposition: string; reason: string; exception_reason: string; decided_at: string }[];
};

export type Application = ApplicationSummary & {
  draft?: Draft; estimate?: Terms | null; offer?: Terms & { id: string; terms_version: number; expires_at: string };
  submission_id?: string; loan_id?: string; review_evidence?: Evidence;
  borrower_outcome?: { result: string; reasons: { code: string; message: string; field?: string }[] };
  timeline?: { id: string; action: string; outcome: string; occurred_at: string; actor_label: string }[];
};

export type Transfer = {
  id: string; loan_id: string; status: "pending" | "unknown" | "confirmed" | "definitively_failed";
  kind: "disbursement" | "repayment"; receipt_id?: string;
  amount_paise: number; requested_at: string; updated_at: string; message_code: string;
  recovered: boolean; settled_at: string | null; attention?: boolean; attempts?: number;
  rail_reference?: string; rail_position?: string; journal_id?: string;
};
export type LoanRow = { id: string; state: string; revision: number; allowed_actions: string[] };
export type Loan = LoanRow & {
  terms: Terms; principal_outstanding_paise: number; current_due_paise: number; as_of_date: string;
  booked_interest_due_paise: number; overdue_paise: number; closed_at: string | null; closed_cutoff: string | null;
  settlement_history: Transfer[];
  receipt_links: string[];
  schedule: { number: number; due_date: string; principal_paise: number; interest_paise: number; status: string;
    paid_principal_paise: number; paid_interest_paise: number; remaining_paise: number }[];
};
export type Receipt = { id: string; settled_at: string; amount_paise: number; currency: "INR";
  allocations: { installment_number: number; principal_paise: number; interest_paise: number }[] };
export type ReconciliationRun = { id: string; cutoff_position: string; complete: boolean; updated_at: string;
  staged_through: string; totals: Record<string, number> | null };
export type ReconciliationException = { id: string; kind: string; status: string; observed_at: string; revision: number;
  blocking: boolean; evidence_ref: string; loan_id: string | null; operation_id: string | null;
  application?: Record<string, unknown>; simulator?: Record<string, unknown>;
  attestations?: { id: string; action: string; reason: string; occurred_at: string }[] };
export type AuditEvent = { id: string; occurred_at: string; actor_id: number | null; actor_label: string;
  action: string; outcome: string; target_id: string; correlation_id: string; references: Record<string, string> };
export type Journal = { id: string; economic_reference: string; origin_id: string; effective_date: string; booked_at: string; currency: string;
  lines?: { number: number; side: "D" | "C"; account_code: string; amount_paise: number }[] };
export type QueueItem = { id: string; state: string; revision: number; submitted_at: string };
export type Page<T> = { items: T[]; next_cursor: string | null };
export type CommandResult = { target_id: string; revision: number; linked_id?: string; operation_id?: string };
export type PendingCommand = {
  path: string; name: string; key: string; data: object; method?: "POST" | "PUT";
};

export class ApiError extends Error {
  constructor(readonly code: string, message: string, readonly fields?: Record<string, string[]>) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const timeout = AbortSignal.timeout(10_000);
  let response: Response;
  try {
    response = await fetch(`/api/v1/${path}`, {
      ...init,
      signal: init.signal ? AbortSignal.any([init.signal, timeout]) : timeout,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError("UNAVAILABLE", "Duespan is unavailable. Check your connection and try again.");
  }

  if (response.status === 204) return undefined as T;
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload) {
    throw new ApiError(
      payload?.error?.code ?? "UNAVAILABLE",
      payload?.error?.message ?? "Duespan is unavailable. Try again shortly.",
      payload?.error?.fields,
    );
  }
  return payload as T;
}

export const sessionState = (signal?: AbortSignal) => request<Session>("session", { signal });

export function signIn(username: string, password: string, token: string, signal: AbortSignal) {
  return request<Session>("session/login", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRFToken": token },
    body: JSON.stringify({ username, password }),
    signal,
  });
}

export function signOut(token: string, signal: AbortSignal) {
  return request<void>("session/logout", { method: "POST", headers: { "X-CSRFToken": token }, signal });
}

export async function latestApplication(signal: AbortSignal) {
  const page = await request<{ items: ApplicationSummary[] }>("applications?limit=1", { signal });
  const first = page.items[0];
  return first ? application(first.id, signal) : null;
}

export const application = (id: string, signal?: AbortSignal) =>
  request<Application>(`applications/${encodeURIComponent(id)}`, { signal });
const withCursor = (path: string, cursor?: string) => cursor ? `${path}?cursor=${encodeURIComponent(cursor)}` : path;
export const applications = (signal?: AbortSignal, cursor?: string) =>
  request<Page<ApplicationSummary>>(withCursor("applications", cursor), { signal });
export const reviewQueue = (signal?: AbortSignal, cursor?: string) =>
  request<Page<QueueItem>>(withCursor("review-queue", cursor), { signal });
export const loan = (id: string, signal?: AbortSignal) => request<Loan>(`loans/${encodeURIComponent(id)}`, { signal });
export type BorrowerLoanRow = LoanRow & Pick<Loan, "principal_outstanding_paise" | "as_of_date">;
export const borrowerLoans = (signal?: AbortSignal, cursor?: string) =>
  request<Page<BorrowerLoanRow>>(withCursor("loans", cursor), { signal });
export const eligibleLoans = (signal: AbortSignal, cursor?: string) => request<Page<LoanRow>>(
  `loans?state=awaiting_disbursement${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`, { signal });
export const transfers = (signal: AbortSignal, status = "", cursor?: string) => {
  const query = new URLSearchParams();
  if (status) query.set("status", status);
  if (cursor) query.set("cursor", cursor);
  return request<Page<Transfer>>(`operations?${query}`, { signal });
};
export const transfer = (id: string, signal: AbortSignal) =>
  request<Transfer>(`operations/${encodeURIComponent(id)}`, { signal });

export function recoverFinancialCommand(command: PendingCommand, loanId: string, csrf: string, seal = false) {
  const headers = { "Idempotency-Key": command.key, "X-CSRFToken": csrf, "Content-Type": "application/json" };
  const path = `command-outcomes/${command.name}`;
  return seal ? request<{ state: string; operation_id?: string }>(`${path}/seal`, {
    method: "POST", headers, body: JSON.stringify({ loan_id: loanId }),
  }) : request<{ state: string; result?: CommandResult }>(path, { headers });
}

export const receipt = (loanId: string, id: string, signal?: AbortSignal) =>
  request<Receipt>(`loans/${encodeURIComponent(loanId)}/receipts/${encodeURIComponent(id)}`, { signal });
export const reconciliationRuns = (signal: AbortSignal, cursor?: string) =>
  request<Page<ReconciliationRun>>(withCursor("reconciliation/runs", cursor), { signal });
export const reconciliationExceptions = (query: URLSearchParams, signal: AbortSignal) =>
  request<Page<ReconciliationException>>(`reconciliation/exceptions?${query}`, { signal });
export const reconciliationException = (id: string, signal?: AbortSignal) =>
  request<ReconciliationException>(`reconciliation/exceptions/${encodeURIComponent(id)}`, { signal });
export const auditEvents = (query: URLSearchParams, signal: AbortSignal) =>
  request<Page<AuditEvent>>(`audit/events?${query}`, { signal });
export const auditJournals = (signal: AbortSignal, cursor?: string) =>
  request<Page<Journal>>(withCursor("audit/journals", cursor), { signal });
export const auditJournal = (id: string, signal?: AbortSignal) =>
  request<Journal>(`audit/journals/${encodeURIComponent(id)}`, { signal });

export function sendCommand(command: PendingCommand, csrf: string) {
  return request<CommandResult>(command.path, {
    method: command.method ?? "POST",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, "Idempotency-Key": command.key },
    body: JSON.stringify(command.data),
  });
}

export async function commandOutcome(command: PendingCommand) {
  const data = await request<{ state: string; result: CommandResult }>(
    `command-outcomes/${encodeURIComponent(command.name)}`, { headers: { "Idempotency-Key": command.key } },
  );
  return data.result;
}
