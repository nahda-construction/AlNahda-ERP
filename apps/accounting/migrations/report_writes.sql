CREATE FUNCTION public.acc_lock_company_calendar(target_company uuid)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    -- A fresh snapshot after a wait is required for period and membership reads.
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Accounting cutoffs require READ COMMITTED'
            USING ERRCODE = '25001';
    END IF;

    -- Company keys are stable. A hash collision only serializes otherwise
    -- independent calendars; it does not change either report's scope.
    PERFORM pg_advisory_xact_lock(371201, hashtext(target_company::text));
END
$$;

CREATE FUNCTION public.acc_lock_company_windows(target_company uuid)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM public.acc_lock_company_calendar(target_company);
    PERFORM period_row.id
    FROM public.accounting_analysiswindow AS period_row
    WHERE period_row.company_id = target_company
    ORDER BY period_row.id
    FOR NO KEY UPDATE;
END
$$;

CREATE FUNCTION public.acc_guard_analysis_window()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- Prevent a new overlapping window from appearing during a cutoff or
        -- posting, even if the new row did not exist when row locks were taken.
        PERFORM public.acc_lock_company_calendar(NEW.company_id);
        RETURN NEW;
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id
       OR NEW.company_id IS DISTINCT FROM OLD.company_id
       OR NEW.starts_on IS DISTINCT FROM OLD.starts_on
       OR NEW.ends_on IS DISTINCT FROM OLD.ends_on
       OR (OLD.closed AND NOT NEW.closed)
    THEN
        RAISE EXCEPTION 'An analysis window cannot be reshaped or reopened'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER acc_guard_analysis_window
BEFORE INSERT OR UPDATE ON public.accounting_analysiswindow
FOR EACH ROW EXECUTE FUNCTION public.acc_guard_analysis_window();

CREATE FUNCTION public.acc_create_cutoff(target_window uuid)
RETURNS uuid
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    cut_id uuid := gen_random_uuid();
    period public.accounting_analysiswindow%ROWTYPE;
BEGIN
    SELECT * INTO STRICT period FROM public.accounting_analysiswindow WHERE id = target_window;
    PERFORM public.acc_lock_company_windows(period.company_id);
    SELECT * INTO STRICT period FROM public.accounting_analysiswindow WHERE id = target_window;
    IF EXISTS (
        SELECT 1 FROM public.accounting_analysiswindow AS other
        WHERE other.company_id = period.company_id AND other.id <> period.id
          AND daterange(other.starts_on, other.ends_on, '[)')
              && daterange(period.starts_on, period.ends_on, '[)')
    ) THEN
        RAISE EXCEPTION 'Cutoff requires an unambiguous analysis window' USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.accounting_analysiscutoff (id, window_id, company_id, starts_on, ends_on, captured_at)
    VALUES (cut_id, target_window, period.company_id, period.starts_on, period.ends_on, clock_timestamp());

    -- The two membership sets are captured independently. All prior periods
    -- form the opening balance; no post-cutoff insert will change membership.
    INSERT INTO public.accounting_cutoffposting (cutoff_id, posting_id)
    SELECT cut_id, posting.id
    FROM public.accounting_ledgerposting AS posting
    JOIN public.accounting_analysiswindow AS source_window ON source_window.id = posting.window_id
    WHERE source_window.company_id = period.company_id AND posting.entry_date < period.ends_on
    ORDER BY posting.id;

    INSERT INTO public.accounting_cutoffpayable (cutoff_id, movement_id)
    SELECT cut_id, movement.id
    FROM public.accounting_suppliermovement AS movement
    JOIN public.accounting_ledgerline AS ledger_line ON ledger_line.id = movement.ledger_line_id
    JOIN public.accounting_ledgerposting AS posting ON posting.id = ledger_line.posting_id
    WHERE movement.company_id = period.company_id AND posting.entry_date < period.ends_on
    ORDER BY movement.id;

    RETURN cut_id;
