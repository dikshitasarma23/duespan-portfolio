GRANT USAGE ON SCHEMA public TO duespan_worker;
GRANT SELECT ON public.origination_loan, public.origination_offer,
    public.settlement_operation, public.settlement_workitem, public.settlement_installment,
    public.ledger_journal TO duespan_worker;
GRANT UPDATE (state, revision) ON public.origination_loan TO duespan_worker;
GRANT INSERT ON public.origination_auditevent TO duespan_worker;
REVOKE ALL ON FUNCTION public.duespan_guard_funding() FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.duespan_post_funding(target_operation uuid, journal_id uuid, business_date date)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    funding record;
    cash uuid;
    receivable uuid;
BEGIN
    SELECT loan.id AS loan_id, loan.scope_id, operation.amount_paise INTO STRICT funding
    FROM public.settlement_operation operation
    JOIN public.origination_loan loan ON loan.id = operation.loan_id
    JOIN public.origination_offer offer ON offer.id = loan.offer_id
    WHERE operation.id = target_operation AND operation.status IN ('pending', 'unknown')
        AND loan.state = 'disbursement_pending'
        AND operation.amount_paise = (offer.terms->>'principal_paise')::bigint;
    SELECT id INTO STRICT cash FROM public.ledger_account
        WHERE scope_id = funding.scope_id AND code = 'simulated-cash' AND currency = 'INR';
    INSERT INTO public.ledger_account (id, scope_id, code, currency)
        VALUES (funding.loan_id, funding.scope_id, 'loan-' || replace(funding.loan_id::text, '-', ''), 'INR')
        RETURNING id INTO receivable;
    INSERT INTO public.ledger_journal (id, scope_id, economic_reference, origin_id, effective_date, booked_at, currency)
        VALUES (journal_id, funding.scope_id, 'fund:' || funding.loan_id::text, target_operation,
                business_date, CURRENT_TIMESTAMP, 'INR');
    INSERT INTO public.ledger_journalline (journal_id, account_id, number, side, amount_paise)
        VALUES (journal_id, receivable, 1, 'D', funding.amount_paise),
               (journal_id, cash, 2, 'C', funding.amount_paise);
    RETURN journal_id;
END;
$$;
GRANT SELECT ON public.settlement_operation, public.origination_loan, public.origination_offer TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_post_funding(uuid, uuid, date) OWNER TO duespan_ledger_owner;
REVOKE ALL ON FUNCTION public.duespan_post_funding(uuid, uuid, date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.duespan_post_funding(uuid, uuid, date) TO duespan_worker;
