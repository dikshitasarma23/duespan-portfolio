REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO duespan_ledger_owner;
GRANT USAGE ON SCHEMA public TO duespan_runtime;
GRANT SELECT ON public.origination_scope, public.origination_accessgrant,
    public.origination_borrowerprofile, public.origination_application TO duespan_runtime;
GRANT SELECT ON public.origination_scope TO duespan_ledger_owner;
GRANT SELECT ON public.auth_user TO duespan_runtime;
GRANT UPDATE (last_login) ON public.auth_user TO duespan_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.django_session TO duespan_runtime;

-- Only the transaction that creates a journal can add its lines.
ALTER TABLE public.ledger_journal
    ADD COLUMN creation_xid xid8 NOT NULL DEFAULT pg_catalog.pg_current_xact_id();

CREATE FUNCTION public.duespan_freeze_ledger_row() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'Ledger history is append-only' USING ERRCODE = '23514';
END;
$$;

CREATE FUNCTION public.duespan_guard_line_insert() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM public.ledger_journal AS journal
        JOIN public.ledger_account AS account ON account.id = NEW.account_id
        WHERE journal.id = NEW.journal_id
            AND journal.creation_xid = pg_catalog.pg_current_xact_id()
            AND journal.scope_id = account.scope_id
            AND journal.currency = account.currency
    ) THEN
        RAISE EXCEPTION 'Journal or account is outside the posting boundary' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION public.duespan_check_journal() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    target uuid;
    debits numeric;
    credits numeric;
    account_count bigint;
BEGIN
    IF TG_TABLE_NAME = 'ledger_journal' THEN
        target := NEW.id;
    ELSE
        target := NEW.journal_id;
    END IF;
    SELECT SUM(amount_paise) FILTER (WHERE side = 'D'),
           SUM(amount_paise) FILTER (WHERE side = 'C'),
           COUNT(DISTINCT account_id)
        INTO debits, credits, account_count
        FROM public.ledger_journalline WHERE journal_id = target;
    IF debits IS NULL OR credits IS NULL OR debits <> credits OR account_count < 2 THEN
        RAISE EXCEPTION 'Journal must balance across distinct accounts' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER duespan_immutable_accounts BEFORE UPDATE OR DELETE
    ON public.ledger_account FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_ledger_row();
CREATE TRIGGER duespan_immutable_journal BEFORE UPDATE OR DELETE
    ON public.ledger_journal FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_ledger_row();
CREATE TRIGGER duespan_immutable_lines BEFORE UPDATE OR DELETE
    ON public.ledger_journalline FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_ledger_row();
CREATE TRIGGER duespan_line_guard BEFORE INSERT
    ON public.ledger_journalline FOR EACH ROW EXECUTE FUNCTION public.duespan_guard_line_insert();
CREATE CONSTRAINT TRIGGER duespan_balanced_header AFTER INSERT ON public.ledger_journal
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_check_journal();
CREATE CONSTRAINT TRIGGER duespan_balanced_lines AFTER INSERT ON public.ledger_journalline
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_check_journal();

-- M1 exposes one typed template, never an arbitrary SQL or journal interface.
CREATE FUNCTION public.duespan_post_opening(
    journal_id uuid, posting_scope uuid, source_id uuid, posting_date date, paise bigint
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    cash_account uuid;
    equity_account uuid;
BEGIN
    IF paise IS NULL OR paise <= 0 OR paise > 9007199254740991 THEN
        RAISE EXCEPTION 'Opening amount out of range' USING ERRCODE = '23514';
    END IF;
    SELECT id INTO STRICT cash_account FROM public.ledger_account
        WHERE scope_id = posting_scope AND code = 'simulated-cash' AND currency = 'INR';
    SELECT id INTO STRICT equity_account FROM public.ledger_account
        WHERE scope_id = posting_scope AND code = 'opening-equity' AND currency = 'INR';
    INSERT INTO public.ledger_journal (id, scope_id, economic_reference, origin_id, effective_date, booked_at, currency)
        VALUES (journal_id, posting_scope, 'opening:' || posting_scope::text,
            source_id, posting_date, CURRENT_TIMESTAMP, 'INR');
    INSERT INTO public.ledger_journalline (journal_id, account_id, number, side, amount_paise)
        VALUES (journal_id, cash_account, 1, 'D', paise), (journal_id, equity_account, 2, 'C', paise);
    RETURN journal_id;
END;
$$;

ALTER TABLE public.ledger_account OWNER TO duespan_ledger_owner;
ALTER TABLE public.ledger_journal OWNER TO duespan_ledger_owner;
ALTER TABLE public.ledger_journalline OWNER TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_check_journal() OWNER TO duespan_ledger_owner;
ALTER FUNCTION public.duespan_post_opening(uuid, uuid, uuid, date, bigint) OWNER TO duespan_ledger_owner;

REVOKE ALL ON FUNCTION public.duespan_freeze_ledger_row(), public.duespan_guard_line_insert(),
    public.duespan_check_journal(), public.duespan_post_opening(uuid, uuid, uuid, date, bigint) FROM PUBLIC;
REVOKE ALL ON public.ledger_account, public.ledger_journal, public.ledger_journalline FROM duespan_runtime;
GRANT SELECT ON public.ledger_account, public.ledger_journal, public.ledger_journalline TO duespan_runtime;
GRANT EXECUTE ON FUNCTION public.duespan_post_opening(uuid, uuid, uuid, date, bigint) TO duespan_runtime;
