ALTER TABLE rail.movement DROP CONSTRAINT movement_direction_check;
ALTER TABLE rail.movement ADD CONSTRAINT movement_direction_check CHECK (direction IN ('inbound', 'outbound'));
CREATE TABLE rail.borrower_fixture_funding (account uuid PRIMARY KEY REFERENCES rail.account(id));

GRANT SELECT ON public.settlement_paymentpart, public.settlement_reconciliationrun,
    public.settlement_reconciliationexception, public.settlement_statementmovement,
    public.settlement_reconciliationmatch, public.settlement_attestation TO duespan_runtime, duespan_worker;
GRANT INSERT ON public.settlement_paymentpart, public.settlement_attestation TO duespan_runtime;
GRANT UPDATE (revision) ON public.settlement_reconciliationexception TO duespan_runtime;
GRANT INSERT, UPDATE ON public.settlement_reconciliationrun, public.settlement_reconciliationexception TO duespan_worker;
GRANT INSERT ON public.settlement_statementmovement, public.settlement_reconciliationmatch TO duespan_worker;
GRANT USAGE ON SEQUENCE public.settlement_paymentpart_id_seq TO duespan_runtime;
GRANT USAGE ON SEQUENCE public.settlement_statementmovement_id_seq, public.settlement_reconciliationmatch_id_seq TO duespan_worker;
GRANT SELECT ON public.origination_scope, public.origination_auditevent,
    public.ledger_account, public.ledger_journalline TO duespan_worker;
GRANT UPDATE (closed_at, closed_cutoff) ON public.origination_loan TO duespan_worker;
GRANT SELECT ON public.settlement_installment, public.settlement_paymentpart, public.settlement_statementmovement,
    public.settlement_reconciliationrun, public.settlement_reconciliationmatch, public.settlement_reconciliationexception
    TO duespan_ledger_owner;

CREATE TRIGGER duespan_immutable_payment_part BEFORE UPDATE OR DELETE ON public.settlement_paymentpart
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();
CREATE TRIGGER duespan_immutable_statement BEFORE UPDATE OR DELETE ON public.settlement_statementmovement
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();
CREATE TRIGGER duespan_immutable_match BEFORE UPDATE OR DELETE ON public.settlement_reconciliationmatch
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();
CREATE TRIGGER duespan_immutable_attestation BEFORE UPDATE OR DELETE ON public.settlement_attestation
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();

CREATE FUNCTION public.duespan_payment_parts() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target uuid;
BEGIN
    IF TG_TABLE_NAME = 'settlement_operation' THEN
        target := NEW.id;
    ELSE
        target := NEW.operation_id;
    END IF;
    IF EXISTS (
        SELECT FROM public.settlement_operation operation WHERE operation.id = target
        AND ((operation.kind = 'repayment' AND (
            (SELECT coalesce(sum(p.principal_paise::numeric+p.interest_paise),0)
             FROM public.settlement_paymentpart p WHERE p.operation_id = target) <> operation.amount_paise
            OR EXISTS (
                SELECT FROM public.settlement_paymentpart p JOIN public.settlement_installment i ON i.id = p.installment_id
                WHERE p.operation_id = target AND (i.loan_id <> operation.loan_id
                    OR i.due_date > (operation.requested_at AT TIME ZONE 'Asia/Kolkata')::date
                    OR p.principal_paise > i.principal_paise OR p.interest_paise > i.interest_paise)
            ))) OR (operation.kind <> 'repayment' AND EXISTS (
                SELECT FROM public.settlement_paymentpart p WHERE p.operation_id = target)))
    ) THEN RAISE EXCEPTION 'Invalid repayment reservation' USING ERRCODE = '23514'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER duespan_reservation_total AFTER INSERT ON public.settlement_operation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_payment_parts();
CREATE CONSTRAINT TRIGGER duespan_reservation_part AFTER INSERT ON public.settlement_paymentpart
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_payment_parts();
REVOKE ALL ON FUNCTION public.duespan_payment_parts() FROM PUBLIC;

CREATE FUNCTION public.duespan_book_due_interest(target uuid, business_date date) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    scope uuid;
    receivable uuid;
    income uuid;
    item record;
    booked uuid;
