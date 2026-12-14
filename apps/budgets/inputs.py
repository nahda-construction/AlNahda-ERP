import re
from datetime import date
from decimal import Decimal
from uuid import UUID

from .models import BudgetCoverage, BudgetLine, BudgetReference, BudgetResource


class InvalidBudgetInput(ValueError):
    def __init__(self, message, *, field_errors=None):
        super().__init__(message)
        self.field_errors = field_errors


def _text_limits(model, **labels):
    return tuple((key, model._meta.get_field(key).max_length, label) for key, label in labels.items())


_LINE_TEXT = _text_limits(
    BudgetLine, bucket_kind="نوع وعاء السطر", method="طريقة السطر", component_key="مفتاح مكوّن السطر",
)
_RESOURCE_TEXT = _text_limits(BudgetResource, description="وصف المورد", method="طريقة المورد")
_COVERAGE_TEXT = _text_limits(
    BudgetCoverage, component_key="مفتاح مكوّن التغطية", share_key="مفتاح الحصة",
    category="فئة التغطية", contribution="نوع المساهمة", plan_ref="مرجع الخطة", material_key="مفتاح الخامة",
)
_REFERENCE_TEXT = _text_limits(BudgetReference, code="رمز المرجع", meaning="معنى المرجع")


def _check_text_fields(row, limits, path):
    if not isinstance(row, dict):
        raise InvalidBudgetInput("expected an object")
    for key, limit, label in limits:
        value = row.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise InvalidBudgetInput(f"{key}: expected text")
        if len(value) > limit:
            message = f"الحد الأقصى لحقل {label} هو {limit} حرفًا."
            raise InvalidBudgetInput(message, field_errors={f"{path}.{key}": [message]})


_DECIMAL_TEXT = re.compile(r"\+?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)\Z")
_HEX_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_FOUR_PLACES = frozenset({
    "quantity", "unit_price", "required_quantity", "share_quantity",
})
_TWO_PLACES = frozenset({
    "source_amount", "expected_amount", "amount", "included_amount",
})
_UUID_FIELDS = frozenset({
    "id", "version_id", "cloned_from_version_id", "expected_basis", "previous_basis",
    "work_node_id", "cost_element_id", "unit_id", "purchase_unit_id",
    "resource_id", "party_id", "remove_line_id", "source_line_id",
})
_DATE_FIELDS = frozenset({"effective_date", "source_date"})
_COMMON_FIELDS = frozenset({"version_id", "expected_revision"})
_COMMAND_FIELDS = {
    "CREATE": frozenset({"cloned_from_version_id", "expected_basis", "reason"}),
    "EDIT": _COMMON_FIELDS | {"lines", "line", "remove_line_id"},
    "SUBMIT": _COMMON_FIELDS,
    "REVIEW": _COMMON_FIELDS | {"review_fingerprint", "reason"},
    "RETURN": _COMMON_FIELDS | {"reason"},
    "APPROVE": _COMMON_FIELDS | {"review_fingerprint", "effective_date", "reason"},
    "CANCEL_DRAFT": _COMMON_FIELDS | {"reason"},
    "CANCEL_FUTURE": _COMMON_FIELDS | {"reason"},
    "REBASE": _COMMON_FIELDS | {"expected_basis", "previous_basis", "reason"},
    "TRANSFER": _COMMON_FIELDS | {"source_line_id", "destination_line_ids", "lines", "reason"},
}
_REASON_REQUIRED = frozenset({
    "RETURN", "CANCEL_DRAFT", "CANCEL_FUTURE", "REBASE", "TRANSFER",
})


def normalize_uuid(value, field):
    try:
        if isinstance(value, UUID):
            return str(value)
        if not isinstance(value, str):
            raise ValueError
        return str(UUID(value))
    except ValueError as exc:
        raise InvalidBudgetInput(f"{field}: expected a UUID") from exc


