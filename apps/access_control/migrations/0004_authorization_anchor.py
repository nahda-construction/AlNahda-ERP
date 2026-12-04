from django.db import migrations


# Accounting holds a shared row lock before reading current eligibility. A
# supported ACL writer updates the same row before locking any source rows.
FORWARD_SQL = """
CREATE TABLE public.access_control_authorization_anchor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    revision_marker boolean NOT NULL DEFAULT false
);

INSERT INTO public.access_control_authorization_anchor DEFAULT VALUES;
REVOKE ALL ON TABLE public.access_control_authorization_anchor FROM PUBLIC;

CREATE FUNCTION public.erp_lock_authorization()
RETURNS void
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog
AS $$
BEGIN
    PERFORM singleton
    FROM public.access_control_authorization_anchor
    WHERE singleton
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Authorization anchor is unavailable' USING ERRCODE = '55000';
    END IF;
END
$$;

CREATE FUNCTION public.erp_serialize_authorization_change()
RETURNS trigger
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    -- A physical update also prevents a higher-isolation reader from using
    -- an older authorization snapshot after a writer wins.
    UPDATE public.access_control_authorization_anchor
    SET revision_marker = NOT revision_marker
    WHERE singleton;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Authorization anchor is unavailable' USING ERRCODE = '55000';
    END IF;
    RETURN NULL;
END
$$;

REVOKE ALL ON FUNCTION public.erp_lock_authorization() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.erp_serialize_authorization_change() FROM PUBLIC;

CREATE TRIGGER erp_authorization_project_member
BEFORE INSERT OR UPDATE OF user_id, project_id, role, active OR DELETE
ON public.access_control_projectaccess
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_direct_grant
BEFORE INSERT OR UPDATE OR DELETE ON public.auth_user_user_permissions
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_group_member
BEFORE INSERT OR UPDATE OR DELETE ON public.auth_user_groups
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_group_grant
BEFORE INSERT OR UPDATE OR DELETE ON public.auth_group_permissions
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_account
BEFORE UPDATE OF id, is_active OR DELETE ON public.auth_user
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_group_identity
BEFORE UPDATE OF id, name OR DELETE ON public.auth_group
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_permission_identity
BEFORE UPDATE OF id, codename, content_type_id OR DELETE ON public.auth_permission
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();

CREATE TRIGGER erp_authorization_permission_scope
BEFORE UPDATE OF id, app_label, model OR DELETE ON public.django_content_type
FOR EACH STATEMENT EXECUTE FUNCTION public.erp_serialize_authorization_change();
"""


REVERSE_SQL = """
DROP TRIGGER erp_authorization_permission_scope ON public.django_content_type;
DROP TRIGGER erp_authorization_permission_identity ON public.auth_permission;
DROP TRIGGER erp_authorization_group_identity ON public.auth_group;
DROP TRIGGER erp_authorization_account ON public.auth_user;
DROP TRIGGER erp_authorization_group_grant ON public.auth_group_permissions;
DROP TRIGGER erp_authorization_group_member ON public.auth_user_groups;
DROP TRIGGER erp_authorization_direct_grant ON public.auth_user_user_permissions;
DROP TRIGGER erp_authorization_project_member ON public.access_control_projectaccess;
DROP FUNCTION public.erp_serialize_authorization_change();
DROP FUNCTION public.erp_lock_authorization();
DROP TABLE public.access_control_authorization_anchor;
"""


class Migration(migrations.Migration):
    dependencies = [("access_control", "0003_accounting_permissions")]

    operations = [migrations.RunSQL(FORWARD_SQL, REVERSE_SQL)]