BEGIN
    SELECT scope_id INTO STRICT scope FROM public.origination_loan WHERE id=target AND state='active';
    IF NOT EXISTS (SELECT FROM public.settlement_installment WHERE loan_id=target AND due_date<=business_date AND interest_paise>0)
        THEN RETURN; END IF;
    INSERT INTO public.ledger_account(id,scope_id,code,currency) VALUES
        (gen_random_uuid(),scope,'int-'||replace(target::text,'-',''),'INR'),
        (gen_random_uuid(),scope,'interest-income','INR') ON CONFLICT(scope_id,code) DO NOTHING;
    SELECT id INTO STRICT receivable FROM public.ledger_account WHERE scope_id=scope AND code='int-'||replace(target::text,'-','');
    SELECT id INTO STRICT income FROM public.ledger_account WHERE scope_id=scope AND code='interest-income';
    FOR item IN SELECT id, due_date, interest_paise FROM public.settlement_installment
                WHERE loan_id=target AND due_date<=business_date AND interest_paise>0 ORDER BY number
    LOOP
        booked := NULL;
        INSERT INTO public.ledger_journal(id,scope_id,economic_reference,origin_id,effective_date,booked_at,currency)
        VALUES (gen_random_uuid(),scope,'interest:'||item.id::text,target,item.due_date,CURRENT_TIMESTAMP,'INR')
        ON CONFLICT(economic_reference) DO NOTHING RETURNING id INTO booked;
        IF booked IS NOT NULL THEN
            INSERT INTO public.ledger_journalline(journal_id,account_id,number,side,amount_paise) VALUES
                (booked,receivable,1,'D',item.interest_paise), (booked,income,2,'C',item.interest_paise);
        END IF;
    END LOOP;
END;
$$;

CREATE FUNCTION public.duespan_post_repayment(target uuid, new_journal uuid, rail_ref uuid, business_date date) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    intent record;
    principal bigint;
    interest bigint;
    principal_account uuid;
    interest_account uuid;
    debit_account uuid;
    cash_key text := 'cash:'||rail_ref::text;
    posting_key text := cash_key;
BEGIN
    SELECT o.*, l.scope_id INTO STRICT intent FROM public.settlement_operation o
    JOIN public.origination_loan l ON l.id=o.loan_id
    WHERE o.id=target AND o.kind='repayment' AND o.status IN ('pending','unknown') AND l.state='active';
    SELECT id INTO STRICT principal_account FROM public.ledger_account WHERE id=intent.loan_id AND scope_id=intent.scope_id;
    SELECT id INTO interest_account FROM public.ledger_account
        WHERE scope_id=intent.scope_id AND code='int-'||replace(intent.loan_id::text,'-','');
    SELECT coalesce(sum(p.principal_paise),0),coalesce(sum(p.interest_paise),0) INTO principal,interest
        FROM public.settlement_paymentpart p WHERE p.operation_id=target;
    IF principal+interest<>intent.amount_paise OR EXISTS (
        SELECT FROM public.settlement_paymentpart p JOIN public.settlement_installment i ON i.id=p.installment_id
        LEFT JOIN LATERAL (
            SELECT coalesce(sum(prior.principal_paise),0) pp, coalesce(sum(prior.interest_paise),0) pi
            FROM public.settlement_paymentpart prior JOIN public.settlement_operation o ON o.id=prior.operation_id
            WHERE prior.installment_id=i.id AND o.status='confirmed'
        ) paid ON true
        WHERE p.operation_id=target AND (i.loan_id<>intent.loan_id OR i.due_date>business_date
            OR paid.pp+p.principal_paise>i.principal_paise OR paid.pi+p.interest_paise>i.interest_paise)
    ) THEN RAISE EXCEPTION 'Repayment exceeds the frozen due components' USING ERRCODE='23514'; END IF;
    IF principal > COALESCE((SELECT sum(CASE side WHEN 'D' THEN amount_paise ELSE -amount_paise END)
        FROM public.ledger_journalline WHERE account_id=principal_account),0)
       OR interest > COALESCE((SELECT sum(CASE side WHEN 'D' THEN amount_paise ELSE -amount_paise END)
        FROM public.ledger_journalline WHERE account_id=interest_account),0)
    THEN RAISE EXCEPTION 'Repayment would create a negative receivable' USING ERRCODE='23514'; END IF;

    IF EXISTS (SELECT FROM public.ledger_journal WHERE economic_reference=cash_key) THEN
        SELECT a.id INTO STRICT debit_account FROM public.ledger_journal j
        JOIN public.ledger_journalline line ON line.journal_id=j.id AND line.side='C'
        JOIN public.ledger_account a ON a.id=line.account_id AND a.code='unapplied-receipts'
        WHERE j.economic_reference=cash_key AND j.scope_id=intent.scope_id AND j.origin_id=target
            AND j.effective_date=business_date AND line.amount_paise=intent.amount_paise;
        posting_key := 'apply_suspense:'||rail_ref::text;
    ELSE
        SELECT id INTO STRICT debit_account FROM public.ledger_account WHERE scope_id=intent.scope_id AND code='simulated-cash';
    END IF;
    INSERT INTO public.ledger_journal (id,scope_id,economic_reference,origin_id,effective_date,booked_at,currency)
        VALUES (new_journal,intent.scope_id,posting_key,target,business_date,CURRENT_TIMESTAMP,'INR');
    INSERT INTO public.ledger_journalline (journal_id,account_id,number,side,amount_paise)
        VALUES (new_journal,debit_account,1,'D',intent.amount_paise);
    IF principal>0 THEN
        INSERT INTO public.ledger_journalline (journal_id,account_id,number,side,amount_paise)
            VALUES (new_journal,principal_account,2,'C',principal);
    END IF;
    IF interest>0 THEN
        INSERT INTO public.ledger_journalline (journal_id,account_id,number,side,amount_paise)
            VALUES (new_journal,interest_account,3,'C',interest);
    END IF;
    RETURN new_journal;
