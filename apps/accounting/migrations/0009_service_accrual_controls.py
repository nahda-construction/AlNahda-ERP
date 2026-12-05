from importlib import import_module
from pathlib import Path

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


BUNDLE_SIGNATURE = (
    "public.acc_commit_posting_bundle(public.accounting_journaldraft, "
    "public.accounting_journalrevision, integer, uuid, boolean, uuid, uuid)"
)


def _posting_parts():
    previous = import_module("apps.accounting.migrations.0008_posting_scope_lock")
    directory = Path(__file__).parent
    sql = (directory / "post_writes.sql").read_text(encoding="utf-8")
    _, start, rest = sql.partition(previous.START)
    body, end, _ = rest.partition(previous.END)
    if not start or not end or body.count(previous.AFTER_AUTHORIZATION) != 1:
        raise ValueError("Missing protected posting command")
    body = body.replace(previous.AFTER_AUTHORIZATION, previous.AFTER_AUTHORIZATION + previous.SCOPE_LOCK)
    return start.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"), body


def install(apps, schema_editor):
    start, body = _posting_parts()
    declared_ids = """    new_posting uuid := gen_random_uuid();
    new_receipt uuid := gen_random_uuid();
"""
    writes = "    INSERT INTO public.accounting_ledgerposting ("
    authorization, separator, bundle = body.partition(writes)
    if not separator or authorization.count(declared_ids) != 1:
        raise ValueError("Missing accounted posting bundle")
    schema_editor.execute("""CREATE FUNCTION public.acc_commit_posting_bundle(
        draft public.accounting_journaldraft, version public.accounting_journalrevision,
        actor_id integer, request_key uuid, approve_together boolean, original uuid, period uuid
    ) RETURNS uuid LANGUAGE plpgsql SET search_path = pg_catalog AS $$
    DECLARE
    """ + declared_ids + "BEGIN\n" + separator + bundle, params=None)
    schema_editor.execute(f"REVOKE ALL ON FUNCTION {BUNDLE_SIGNATURE} FROM PUBLIC")
    schema_editor.execute(start + authorization.replace(declared_ids, "") + """
        RETURN public.acc_commit_posting_bundle(draft, version, actor_id, request_key, approve_together, original, period);
    END
    $$;
    """, params=None)
    schema_editor.execute(Path(__file__).with_name("service_accrual_writes.sql").read_text(encoding="utf-8"), params=None)


def remove(apps, schema_editor):
    schema_editor.execute("""
        LOCK TABLE public.accounting_journaldraft, public.accounting_ledgerposting, public.accounting_analysiscutoff,
            public.accounting_serviceaccrualsample, public.accounting_serviceaccrualwitness,
            public.accounting_serviceaccrualclaim IN ACCESS EXCLUSIVE MODE;
        DO $guard$
        BEGIN
            IF EXISTS (SELECT FROM public.accounting_serviceaccrualsample) THEN
                RAISE EXCEPTION 'Protected service accrual reservation prevents rollback' USING ERRCODE = '23514';
            END IF;
            IF EXISTS (SELECT FROM public.accounting_journaldraft)
               OR EXISTS (SELECT FROM public.accounting_analysiscutoff) THEN
                RAISE EXCEPTION 'Protected accounting history prevents destructive rollback' USING ERRCODE = '23514';
            END IF;
        END
        $guard$;
        DROP TRIGGER acc_claim_service_accrual ON public.accounting_ledgerposting;
        DROP TRIGGER acc_protect_service_sample ON public.accounting_serviceaccrualsample;
        DROP TRIGGER acc_fixed_service_witness ON public.accounting_serviceaccrualwitness;
        DROP TRIGGER acc_fixed_service_claim ON public.accounting_serviceaccrualclaim;
        DROP FUNCTION public.acc_post_service_accrual(uuid, text, text);
        DROP FUNCTION public.acc_claim_service_accrual();
        DROP FUNCTION public.acc_bind_service_witness(uuid, text, uuid, integer, integer);
        DROP FUNCTION public.acc_assert_service_witness(uuid, uuid);
        DROP FUNCTION public.acc_protect_service_sample();
    """)
    start, body = _posting_parts()
    schema_editor.execute(start + body, params=None)
    schema_editor.execute(f"DROP FUNCTION {BUNDLE_SIGNATURE}")


class Migration(migrations.Migration):

    dependencies = [
        ('accounting', '0008_posting_scope_lock'),
        ('costing', '0003_service_accrual_candidate'),
        ('projects', '0003_worknode_project_target'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ServiceAccrualSample',
            fields=[
                ('candidate', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False, to='costing.serviceaccrualcandidate')),
                ('payable_reference', models.CharField(max_length=160)),
                ('login_name', models.CharField(max_length=63)),
                ('login_oid', models.PositiveBigIntegerField()),
                ('active', models.BooleanField(default=True)),
                ('company', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='projects.party')),
                ('expense', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='accounting.account')),
                ('payable', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='accounting.account')),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='projects.project')),
                ('service_actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('supplier', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='projects.party')),
                ('window', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='accounting.analysiswindow')),
                ('work_node', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='projects.worknode')),
            ],
        ),
        migrations.CreateModel(
            name='ServiceAccrualClaim',
            fields=[
                ('sample', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False, to='accounting.serviceaccrualsample')),
                ('posting', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to='accounting.ledgerposting')),
            ],
        ),
        migrations.CreateModel(
            name='ServiceAccrualWitness',
            fields=[
                ('sample', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False, to='accounting.serviceaccrualsample')),
                ('source_fingerprint', models.CharField(max_length=64)),
                ('journal_fingerprint', models.CharField(max_length=64)),
                ('witnessed_at', models.DateTimeField()),
                ('approver', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('revision', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, to='accounting.journalrevision')),
            ],
        ),
        migrations.AddConstraint(
            model_name='serviceaccrualsample',
            constraint=models.UniqueConstraint(fields=('company', 'project'), name='acc_service_sample_scope'),
        ),
        migrations.RunPython(install, remove),
    ]
