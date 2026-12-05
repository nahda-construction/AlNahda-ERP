from pathlib import Path

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def install_matrix(apps, schema_editor):
    permission = apps.get_model("auth", "Permission")
    content_type = apps.get_model("contenttypes", "ContentType").objects.using(
        schema_editor.connection.alias,
    ).get(app_label="access_control", model="projectaccess")
    permission.objects.using(schema_editor.connection.alias).get_or_create(
        content_type=content_type, codename="perm_matrix_manage",
        defaults={"name": "Manage the scoped accounting permissions matrix"},
    )
    sql = Path(__file__).with_name("permission_matrix.sql").read_text(encoding="utf-8")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(sql)


def uninstall_matrix(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("""
            LOCK TABLE public.access_control_permissionmatrixaudit IN ACCESS EXCLUSIVE MODE;
            DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM public.access_control_permissionmatrixaudit) THEN
                    RAISE EXCEPTION 'Permissions matrix audit history must be preserved' USING ERRCODE = '23514';
                END IF;
            END
            $guard$;
            DROP TRIGGER perm_matrix_audit_append_only ON public.access_control_permissionmatrixaudit;
            DROP FUNCTION public.perm_matrix_audit_guard();
            DROP FUNCTION public.perm_matrix_apply(integer, integer, text, text, text, text);
            DROP FUNCTION public.perm_matrix_preview(integer, integer, text, text);
            DROP FUNCTION public.perm_matrix_plan(integer, integer, text, text);
            DROP FUNCTION public.perm_matrix_digest(integer, integer, text, text);
            DROP FUNCTION public.perm_matrix_lock_scopes(integer, integer);
            DROP FUNCTION public.perm_matrix_list(integer);
            DROP FUNCTION public.perm_matrix_manager_guard(integer, integer, text, boolean);
            DROP FUNCTION public.perm_matrix_row(integer, integer, text, boolean);
            DROP FUNCTION public.perm_matrix_effect(integer, text, text, boolean);
            DROP FUNCTION public.perm_matrix_cover(integer, integer);
            DROP FUNCTION public.perm_matrix_manager(integer);
            DROP FUNCTION public.perm_matrix_scope(integer, boolean);
            DROP FUNCTION public.perm_matrix_snapshot(integer);
            DROP FUNCTION public.perm_matrix_employee(integer);
            DROP FUNCTION public.perm_matrix_codes();
        """)
    apps.get_model("auth", "Permission").objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="access_control", content_type__model="projectaccess",
        codename="perm_matrix_manage",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("access_control", "0004_authorization_anchor"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PermissionMatrixAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(max_length=24)),
                ("operation", models.CharField(max_length=6)),
                ("reason", models.TextField()),
                ("before", models.JSONField()),
                ("after", models.JSONField()),
                ("occurred_at", models.DateTimeField()),
                ("actor", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="permission_matrix_actions", to=settings.AUTH_USER_MODEL,
                )),
                ("subject", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="permission_matrix_changes", to=settings.AUTH_USER_MODEL,
                )),
            ],
        ),
        migrations.RunPython(install_matrix, uninstall_matrix),
    ]