END;
$$;

CREATE FUNCTION public.duespan_post_unapplied(movement_id bigint) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    movement record;
    cash uuid;
    suspense uuid;
    booked uuid;
    amount bigint;
BEGIN
    SELECT * INTO STRICT movement FROM public.settlement_statementmovement WHERE id=movement_id
        AND facts->>'direction'='inbound' AND facts->>'currency'='INR';
    amount := (movement.facts->>'amount_paise')::bigint;
    SELECT id INTO STRICT cash FROM public.ledger_account WHERE scope_id=movement.scope_id AND code='simulated-cash';
    INSERT INTO public.ledger_account(id,scope_id,code,currency)
        VALUES (gen_random_uuid(),movement.scope_id,'unapplied-receipts','INR') ON CONFLICT(scope_id,code) DO NOTHING;
    SELECT id INTO STRICT suspense FROM public.ledger_account WHERE scope_id=movement.scope_id AND code='unapplied-receipts';
    INSERT INTO public.ledger_journal (id,scope_id,economic_reference,origin_id,effective_date,booked_at,currency)
        VALUES (gen_random_uuid(),movement.scope_id,'cash:'||movement.reference::text,movement.operation_id,
                ((movement.facts->>'settled_at')::timestamptz AT TIME ZONE 'Asia/Kolkata')::date,
                CURRENT_TIMESTAMP,'INR')
        ON CONFLICT(economic_reference) DO NOTHING RETURNING id INTO booked;
    IF booked IS NOT NULL THEN
        INSERT INTO public.ledger_journalline(journal_id,account_id,number,side,amount_paise)
            VALUES (booked,cash,1,'D',amount),(booked,suspense,2,'C',amount);
    END IF;
    RETURN booked;
END;
$$;

