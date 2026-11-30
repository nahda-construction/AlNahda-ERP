from django.core.exceptions import PermissionDenied, RequestDataTooBig, ValidationError as DomainValidationError
from django.http import Http404
from ninja import NinjaAPI
from ninja.errors import HttpError, ValidationError
from ninja.openapi.docs import Swagger

from apps.internal_api.access import EmployeeSessionAuth, docs_permission_required
from apps.internal_api.api import (
    JSONParser, handle_domain_validation, handle_forbidden, handle_http_error,
    handle_not_found, handle_parameter_errors,
)

from .views import router


api = NinjaAPI(
    title="ERP Internal Budget API",
    version="1.0",
    urls_namespace="internal-budgets",
    docs_url="/docs/",
    openapi_url="/openapi.json",
    docs=Swagger(settings={"validatorUrl": None}),
    docs_decorator=docs_permission_required,
    auth=EmployeeSessionAuth(),
    parser=JSONParser(),
)
for exception, handler in (
    (HttpError, handle_http_error),
    (ValidationError, handle_parameter_errors),
    (DomainValidationError, handle_domain_validation),
    (RequestDataTooBig, handle_domain_validation),
    (PermissionDenied, handle_forbidden),
    (Http404, handle_not_found),
):
    api.add_exception_handler(exception, handler)

api.add_router("", router)
