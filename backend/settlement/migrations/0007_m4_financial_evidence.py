from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("settlement", "0006_m4_boundary")]
    operations = [migrations.RunSQL("""
        CREATE FUNCTION public.duespan_check_cash_commit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF (NEW.economic_reference LIKE 'cash:%' OR NEW.economic_reference LIKE 'apply_suspense:%')
            AND NOT EXISTS (
                SELECT FROM public.settlement_operation o
                JOIN public.origination_loan l ON l.id=o.loan_id
                WHERE o.id=NEW.origin_id AND o.kind='repayment' AND o.status='confirmed'
                    AND o.journal_id=NEW.id AND l.scope_id=NEW.scope_id
                    AND NEW.economic_reference IN ('cash:'||o.rail_reference::text,
                                                   'apply_suspense:'||o.rail_reference::text)
            )
            AND NOT EXISTS (
                SELECT FROM public.settlement_statementmovement s
                JOIN public.ledger_journalline line ON line.journal_id=NEW.id AND line.side='C'
                JOIN public.ledger_account a ON a.id=line.account_id AND a.code='unapplied-receipts'
                WHERE NEW.economic_reference='cash:'||s.reference::text
                    AND NEW.scope_id=s.scope_id AND NEW.origin_id=s.operation_id
                    AND s.facts->>'direction'='inbound' AND s.facts->>'currency'='INR'
                    AND line.amount_paise=(s.facts->>'amount_paise')::bigint
            )
            THEN RAISE EXCEPTION 'Cash booking requires confirmed repayment or verified suspense evidence'
                USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END;
        $$;
        ALTER FUNCTION public.duespan_check_cash_commit() OWNER TO duespan_ledger_owner;
        REVOKE ALL ON FUNCTION public.duespan_check_cash_commit() FROM PUBLIC;
        CREATE CONSTRAINT TRIGGER duespan_cash_commit AFTER INSERT ON public.ledger_journal
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.duespan_check_cash_commit();
    """)]
