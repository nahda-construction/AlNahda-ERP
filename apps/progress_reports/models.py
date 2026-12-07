"""Additive storage for the opt-in synthetic internal draft lane."""
from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class SyntheticAssignment(models.Model):
    employee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    project = models.ForeignKey("projects.Project", on_delete=models.PROTECT)
    item = models.ForeignKey("projects.WorkNode", on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("employee","project","item"),name="progress_syn_scope_unique")]


class SyntheticDraft(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    assignment = models.ForeignKey(SyntheticAssignment,on_delete=models.PROTECT)
    project_reference = models.CharField(max_length=240)
    item_reference = models.CharField(max_length=240)
    first_date = models.DateField()
    last_date = models.DateField()
    title = models.CharField(max_length=120)
    note = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=5,default="DRAFT",editable=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(status="DRAFT",first_date__lte=F("last_date"))
            & ~Q(title__regex=r"^\s*$") & ~Q(note__regex=r"^\s*$"),name="progress_syn_draft_shape")]


class SyntheticReviewer(models.Model):
    assignment = models.OneToOneField(SyntheticAssignment,on_delete=models.PROTECT)
    active = models.BooleanField(default=True)


class SyntheticReviewEvent(models.Model):
    draft = models.ForeignKey(SyntheticDraft,on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    kind = models.CharField(max_length=17)
    reason = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("draft","kind"),name="progress_syn_review_event_unique"),
            models.CheckConstraint(condition=Q(kind="SUBMITTED",reason="") | (Q(kind="CHANGES_REQUESTED") & ~Q(reason__regex=r"^\s*$")),name="progress_syn_review_event_shape"),
        ]


class SyntheticDraftReplacement(models.Model):
    requested_change = models.OneToOneField(SyntheticReviewEvent,on_delete=models.PROTECT)
    replacement = models.OneToOneField(SyntheticDraft,on_delete=models.PROTECT)


class SyntheticTechnicalReview(models.Model):
    draft = models.OneToOneField(SyntheticDraft,on_delete=models.PROTECT)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    completed_at = models.DateTimeField(default=timezone.now)


class SyntheticApprovalEntitlement(models.Model):
    assignment = models.OneToOneField(SyntheticAssignment,on_delete=models.PROTECT)
    active = models.BooleanField(default=True)


class SyntheticInternalApproval(models.Model):
    review = models.OneToOneField(SyntheticTechnicalReview,on_delete=models.PROTECT)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    approved_at = models.DateTimeField(default=timezone.now)


class SyntheticPublicationEntitlement(models.Model):
    assignment = models.OneToOneField(SyntheticAssignment,on_delete=models.PROTECT)
    active = models.BooleanField(default=True)


class SyntheticPublicationRecord(models.Model):
    approval = models.OneToOneField(SyntheticInternalApproval,on_delete=models.PROTECT)
    publisher = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    snapshot_title = models.CharField(max_length=120)
    snapshot_note = models.TextField()
    attachment_manifest = models.JSONField(default=list)
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=Q(attachment_manifest=[]),name="progress_syn_publication_no_attachments",
        )]


class SyntheticOwnerProjectGrant(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    project = models.ForeignKey("projects.Project",on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("owner","project"),name="progress_syn_owner_project_unique")]


class SyntheticOwnerTextProjection(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    publication_record = models.OneToOneField(SyntheticPublicationRecord,on_delete=models.PROTECT)
    fixture_project = models.ForeignKey("projects.Project",on_delete=models.PROTECT)
    released_by = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    safe_title = models.CharField(max_length=120)
    safe_summary = models.CharField(max_length=800)
    released_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=~Q(safe_title__regex=r"^\s*$") & ~Q(safe_summary__regex=r"^\s*$"),
            name="progress_syn_owner_text_shape",
        )]


class SyntheticFixtureImage(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    project = models.ForeignKey("projects.Project",on_delete=models.PROTECT)
    fixture_code = models.CharField(max_length=4)
    payload = models.BinaryField(max_length=4096)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("project","fixture_code"),name="progress_syn_fixture_img_unique"),
                       models.CheckConstraint(condition=Q(fixture_code__in=("A-01","A-02","B-01")),
                                              name="progress_syn_fixture_img_code")]


class SyntheticOwnerAttachment(models.Model):
    projection = models.ForeignKey(SyntheticOwnerTextProjection,on_delete=models.PROTECT)
    image = models.ForeignKey(SyntheticFixtureImage,on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("projection","image"),name="progress_syn_owner_attachment_unique")]


class SyntheticPrivateV2Image(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid4,editable=False)
    publication_record = models.OneToOneField(SyntheticPublicationRecord,on_delete=models.PROTECT)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.PROTECT)
    payload = models.BinaryField(max_length=4096)
    recorded_at = models.DateTimeField(default=timezone.now)


class SyntheticOwnerNoteReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    projection = models.ForeignKey(SyntheticOwnerTextProjection, on_delete=models.PROTECT)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_key = models.UUIDField(editable=False)
    note = models.CharField(max_length=800)
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("projection", "owner", "request_key"),
                                    name="progress_syn_owner_note_replay"),
            models.CheckConstraint(condition=~Q(note__regex=r"^\s*$"),
                                   name="progress_syn_owner_note_text"),
        ]


class SyntheticOwnerPublicationSeries(models.Model):
    """Migration catalog mapping only; composite foreign keys are installed by SQL."""

    id = models.UUIDField(primary_key=True, editable=False)
    project_id = models.UUIDField(editable=False)
    current_projection_id = models.UUIDField(null=True, editable=False)

    class Meta:
        db_table = "progress_owner_series"
        default_permissions = ()


class SyntheticOwnerPublicationVersion(models.Model):
    """Migration catalog mapping only; membership writes use protected SQL."""

    projection_id = models.UUIDField(primary_key=True, editable=False)
    series_id = models.UUIDField(editable=False)
    project_id = models.UUIDField(editable=False)
    parent_projection_id = models.UUIDField(null=True, editable=False)

    class Meta:
        db_table = "progress_owner_series_version"
        default_permissions = ()


class SyntheticOwnerReplacementImage(models.Model):
    projection = models.OneToOneField(SyntheticOwnerTextProjection, on_delete=models.PROTECT)
    image = models.OneToOneField(SyntheticPrivateV2Image, on_delete=models.PROTECT)

    class Meta:
        default_permissions = ()


class SyntheticOwnerWithdrawalEntitlement(models.Model):
    assignment = models.OneToOneField(SyntheticAssignment, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)

    class Meta:
        default_permissions = ()


class SyntheticOwnerWithdrawal(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    series = models.OneToOneField(SyntheticOwnerPublicationSeries, on_delete=models.PROTECT)
    projection = models.OneToOneField(SyntheticOwnerTextProjection, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.CharField(max_length=400)
    withdrawn_at = models.DateTimeField(default=timezone.now)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=~Q(reason__regex=r"^\s*$"),
                                              name="progress_syn_owner_withdrawal_reason")]
