from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("settlement", "0007_m4_financial_evidence")]
    operations = [migrations.RunSQL("""
        CREATE OR REPLACE FUNCTION public.duespan_guard_funding() RETURNS trigger LANGUAGE plpgsql
        SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state = 'awaiting_disbursement' THEN RETURN NEW; END IF;
            ELSIF OLD.state = 'awaiting_disbursement' AND NEW.state = 'disbursement_pending' THEN
                RETURN NEW;
            ELSIF OLD.state = 'disbursement_pending' AND NEW.state IN ('awaiting_disbursement','active')
                AND current_user <> 'duespan_runtime' THEN
                RETURN NEW;
            ELSIF OLD.state = 'active' AND NEW.activated_at = OLD.activated_at THEN
                IF NEW.state = 'active' THEN RETURN NEW; END IF;
                IF NEW.state = 'closed' AND current_user <> 'duespan_runtime' THEN
                    IF public.duespan_can_close(OLD.id, NEW.closed_cutoff) THEN RETURN NEW; END IF;
                END IF;
            END IF;
            RAISE EXCEPTION 'Invalid loan state transition' USING ERRCODE = '23514';
        END;
        $$;
    """)]
