"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, latestApplication, sessionState, signIn, signOut, type Application, type Session } from "./api";
import { ApplicationSpotlight, BorrowerJourney, LoanSummary, ReviewerJourney } from "./origination";
import { BorrowerLoans } from "./borrower-loans";
import { OperationsWorkspace } from "./settlement";
import { AuditJournals, AuditWorkspace, ReconciliationWorkspace } from "./evidence";

type View =
  | { status: "loading" }
  | { status: "ready"; session: Session; application: Application | null }
  | { status: "error"; message: string; denied: boolean; session: Session | null };

function showError(error: unknown) {
  return error instanceof ApiError ? error.message : "Duespan is unavailable. Try again shortly.";
}

export default function Workspace({ screen, caseId, loanId, transferId, reconciliation = false, loanIndex = false, auditJournals = false, journalId }: {
  screen: "sign-in" | "portal" | "review" | "operations" | "audit";
  caseId?: string; loanId?: string; transferId?: string; reconciliation?: boolean;
  loanIndex?: boolean; auditJournals?: boolean; journalId?: string;
}) {
  const [view, setView] = useState<View>({ status: "loading" });
  const [formError, setFormError] = useState("");
  const [pending, setPending] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [resuming, setResuming] = useState(false);
  const [showOverview, setShowOverview] = useState(!caseId && !loanId && !loanIndex);
  const active = useRef<AbortController | null>(null);
  const frame = useRef<HTMLDivElement>(null);
  const errorRegion = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("duespan-session");
    setResuming(screen === "sign-in" && new URLSearchParams(window.location.search).has("expired"));
    function load() {
      active.current?.abort();
      const controller = new AbortController();
      active.current = controller;
      if (frame.current) frame.current.style.visibility = "visible";
      setView({ status: "loading" });
      setPending(false);
      let current: Session | null = null;
      void (async () => {
        try {
          current = await sessionState(controller.signal);
          if (controller.signal.aborted) return;
          if (screen !== "sign-in" && !current.authenticated) {
            window.location.replace("/sign-in?expired=1");
            return;
          }
          if (screen === "sign-in" && current.authenticated) {
            window.location.replace(homeFor(current));
            return;
          }
          if (screen === "portal" && current.user?.role !== "borrower") {
            throw new ApiError("FORBIDDEN", "This workspace is available to borrower accounts.");
          }
          if (screen === "review" && current.user?.role !== "reviewer") {
            throw new ApiError("FORBIDDEN", "This workspace is available to reviewer accounts.");
          }
          if (screen === "operations" && current.user?.role !== "operations") {
            throw new ApiError("FORBIDDEN", "This workspace is available to operations accounts.");
          }
          if (screen === "audit" && current.user?.role !== "auditor") {
            throw new ApiError("FORBIDDEN", "This workspace is available to auditor accounts.");
          }
          const application = screen === "portal" && !caseId && !loanId && !loanIndex
            ? await latestApplication(controller.signal) : null;
          if (!controller.signal.aborted) setView({ status: "ready", session: current, application });
        } catch (error) {
          if (controller.signal.aborted) return;
          if (error instanceof ApiError && error.code === "AUTH_REQUIRED") {
            window.location.replace("/sign-in?expired=1");
            return;
          }
          setView({
            status: "error", message: showError(error), session: current,
            denied: error instanceof ApiError && error.code === "FORBIDDEN",
          });
        }
      })();
    }

    function hide() {
      active.current?.abort();
      if (frame.current) frame.current.style.visibility = "hidden";
    }
    function onShow(event: PageTransitionEvent) {
      if (event.persisted) load();
    }
    function onVisibility() {
      if (document.visibilityState === "visible" && screen !== "sign-in") load();
    }
    load();
    window.addEventListener("pageshow", onShow);
    window.addEventListener("pagehide", hide);
    document.addEventListener("visibilitychange", onVisibility);
    if (channel) channel.onmessage = load;
    return () => {
      active.current?.abort();
      window.removeEventListener("pageshow", onShow);
      window.removeEventListener("pagehide", hide);
      document.removeEventListener("visibilitychange", onVisibility);
      channel?.close();
    };
  }, [screen, attempt, caseId, loanId, loanIndex]);

  useEffect(() => {
    if (formError || view.status === "error") errorRegion.current?.focus();
  }, [formError, view.status]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (view.status !== "ready" || pending) return;
    const fields = new FormData(event.currentTarget);
    const controller = new AbortController();
    active.current?.abort();
    active.current = controller;
    setPending(true);
    setFormError("");
    try {
      const signedIn = await signIn(
        String(fields.get("username")), String(fields.get("password")), view.session.csrf_token, controller.signal,
      );
      if (!controller.signal.aborted) {
        notifySessionChange();
        window.location.replace(homeFor(signedIn));
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "CSRF_FAILED") setAttempt((value) => value + 1);
      setFormError(showError(error));
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  async function endSession() {
    if (view.status === "loading" || !view.session || pending) return;
    const controller = new AbortController();
    active.current?.abort();
    active.current = controller;
    setPending(true);
    setFormError("");
    try {
      await signOut(view.session.csrf_token, controller.signal);
      if (!controller.signal.aborted) {
        notifySessionChange();
        window.location.replace("/sign-in");
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "CSRF_FAILED") setAttempt((value) => value + 1);
      setFormError(showError(error));
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  const portal = screen === "portal";
  const reviewing = screen === "review";
  const operating = screen === "operations";
  const auditing = screen === "audit";
  const signedInView = portal || reviewing || operating || auditing;
  const application = view.status === "ready" ? view.application : null;
  const identity = auditing ? "Auditor workspace" : operating ? "Operations console" : reviewing ? "Reviewer workspace" : "Borrower portal";
  const authorizedWorkspace = signedInView && view.status === "ready" && !!view.session.user;
  const navigation = portal ? [
      { label: "Applications", href: "/portal", current: !loanIndex && !loanId },
      { label: "Loans", href: "/portal/loans", current: loanIndex || !!loanId },
    ]
    : reviewing ? [{ label: "Case workspace", href: "/review", current: true }]
    : operating ? [
      { label: "Transfers", href: "/operations", current: !reconciliation },
      { label: "Reconciliation", href: "/operations/reconciliation", current: reconciliation },
    ] : [
      { label: "Activity", href: "/audit", current: !auditJournals },
      { label: "Journals", href: "/audit/journals", current: auditJournals },
    ];
  return (
    <div ref={frame} className={`workspace ${signedInView ? "workspace-shell" : "guest-shell"}`}>
      <a className="skip" href="#content">Skip to content</a>
      <aside className="workspace-frame" aria-label="Duespan">
        <span className="brand"><span className="mark" aria-hidden="true">Ⅱ</span>Duespan</span>
        {authorizedWorkspace && <>
          <p className="frame-context">{identity}</p>
          <nav className="workspace-links" aria-label="Workspace navigation">
            {navigation.map((item) => <a key={item.href} href={item.href} aria-current={item.current ? "page" : undefined}>{item.label}</a>)}
          </nav>
        </>}
        <span className="frame-foot">Simulation workspace</span>
      </aside>
      <div className="workspace-body">
      {signedInView && <header className="workspace-bar">
        <span>{authorizedWorkspace ? identity : "Duespan"}</span>
        {view.status !== "loading" && view.session?.authenticated && <div className="account-controls">
          <span>{view.session.user?.display_name}</span>
          <button className="secondary" type="button" onClick={endSession} disabled={pending}>Sign out</button>
        </div>}
      </header>}
      <main id="content" tabIndex={-1} className={signedInView ? "statement" : "sign-in"}>
        <div className="page-title">
          {!signedInView && <p className="eyebrow">Demo access</p>}
          <h1>{auditing ? auditJournals ? journalId ? "Journal detail" : "Journals" : "Audit evidence" : operating ? reconciliation ? "Reconciliation" : "Disbursements" : reviewing ? "Underwriting" : loanId ? "Loan overview" : loanIndex ? "Your loans" : portal ? "Application overview" : "Sign in to Duespan"}</h1>
        </div>
        {view.status === "loading" && <p className="notice" role="status">Loading secure session…</p>}
        {!signedInView && resuming && view.status === "ready" && (
          <p className="notice" role="status">Sign in again to continue to your application.</p>
        )}
        {(formError || view.status === "error") && (
          <p ref={errorRegion} tabIndex={-1} className="notice error" role="alert">
            {formError || (view.status === "error" ? view.message : "")}
          </p>
        )}
        {view.status === "error" && !view.denied && (
          <button className="primary" onClick={() => { setFormError(""); setAttempt((value) => value + 1); }}>Try again</button>
        )}
        {!signedInView && view.status === "ready" && (
          <form onSubmit={submit} className="auth-form">
            <label htmlFor="username">Username</label>
            <input id="username" name="username" autoComplete="username" maxLength={150} required />
            <label htmlFor="password">Password</label>
            <input id="password" name="password" type="password" autoComplete="current-password" required />
            <button className="primary" disabled={pending}>{pending ? "Signing in…" : "Sign in"}</button>
            <p className="supporting">Use the synthetic account provided for this workspace.</p>
          </form>
        )}
        {portal && showOverview && view.status === "ready" && (
          <ApplicationSpotlight application={application} />
        )}
        {portal && view.status === "ready" && (loanIndex
          ? <BorrowerLoans session={view.session} />
          : loanId ? <LoanSummary id={loanId} session={view.session} />
            : <BorrowerJourney session={view.session} initialId={caseId} featuredId={showOverview ? application?.id : undefined}
              onActivity={() => setShowOverview(false)} />)}
        {reviewing && view.status === "ready" && <ReviewerJourney session={view.session} initialId={caseId} />}
        {operating && view.status === "ready" && (reconciliation
          ? <ReconciliationWorkspace session={view.session} />
          : <OperationsWorkspace session={view.session} transferId={transferId} />)}
        {auditing && view.status === "ready" && (auditJournals ? <AuditJournals key={journalId ?? "list"} id={journalId} /> : <AuditWorkspace />)}
      </main>
      </div>
    </div>
  );
}

function homeFor(session: Session) {
  if (session.user?.role === "reviewer") return "/review";
  if (session.user?.role === "auditor") return "/audit";
  return session.user?.role === "operations" ? "/operations" : "/portal";
}

function notifySessionChange() {
  if (typeof BroadcastChannel === "undefined") return;
  const channel = new BroadcastChannel("duespan-session");
  channel.postMessage("changed");
  channel.close();
}
