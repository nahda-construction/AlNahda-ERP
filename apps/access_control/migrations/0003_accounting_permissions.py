from django.db import migrations


ACCOUNTING_PERMISSIONS = {
    "acc_view": "View synthetic accounting within the authorized scope",
    "acc_company": "Access company-scoped synthetic accounting without a project",
    "acc_prepare": "Prepare synthetic journals in scope",
    "acc_review": "Review synthetic journals in scope",
    "acc_post": "Exercise the synthetic journal posting authorization checks",
}


def add_permissions(apps, schema_editor):
    db = schema_editor.connection.alias
    model = apps.get_model("contenttypes", "ContentType").objects.using(db).get(
        app_label="access_control", model="projectaccess",
    )
    permissions = apps.get_model("auth", "Permission").objects.using(db)
    for codename, name in ACCOUNTING_PERMISSIONS.items():
        permissions.get_or_create(content_type=model, codename=codename, defaults={"name": name})


def remove_permissions(apps, schema_editor):
    apps.get_model("auth", "Permission").objects.using(schema_editor.connection.alias).filter(
        content_type__app_label="access_control",
        content_type__model="projectaccess",
        codename__in=ACCOUNTING_PERMISSIONS,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("access_control", "0002_cost_permissions")]

    operations = [migrations.RunPython(add_permissions, remove_permissions)]