def _date(value, field):
    if not isinstance(value, str):
        raise InvalidBudgetInput(f"{field}: expected an ISO date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise InvalidBudgetInput(f"{field}: expected an ISO date") from exc
    if value != parsed.isoformat():
        raise InvalidBudgetInput(f"{field}: expected YYYY-MM-DD")
    return value


def _decimal(value, field, places):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise InvalidBudgetInput(f"{field}: expected an exact decimal string")
    if isinstance(value, Decimal):
        if not value.is_finite() or not -places <= value.as_tuple().exponent <= 14:
            raise InvalidBudgetInput(f"{field}: expected a finite decimal within the input precision")
        if value.adjusted() > 13:
            raise InvalidBudgetInput(f"{field}: exceeds its input limit")
        raw = format(value, "f")
    else:
        raw = str(value)
    # NUMERIC(16,2) is the widest evidence field in the contract.
    if len(raw) > 32 or not _DECIMAL_TEXT.fullmatch(raw):
        raise InvalidBudgetInput(f"{field}: expected a finite non-negative decimal")
    number = Decimal(raw)
    if number.as_tuple().exponent < -places:
        raise InvalidBudgetInput(f"{field}: exceeds {places} decimal places")
    maximum = Decimal("1000000") if field in _FOUR_PLACES else Decimal("99999999999999.99")
    if number > maximum:
        raise InvalidBudgetInput(f"{field}: exceeds its input limit")
    return format(number, f".{places}f")


def _text(value, field):
    if not isinstance(value, str) or "\x00" in value:
        raise InvalidBudgetInput(f"{field}: expected valid text")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise InvalidBudgetInput(f"{field}: expected valid UTF-8 text") from exc
    return value


def _normalize(value, field="", depth=0):
    if depth > 24:
        raise InvalidBudgetInput("budget payload nesting is too deep")
    if value is None:
        return None
    if field in _FOUR_PLACES:
        return _decimal(value, field, 4)
    if field in _TWO_PLACES:
        return _decimal(value, field, 2)
    if field in _UUID_FIELDS:
        return normalize_uuid(value, field)
    if field in _DATE_FIELDS:
        return _date(value, field)
    if isinstance(value, dict):
        return {
            _text(k, "payload field"): _normalize(v, k, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_normalize(v, "", depth + 1) for v in value]
    if isinstance(value, str):
        return _text(value, field)
    if isinstance(value, (bool, int)):
        return value
    raise InvalidBudgetInput(f"{field}: unsupported input type")


def _normalize_line(line, path="line"):
    if not isinstance(line, dict):
        raise InvalidBudgetInput("line: expected an object")
    # The one-resource form is converted to the same stored resource shape as
    # the detailed editor. It still goes through the protected money routine.
    if line.get("method") == "RESOURCE" and "estimate" in line and "resources" not in line:
        estimate = line["estimate"]
        if not isinstance(estimate, dict) or estimate.get("origin") != "COMPUTED":
            raise InvalidBudgetInput("line: shorthand requires a computed estimate")
        line = {key: value for key, value in line.items() if key != "estimate"}
        line["resources"] = [{
            "position": 1,
            "description": line.pop("description", estimate.get("source_scope", "")),
            "method": "COMPUTED",
            "estimate": estimate,
        }]
    if "resources" in line:
        resources = line["resources"]
        if not isinstance(resources, list) or len(resources) > 100:
            raise InvalidBudgetInput("resources: expected at most 100 resources per line")
    # Check the stored shape, including the description inherited by the shorthand.
    _check_text_fields(line, _LINE_TEXT, path)
    for index, resource in enumerate(line.get("resources", [])):
        _check_text_fields(resource, _RESOURCE_TEXT, f"{path}.resources[{index}]")
    coverage = line.get("coverage", [])
    if not isinstance(coverage, list):
        raise InvalidBudgetInput("coverage: expected an array")
    for index, entry in enumerate(coverage):
        _check_text_fields(entry, _COVERAGE_TEXT, f"{path}.coverage[{index}]")
    return line


def _normalize_lines(lines):
    if not isinstance(lines, list) or len(lines) > 2_000:
        raise InvalidBudgetInput("lines: expected at most 2,000 lines")
    lines = [_normalize_line(line, f"lines[{i}]") for i, line in enumerate(lines)]
    if sum(len(line.get("resources", [])) for line in lines) > 20_000:
        raise InvalidBudgetInput("lines: expected at most 20,000 resources per version")
    return lines


def normalize_request_key(request_key):
    key = _text(request_key, "request_key")
    if not key.strip() or len(key) > 128:
        raise InvalidBudgetInput("request_key: expected 1 to 128 characters")
    return key


def normalize_budget_command(operation, payload):
    if operation not in _COMMAND_FIELDS or not isinstance(payload, dict):
        raise InvalidBudgetInput("invalid budget command")
    if not payload.keys() <= _COMMAND_FIELDS[operation]:
        raise InvalidBudgetInput("unexpected budget command fields")
    data = _normalize(payload)

    if operation != "CREATE":
        if data.get("version_id") is None:
            raise InvalidBudgetInput("version_id is required")
        revision = data.get("expected_revision")
        if type(revision) is not int or not 0 <= revision <= 2_147_483_647:
            raise InvalidBudgetInput("expected_revision: expected a non-negative integer")

    if "reason" in data:
        reason = data["reason"]
        if not isinstance(reason, str):
            raise InvalidBudgetInput("reason: expected text")
        data["reason"] = reason.strip()
    if (operation in _REASON_REQUIRED or data.get("cloned_from_version_id")) and not data.get("reason"):
        raise InvalidBudgetInput("a reason is required")

    if operation == "EDIT":
        variants = data.keys() & {"lines", "line", "remove_line_id"}
        if len(variants) != 1:
            raise InvalidBudgetInput("EDIT requires a line, lines, or remove_line_id")
        if "lines" in data:
            data["lines"] = _normalize_lines(data["lines"])
        elif "line" in data:
            data["line"] = _normalize_line(data["line"])
        elif data["remove_line_id"] is None:
            raise InvalidBudgetInput("remove_line_id is required")

    if operation == "TRANSFER":
        if data.get("source_line_id") is None:
            raise InvalidBudgetInput("source_line_id is required")
        destinations = data.get("destination_line_ids")
        if not isinstance(destinations, list) or not 1 <= len(destinations) <= 2_000:
            raise InvalidBudgetInput("destination_line_ids: expected one or more line UUIDs")
        destinations = [normalize_uuid(value, "destination_line_ids") for value in destinations]
        if data["source_line_id"] in destinations or len(set(destinations)) != len(destinations):
            raise InvalidBudgetInput("transfer destination lines must be distinct from each other and the source")
        data["destination_line_ids"] = destinations
        data["lines"] = _normalize_lines(data.get("lines"))

    if operation in {"REVIEW", "APPROVE"}:
        fingerprint = data.get("review_fingerprint")
        if not isinstance(fingerprint, str) or not _HEX_SHA256.fullmatch(fingerprint):
            raise InvalidBudgetInput("review_fingerprint: expected a SHA-256 digest")
    if operation == "REBASE" and "expected_basis" not in data:
        raise InvalidBudgetInput("expected_basis is required, with null for no effective version")
    return data


def normalize_budget_reference(payload):
    if not isinstance(payload, dict):
        raise InvalidBudgetInput("invalid budget reference data")
    data = _normalize(payload)
    _check_text_fields(data, _REFERENCE_TEXT, "reference")
    return data
