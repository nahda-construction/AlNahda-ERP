from django.db import migrations


# Keep the definitions historical so applying this migration later grants the same actions.
COST_PERMISSIONS = {
    "cost_view": "View direct service costs in scope",
    "cost_scope": "Manage direct service scope in scope",
    "cost_prepare": "Prepare direct service cost requests in scope",
    "cost_approve_prove": "Approve evidence of direct service performance in scope",
    "cost_approve_settle": "Approve direct service invoice reconciliation in scope",
    "cost_approve_allocate": "Approve direct service allocation in scope",
    "cost_approve_correct": "Approve direct service quantity correction in scope",
    "cost_approve_reverse": "Approve direct service correction reversal in scope",
    "cost_reject": "Reject or cancel a direct service cost request in scope",
    "cost_period": "Authorize an alternative direct service analysis window in scope",
}


def add_permissions(apps, schema_editor):
    db = schema_editor.connection.alias
    content_type, _ = apps.get_model("contenttypes", "ContentType").objects.using(db).get_or_create(
        app_label="access_control", model="projectaccess",
    )
    permissions = apps.get_model("auth", "Permission").objects.using(db)
    for codename, name in COST_PERMISSIONS.items():
        permissions.get_or_create(content_type=content_type, codename=codename, defaults={"name": name})


def remove_permissions(apps, schema_editor):
    apps.get_model("auth", "Permission").objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="access_control",
        content_type__model="projectaccess",
        codename__in=COST_PERMISSIONS,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("access_control", "0001_initial"), ("auth", "0012_alter_user_first_name_max_length")]

    operations = [migrations.RunPython(add_permissions, remove_permissions)]
