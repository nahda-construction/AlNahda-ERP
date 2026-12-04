from django.db import migrations, models


APPROVAL_EVIDENCE_SQL = """
CREATE FUNCTION public.acc_lock_review_permission(actor integer, code text)
RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
BEGIN
    -- Retain one complete, positive permission path for this approval.
    PERFORM grant_link.id
    FROM public.auth_user_user_permissions AS grant_link
    JOIN public.auth_permission AS permission ON permission.id = grant_link.permission_id
    JOIN public.django_content_type AS model ON model.id = permission.content_type_id
    WHERE grant_link.user_id = actor AND permission.codename = code
      AND model.app_label = 'access_control' AND model.model = 'projectaccess'
    ORDER BY grant_link.id LIMIT 1
    FOR SHARE OF grant_link, permission, model;
    IF FOUND THEN
        RETURN;
    END IF;

    PERFORM grant_link.id
    FROM public.auth_user_groups AS membership
    JOIN public.auth_group_permissions AS grant_link ON grant_link.group_id = membership.group_id
    JOIN public.auth_permission AS permission ON permission.id = grant_link.permission_id
    JOIN public.django_content_type AS model ON model.id = permission.content_type_id
    WHERE membership.user_id = actor AND permission.codename = code
      AND model.app_label = 'access_control' AND model.model = 'projectaccess'
    ORDER BY membership.id, grant_link.id LIMIT 1
    FOR SHARE OF membership, grant_link, permission, model;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Accounting approval permission is no longer available' USING ERRCODE = '42501';
    END IF;
END
$$;

CREATE FUNCTION public.acc_capture_approval_evidence()
RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE
    approval_scope public.accounting_journaldraft%ROWTYPE;
BEGIN
    SELECT journal.* INTO approval_scope
    FROM public.accounting_journaldraft AS journal
    JOIN public.accounting_journalrevision AS version ON version.journal_id = journal.id
    WHERE journal.id = NEW.journal_id AND version.id = NEW.revision_id
      AND version.number = journal.revision AND journal.status = 'APPROVED'
      AND journal.approved_by_id = NEW.actor_id
      AND journal.approved_fingerprint = version.fingerprint
    FOR NO KEY UPDATE OF journal;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Audit event does not match the approved content' USING ERRCODE = '23514';
    END IF;

    -- The existing pre-posting lock covers the account and project membership.
    -- These additional witness locks protect the concrete review paths until
    -- commit. They are not the shared actor-row gate required for publication.
    PERFORM public.acc_authorize_preposting(
        NEW.actor_id, approval_scope.company_id, approval_scope.project_id, 'acc_review', 'MANAGER'
    );
    PERFORM employee.id
    FROM public.auth_user_groups AS employee
    JOIN public.auth_group AS team ON team.id = employee.group_id
    WHERE employee.user_id = NEW.actor_id AND team.name = 'ERP_EMPLOYEE'
    ORDER BY employee.id LIMIT 1
    FOR SHARE OF employee, team;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Accounting employee membership is no longer available' USING ERRCODE = '42501';
    END IF;

    PERFORM company.id FROM public.projects_party AS company
    WHERE company.id = approval_scope.company_id AND company.identity_kind = 'COMPANY' AND company.active
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Accounting company scope is no longer available' USING ERRCODE = '42501';
    END IF;
    IF approval_scope.project_id IS NULL THEN
        PERFORM public.acc_lock_review_permission(NEW.actor_id, 'acc_company');
    ELSE
        PERFORM project.id FROM public.projects_project AS project
        WHERE project.id = approval_scope.project_id AND project.status = 'ACTIVE'
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Accounting project scope is no longer available' USING ERRCODE = '42501';
        END IF;
    END IF;
    PERFORM public.acc_lock_review_permission(NEW.actor_id, 'acc_review');
    PERFORM public.acc_lock_review_permission(NEW.actor_id, 'acc_view');
    NEW.occurred_at := clock_timestamp();
    RETURN NEW;
END
$$;

CREATE TRIGGER acc_capture_approval_evidence
BEFORE INSERT ON public.accounting_journalaudit
FOR EACH ROW WHEN (NEW.event = 'APPROVED')
EXECUTE FUNCTION public.acc_capture_approval_evidence();

REVOKE ALL ON FUNCTION public.acc_lock_review_permission(integer,text),
    public.acc_capture_approval_evidence() FROM PUBLIC;
"""

REVERSE_APPROVAL_EVIDENCE_SQL = """
DO $guard$
BEGIN
    LOCK TABLE public.accounting_journaldraft, public.accounting_journalrevision,
        public.accounting_journalline, public.accounting_journalaudit IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM public.accounting_journaldraft)
       OR EXISTS (SELECT 1 FROM public.accounting_journalrevision)
       OR EXISTS (SELECT 1 FROM public.accounting_journalline)
       OR EXISTS (SELECT 1 FROM public.accounting_journalaudit)
    THEN
        RAISE EXCEPTION 'Accounting approval history must be preserved; use a forward repair'
            USING ERRCODE = '23514';
    END IF;
END
$guard$;
DROP TRIGGER acc_capture_approval_evidence ON public.accounting_journalaudit;
DROP FUNCTION public.acc_capture_approval_evidence();
DROP FUNCTION public.acc_lock_review_permission(integer,text);
"""


class Migration(migrations.Migration):
    dependencies = [("accounting", "0002_drafts")]

    operations = [
        migrations.AddConstraint(
            model_name="journalaudit",
            constraint=models.UniqueConstraint(
                fields=("revision",), condition=models.Q(event="APPROVED"), name="acc_one_approval_per_revision",
            ),
        ),
        migrations.RunSQL(APPROVAL_EVIDENCE_SQL, REVERSE_APPROVAL_EVIDENCE_SQL),
    ]
