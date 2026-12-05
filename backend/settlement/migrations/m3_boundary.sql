CREATE SCHEMA rail;
REVOKE ALL ON SCHEMA rail FROM PUBLIC;
GRANT USAGE ON SCHEMA rail TO duespan_rail;
CREATE TABLE rail.cursor (
    scope uuid PRIMARY KEY,
    position bigint NOT NULL DEFAULT 0 CHECK (position >= 0)
);
CREATE TABLE rail.account (
    id uuid PRIMARY KEY,
    scope uuid NOT NULL REFERENCES rail.cursor(scope),
    kind text NOT NULL CHECK (kind IN ('lender', 'borrower')),
    balance_paise bigint NOT NULL CHECK (balance_paise >= 0)
);
CREATE UNIQUE INDEX rail_one_lender ON rail.account(scope) WHERE kind = 'lender';
CREATE TABLE rail.operation (
    id uuid PRIMARY KEY,
    fingerprint text NOT NULL,
    status text NOT NULL CHECK (status IN ('confirmed', 'definitively_failed')),
    reason text,
    CHECK ((status = 'definitively_failed') = (reason IS NOT NULL))
);
CREATE TABLE rail.movement (
    reference uuid PRIMARY KEY,
    operation_id uuid NOT NULL UNIQUE REFERENCES rail.operation(id),
    scope uuid NOT NULL REFERENCES rail.cursor(scope),
    position bigint NOT NULL CHECK (position > 0),
    source uuid NOT NULL REFERENCES rail.account(id),
    destination uuid NOT NULL REFERENCES rail.account(id),
    amount_paise bigint NOT NULL CHECK (amount_paise > 0),
    currency text NOT NULL CHECK (currency = 'INR'),
    direction text NOT NULL CHECK (direction = 'outbound'),
    settled_at timestamptz NOT NULL,
    UNIQUE (scope, position),
    CHECK (source <> destination)
);
GRANT SELECT ON ALL TABLES IN SCHEMA rail TO duespan_rail;
GRANT UPDATE (position) ON rail.cursor TO duespan_rail;
GRANT UPDATE (balance_paise) ON rail.account TO duespan_rail;
GRANT INSERT ON rail.operation, rail.movement TO duespan_rail;

CREATE TRIGGER duespan_immutable_rail_operation BEFORE UPDATE OR DELETE ON rail.operation
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();
CREATE TRIGGER duespan_immutable_rail_movement BEFORE UPDATE OR DELETE ON rail.movement
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();

GRANT SELECT, INSERT ON public.settlement_operation, public.settlement_workitem,
    public.settlement_intentreceipt TO duespan_runtime;
GRANT SELECT ON public.settlement_installment TO duespan_runtime;
GRANT USAGE ON SEQUENCE public.settlement_intentreceipt_id_seq TO duespan_runtime;
GRANT UPDATE (state, revision) ON public.origination_loan TO duespan_runtime;
GRANT UPDATE (activated_at) ON public.origination_loan TO duespan_worker;
GRANT UPDATE (status, updated_at, message_code, recovered, rail_reference, rail_position, settled_at, journal_id)
    ON public.settlement_operation TO duespan_worker;
GRANT UPDATE ON public.settlement_workitem TO duespan_worker;
GRANT INSERT ON public.settlement_installment TO duespan_worker;
GRANT USAGE ON SEQUENCE public.settlement_installment_id_seq TO duespan_worker;

CREATE TRIGGER duespan_immutable_installment BEFORE UPDATE OR DELETE ON public.settlement_installment
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();
CREATE TRIGGER duespan_immutable_intent_receipt BEFORE UPDATE OR DELETE ON public.settlement_intentreceipt
    FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact();

CREATE FUNCTION public.duespan_guard_funding() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state <> 'awaiting_disbursement' THEN
            RAISE EXCEPTION 'New loan must await disbursement' USING ERRCODE = '23514';
        END IF;
    ELSIF NOT ((OLD.state = 'awaiting_disbursement' AND NEW.state = 'disbursement_pending')
            OR (OLD.state = 'disbursement_pending' AND NEW.state IN ('awaiting_disbursement', 'active')
                AND current_user <> 'duespan_runtime')) THEN
        RAISE EXCEPTION 'Invalid loan activation transition' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER duespan_funding_once BEFORE INSERT OR UPDATE ON public.origination_loan
    FOR EACH ROW EXECUTE FUNCTION public.duespan_guard_funding();

CREATE FUNCTION public.duespan_check_activation() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.state = 'active' AND NOT EXISTS (
        SELECT FROM public.settlement_operation operation
        JOIN public.origination_offer offer ON offer.id = NEW.offer_id
        JOIN public.ledger_journal journal ON journal.id = operation.journal_id
        WHERE operation.loan_id = NEW.id AND operation.status = 'confirmed'
            AND operation.settled_at = NEW.activated_at AND journal.origin_id = operation.id
            AND journal.economic_reference = 'fund:' || NEW.id::text
            AND journal.scope_id = NEW.scope_id AND operation.amount_paise = (offer.terms->>'principal_paise')::bigint
            AND (SELECT count(*) FROM public.settlement_installment WHERE loan_id = NEW.id)
                = (offer.terms->>'term')::integer
            AND (SELECT sum(principal_paise) FROM public.settlement_installment WHERE loan_id = NEW.id)
                = operation.amount_paise
    ) THEN
        RAISE EXCEPTION 'Activation requires a confirmed operation, matching journal and complete schedule'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER duespan_activation_complete AFTER UPDATE ON public.origination_loan
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_check_activation();
REVOKE ALL ON FUNCTION public.duespan_check_activation() FROM PUBLIC;

CREATE FUNCTION public.duespan_check_funding_commit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.economic_reference LIKE 'fund:%' AND NOT EXISTS (
        SELECT FROM public.settlement_operation operation
        JOIN public.origination_loan loan ON loan.id = operation.loan_id
        WHERE operation.id = NEW.origin_id AND operation.journal_id = NEW.id
            AND operation.status = 'confirmed' AND loan.state = 'active'
            AND NEW.economic_reference = 'fund:' || loan.id::text
    ) THEN
        RAISE EXCEPTION 'A funding journal requires committed activation' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
ALTER FUNCTION public.duespan_check_funding_commit() OWNER TO duespan_ledger_owner;
REVOKE ALL ON FUNCTION public.duespan_check_funding_commit() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER duespan_funding_commit AFTER INSERT ON public.ledger_journal
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_check_funding_commit();