END
$$;

CREATE FUNCTION public.acc_close_company_window(target_window uuid)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    target_company uuid;
BEGIN
    SELECT company_id INTO STRICT target_company
      FROM public.accounting_analysiswindow WHERE id = target_window;
    PERFORM public.acc_lock_company_windows(target_company);
    UPDATE public.accounting_analysiswindow SET closed = true WHERE id = target_window;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Analysis window no longer exists' USING ERRCODE = '22023';
    END IF;
END
$$;

CREATE FUNCTION public.acc_register_posting_dependency(original_posting uuid, dependency_kind text, reference text)
RETURNS uuid
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    dependency_id uuid := gen_random_uuid();
BEGIN
    -- Same original row as reversal. NO KEY UPDATE can coexist with the
    -- foreign-key checks made while a fixed cutoff is captured.
    PERFORM id
    FROM public.accounting_ledgerposting
    WHERE id = original_posting AND reversal_of_id IS NULL
    FOR NO KEY UPDATE;
    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM public.accounting_ledgerposting WHERE reversal_of_id = original_posting
    ) THEN
        RAISE EXCEPTION 'Dependency requires an unreversed original posting' USING ERRCODE = '22023';
    END IF;
    IF dependency_kind NOT IN ('PAYMENT', 'ALLOCATION', 'DOWNSTREAM', 'UNRESOLVED')
       OR dependency_kind IS NULL OR length(coalesce(btrim(reference), '')) NOT BETWEEN 1 AND 160
    THEN
        RAISE EXCEPTION 'Dependency kind or reference invalid' USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.accounting_postingdependency (id, posting_id, kind, evidence_reference)
    VALUES (dependency_id, original_posting, dependency_kind, btrim(reference));
    RETURN dependency_id;
END
$$;

CREATE FUNCTION public.acc_block_fixed_report_change()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    RAISE EXCEPTION 'Fixed cutoff membership and synthetic dependency evidence are immutable'
        USING ERRCODE = '23514';
END
$$;

CREATE TRIGGER acc_cutoff_fixed BEFORE UPDATE OR DELETE ON public.accounting_analysiscutoff
FOR EACH ROW EXECUTE FUNCTION public.acc_block_fixed_report_change();
CREATE TRIGGER acc_cutoff_posting_fixed BEFORE UPDATE OR DELETE ON public.accounting_cutoffposting
FOR EACH ROW EXECUTE FUNCTION public.acc_block_fixed_report_change();
CREATE TRIGGER acc_cutoff_payable_fixed BEFORE UPDATE OR DELETE ON public.accounting_cutoffpayable
FOR EACH ROW EXECUTE FUNCTION public.acc_block_fixed_report_change();
CREATE TRIGGER acc_posting_dependency_fixed BEFORE UPDATE OR DELETE ON public.accounting_postingdependency
FOR EACH ROW EXECUTE FUNCTION public.acc_block_fixed_report_change();

CREATE FUNCTION public.acc_lock_report_access(actor integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM public.erp_lock_authorization();
    RETURN public.acc_has_permission(actor, 'acc_view') AND EXISTS (
        SELECT 1 FROM public.auth_user AS employee
        JOIN public.auth_user_groups AS membership ON membership.user_id = employee.id
        JOIN public.auth_group AS staff ON staff.id = membership.group_id
        WHERE employee.id = actor AND employee.is_active AND staff.name = 'ERP_EMPLOYEE'
    );
END
$$;

REVOKE ALL ON FUNCTION public.acc_lock_report_access(integer), public.acc_lock_company_calendar(uuid), public.acc_lock_company_windows(uuid),
    public.acc_guard_analysis_window(), public.acc_create_cutoff(uuid), public.acc_close_company_window(uuid),
    public.acc_register_posting_dependency(uuid,text,text), public.acc_block_fixed_report_change()
FROM PUBLIC;
