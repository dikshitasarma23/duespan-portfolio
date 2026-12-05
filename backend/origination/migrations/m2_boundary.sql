INSERT INTO public.origination_productversion
    (version, min_principal_paise, max_principal_paise, annual_rate_bps, term, fee_paise)
VALUES (1, 100000, 5000000, 1200, 3, 0);

INSERT INTO public.origination_policyversion
    (version, engine_version, recommended_max_percent, eligible_max_percent)
VALUES (1, 1, 35, 50);

CREATE FUNCTION public.duespan_lock_access_grant(actor bigint) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    SELECT FROM public.origination_accessgrant WHERE user_id = actor FOR UPDATE
$$;

REVOKE ALL ON FUNCTION public.duespan_lock_access_grant(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.duespan_lock_access_grant(bigint) TO duespan_runtime;

GRANT INSERT ON public.origination_application TO duespan_runtime;
GRANT UPDATE (state, revision, updated_at, assigned_reviewer_id, current_offer_id, current_submission_id,
    requested_principal_paise, monthly_income_paise, monthly_obligations_paise)
    ON public.origination_application TO duespan_runtime;
GRANT SELECT ON public.origination_productversion, public.origination_policyversion TO duespan_runtime;
GRANT SELECT, INSERT ON public.origination_submission, public.origination_assessment,
    public.origination_reviewdecision, public.origination_offer, public.origination_loan,
    public.origination_commandreceipt, public.origination_auditevent TO duespan_runtime;
GRANT USAGE ON SEQUENCE public.origination_assessment_id_seq, public.origination_reviewdecision_id_seq,
    public.origination_commandreceipt_id_seq TO duespan_runtime;

CREATE FUNCTION public.duespan_freeze_origination_fact() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'Origination evidence is append-only' USING ERRCODE = '23514';
END;
$$;

DO $$
DECLARE table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'origination_productversion', 'origination_policyversion', 'origination_submission',
        'origination_assessment', 'origination_reviewdecision', 'origination_offer',
        'origination_commandreceipt', 'origination_auditevent'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER duespan_frozen_fact BEFORE UPDATE OR DELETE ON public.%I
            FOR EACH ROW EXECUTE FUNCTION public.duespan_freeze_origination_fact()', table_name
        );
    END LOOP;
END;
$$;

CREATE FUNCTION public.duespan_validate_case_links() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.origination_borrowerprofile borrower
        WHERE borrower.id = NEW.borrower_id AND borrower.scope_id = NEW.scope_id
    ) OR (NEW.current_submission_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.origination_submission submission
        WHERE submission.id = NEW.current_submission_id AND submission.application_id = NEW.id
    )) OR (NEW.current_offer_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.origination_offer offer
        WHERE offer.id = NEW.current_offer_id AND offer.submission_id = NEW.current_submission_id
    )) THEN
        RAISE EXCEPTION 'Application evidence belongs to a different case or scope' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER duespan_case_links BEFORE INSERT OR UPDATE ON public.origination_application
    FOR EACH ROW EXECUTE FUNCTION public.duespan_validate_case_links();

CREATE FUNCTION public.duespan_validate_loan_link() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.origination_application application
        JOIN public.origination_borrowerprofile borrower ON borrower.id = application.borrower_id
        JOIN public.origination_offer offer ON offer.id = application.current_offer_id
        WHERE application.id = NEW.application_id AND application.current_offer_id = NEW.offer_id
            AND application.borrower_id = NEW.borrower_id AND application.scope_id = NEW.scope_id
            AND borrower.rail_account_ref = NEW.rail_account_ref AND offer.expires_at > NEW.accepted_at
            AND application.state = 'offered'
    ) THEN
        RAISE EXCEPTION 'Loan must originate from the current eligible offer' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER duespan_loan_link BEFORE INSERT ON public.origination_loan
    FOR EACH ROW EXECUTE FUNCTION public.duespan_validate_loan_link();

REVOKE ALL ON FUNCTION public.duespan_freeze_origination_fact(), public.duespan_validate_case_links(),
    public.duespan_validate_loan_link() FROM PUBLIC;