CREATE FUNCTION public.duespan_can_close(target uuid, cutoff bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT EXISTS (
        SELECT FROM public.origination_loan l
        WHERE l.id=target AND l.state IN ('active','closed') AND cutoff>0
        AND EXISTS (SELECT FROM public.settlement_reconciliationrun r
                    WHERE r.scope_id=l.scope_id AND r.complete AND r.cutoff_position=cutoff)
        AND EXISTS (SELECT FROM public.settlement_operation o WHERE o.loan_id=l.id
                    AND o.kind='disbursement' AND o.status='confirmed')
        AND NOT EXISTS (
            SELECT FROM public.settlement_operation o
            WHERE o.loan_id=l.id AND (o.status IN ('pending','unknown')
                OR (o.status='confirmed' AND (o.rail_position>cutoff OR NOT EXISTS (
                    SELECT FROM public.settlement_reconciliationmatch m
                    JOIN public.settlement_statementmovement s ON s.id=m.movement_id
                    WHERE m.operation_id=o.id AND m.journal_id=o.journal_id AND s.position=o.rail_position
                        AND s.reference=o.rail_reference AND s.scope_id=l.scope_id))))
        )
        AND NOT EXISTS (SELECT FROM public.settlement_reconciliationexception e
                        WHERE e.scope_id=l.scope_id AND e.status='open'
                          AND (e.loan_id=l.id OR (e.loan_id IS NULL AND
                              (e.simulator->>'source'=l.rail_account_ref::text
                               OR e.simulator->>'destination'=l.rail_account_ref::text))))
        AND NOT EXISTS (
            SELECT FROM public.settlement_installment i
            LEFT JOIN LATERAL (
                SELECT coalesce(sum(p.principal_paise),0) pp,coalesce(sum(p.interest_paise),0) pi
                FROM public.settlement_paymentpart p JOIN public.settlement_operation o ON o.id=p.operation_id
                WHERE p.installment_id=i.id AND o.status='confirmed'
            ) paid ON true
            WHERE i.loan_id=l.id AND (paid.pp<>i.principal_paise OR paid.pi<>i.interest_paise)
        )
        AND NOT EXISTS (
            SELECT FROM public.ledger_journalline line JOIN public.ledger_account a ON a.id=line.account_id
            WHERE a.scope_id=l.scope_id AND a.code IN ('loan-'||replace(l.id::text,'-',''),'int-'||replace(l.id::text,'-',''))
            GROUP BY a.id HAVING sum(CASE side WHEN 'D' THEN amount_paise ELSE -amount_paise END)<>0
        )
    );
$$;

CREATE OR REPLACE FUNCTION public.duespan_guard_funding() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        IF NEW.state<>'awaiting_disbursement' THEN
            RAISE EXCEPTION 'New loan must await disbursement' USING ERRCODE='23514';
        END IF;
    ELSIF NOT (
        (OLD.state='awaiting_disbursement' AND NEW.state='disbursement_pending')
        OR (OLD.state='disbursement_pending' AND NEW.state IN ('awaiting_disbursement','active') AND current_user<>'duespan_runtime')
        OR (OLD.state='active' AND NEW.state='active' AND NEW.activated_at=OLD.activated_at)
        OR (OLD.state='active' AND NEW.state='closed' AND current_user<>'duespan_runtime'
            AND NEW.activated_at=OLD.activated_at AND public.duespan_can_close(OLD.id,NEW.closed_cutoff))
    ) THEN RAISE EXCEPTION 'Invalid loan state transition' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION public.duespan_repayment_commit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.kind='repayment' AND NEW.status='confirmed' AND NOT EXISTS (
        SELECT FROM public.ledger_journal j
        JOIN public.origination_loan l ON l.id=NEW.loan_id
        WHERE j.id=NEW.journal_id AND j.origin_id=NEW.id AND j.scope_id=l.scope_id
            AND j.economic_reference IN ('cash:'||NEW.rail_reference::text,'apply_suspense:'||NEW.rail_reference::text)
            AND (SELECT sum(line.amount_paise) FROM public.ledger_journalline line
                 WHERE line.journal_id=j.id AND line.side='D')=NEW.amount_paise
    ) THEN RAISE EXCEPTION 'Confirmed repayment requires exact journal' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER duespan_repayment_commit AFTER INSERT OR UPDATE ON public.settlement_operation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_repayment_commit();

ALTER FUNCTION public.duespan_book_due_interest(uuid,date) OWNER TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_post_repayment(uuid,uuid,uuid,date) OWNER TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_post_unapplied(bigint) OWNER TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_can_close(uuid,bigint) OWNER TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_repayment_commit() OWNER TO duespan_ledger_owner;
REVOKE ALL ON FUNCTION public.duespan_book_due_interest(uuid,date),
    public.duespan_post_repayment(uuid,uuid,uuid,date), public.duespan_post_unapplied(bigint),
    public.duespan_can_close(uuid,bigint), public.duespan_repayment_commit() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.duespan_book_due_interest(uuid,date),
    public.duespan_post_repayment(uuid,uuid,uuid,date), public.duespan_post_unapplied(bigint),
    public.duespan_can_close(uuid,bigint) TO duespan_worker;
