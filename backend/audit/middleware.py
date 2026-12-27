import uuid

from common.observability import set_request_id

from .services import audit_request


class AuditContextMiddleware:
    """Expose request attribution and a correlation ID to logs and nested model saves."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        req_id = (request.headers.get("X-Request-ID") or "").strip()[:64] or uuid.uuid4().hex[:16]
        request.request_id = req_id
        set_request_id(req_id)
        token = audit_request.set(request)
        try:
            response = self.get_response(request)
            response["X-Request-ID"] = req_id
            return response
        finally:
            audit_request.reset(token)
            set_request_id("")
