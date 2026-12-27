"""Trust ingress headers only after authenticating the configured edge proxy."""
import hmac
from ipaddress import ip_address

from django.conf import settings
from django.http import JsonResponse


def _normalize_client_ip(raw_ip: str) -> str | None:
    if not raw_ip:
        return None
    try:
        client = ip_address(raw_ip.strip())
    except ValueError:
        return None
    return str(getattr(client, "ipv4_mapped", None) or client)


class TrustedIngressMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = None
        expected = settings.QUANTNEST_PROXY_TOKEN
        token = request.headers.get("X-QuantNest-Proxy-Token", "")
        trusted = bool(expected and hmac.compare_digest(expected.encode(), token.encode()))
        internal_probe = (
            request.path in {"/livez", "/readyz", "/health/", "/health/live/", "/health/ready/", "/metrics/"}
            and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
        )
        if settings.QUANTNEST_DEPLOYMENT_MODE == "public" and request.path != "/api/v1/research/tools/" and not internal_probe:
            if not trusted:
                response = JsonResponse({
                    "code": "untrusted_ingress",
                    "message": "The application gateway could not be verified. Open QuantNest using its configured site URL or contact support.",
                }, status=403)
        if trusted:
            # Gateways overwrite this single-address header. Standard forwarded
            # chains are not used: proxies can append or replace their contents.
            normalized = _normalize_client_ip(request.headers.get("X-QuantNest-Client-IP", ""))
            if normalized:
                request.META["REMOTE_ADDR"] = normalized
        if response is None:
            response = self.get_response(request)
        if request.path.startswith(("/api/", "/admin/", "/ws/")):
            response["Cache-Control"] = "private, no-store"
            if "Content-Security-Policy" not in response.headers:
                # Never dynamically hash and whitelist inline <script> blocks from responses.
                response["Content-Security-Policy"] = (
                    "default-src 'self'; base-uri 'self'; object-src 'none'; "
                    "frame-ancestors 'none'; script-src 'self'; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; form-action 'self'"
                )
            response["X-Content-Type-Options"] = "nosniff"
        return response


class TrustedWebSocketIngress:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        expected = settings.QUANTNEST_PROXY_TOKEN
        headers = scope.get("headers", [])
        tokens = [value for key, value in headers if key.lower() == b"x-quantnest-proxy-token"]
        trusted = bool(expected and len(tokens) == 1 and hmac.compare_digest(tokens[0], expected.encode()))
        if settings.QUANTNEST_DEPLOYMENT_MODE == "public" or expected:
            if not trusted:
                await send({"type": "websocket.close", "code": 4403})
                return
        if trusted:
            client_ips = [value for key, value in headers if key.lower() == b"x-quantnest-client-ip"]
            if client_ips:
                try:
                    normalized = _normalize_client_ip(client_ips[-1].decode("ascii"))
                except UnicodeDecodeError:
                    normalized = None
                if normalized:
                    scope = dict(scope)
                    port = scope["client"][1] if scope.get("client") else 0
                    scope["client"] = (normalized, port)
        await self.app(scope, receive, send)
