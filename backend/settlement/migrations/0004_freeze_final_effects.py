from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("settlement", "0003_funding_boundary")]
    operations = [migrations.RunSQL("""
        CREATE FUNCTION public.duespan_freeze_terminal_operation() RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF OLD.status IN ('confirmed', 'definitively_failed') THEN
                RAISE EXCEPTION 'Terminal settlement evidence is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER duespan_terminal_operation BEFORE UPDATE ON public.settlement_operation
            FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_terminal_operation();
        CREATE FUNCTION public.duespan_guard_schedule_insert() RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF NOT EXISTS (SELECT FROM public.origination_loan
                WHERE id = NEW.loan_id AND state = 'disbursement_pending' FOR UPDATE)
            THEN
                RAISE EXCEPTION 'Schedule can only be created during funding' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER duespan_installment_insert BEFORE INSERT ON public.settlement_installment
            FOR EACH ROW EXECUTE FUNCTION public.duespan_guard_schedule_insert();
        REVOKE ALL ON FUNCTION public.duespan_freeze_terminal_operation(),
            public.duespan_guard_schedule_insert() FROM PUBLIC;
    """)]
