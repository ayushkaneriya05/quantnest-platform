"""Deterministic OpenAPI 3.1 schema generator for QuantNest REST APIs."""
from __future__ import annotations

import re
from typing import Any

from django.conf import settings
from django.http import JsonResponse
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework import serializers


_PATH_CONVERTER_RE = re.compile(r"<(?:(?P<converter>[^:>]+):)?(?P<name>[^>]+)>")
_REGEX_PARAM_RE = re.compile(r"\(\?P<(?P<name>[^>]+)>[^)]+\)")


def _normalize_path(raw: str) -> tuple[str, list[dict[str, Any]]]:
    params: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _conv_sub(match: re.Match[str]) -> str:
        name = match.group("name")
        conv = match.group("converter") or "str"
        if name not in seen:
            seen.add(name)
            schema_type = "integer" if conv == "int" else "string"
            params.append({"name": name, "in": "path", "required": True, "schema": {"type": schema_type}})
        return f"{{{name}}}"

    path = _PATH_CONVERTER_RE.sub(_conv_sub, raw)

    def _regex_sub(match: re.Match[str]) -> str:
        name = match.group("name")
        if name not in seen:
            seen.add(name)
            params.append({"name": name, "in": "path", "required": True, "schema": {"type": "string"}})
        return f"{{{name}}}"

    path = _REGEX_PARAM_RE.sub(_regex_sub, path)
    path = path.replace("^", "").replace("$", "").replace("\\.", ".")
    if not path.startswith("/"):
        path = "/" + path
    return path, params


def _serializer_to_schema(
    serializer_cls: type[serializers.BaseSerializer],
    *,
    mode: str = "response",
    partial: bool = False,
) -> dict[str, Any]:
    props: dict[str, Any] = {}
    required: list[str] = []
    try:
        instance = serializer_cls()
        fields_map = getattr(instance, "fields", {})
    except Exception:
        return {"type": "object"}

    for name, field in fields_map.items():
        if mode == "response" and getattr(field, "write_only", False):
            continue
        if mode == "request" and getattr(field, "read_only", False):
            continue
        f_type = "string"
        if isinstance(field, serializers.BooleanField):
            f_type = "boolean"
        elif isinstance(field, serializers.IntegerField):
            f_type = "integer"
        elif isinstance(field, (serializers.FloatField, serializers.DecimalField)):
            f_type = "number"
        elif isinstance(field, (serializers.ListField, serializers.ListSerializer)):
            f_type = "array"
        elif isinstance(field, (serializers.DictField, serializers.JSONField, serializers.BaseSerializer)):
            f_type = "object"
        prop: dict[str, Any] = {"type": f_type}
        if getattr(field, "allow_null", False):
            prop["type"] = [f_type, "null"]
        props[name] = prop
        if not partial and getattr(field, "required", False) and not getattr(field, "read_only", False):
            required.append(name)

    schema: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        schema["required"] = sorted(required)
    return schema


def _walk_patterns(patterns, prefix: str = "") -> list[tuple[str, Any]]:
    discovered: list[tuple[str, Any]] = []
    for entry in patterns:
        if isinstance(entry, URLResolver):
            sub_prefix = prefix + str(entry.pattern)
            discovered.extend(_walk_patterns(entry.url_patterns, sub_prefix))
        elif isinstance(entry, URLPattern):
            full = prefix + str(entry.pattern)
            discovered.append((full, entry.callback))
    return discovered


def _http_methods_for_callback(callback: Any) -> list[str]:
    actions = getattr(callback, "actions", None)
    if isinstance(actions, dict) and actions:
        return sorted(m.lower() for m in actions.keys() if m.lower() in {"get", "post", "put", "patch", "delete"})
    view_cls = getattr(callback, "cls", None) or getattr(callback, "view_class", None)
    if view_cls is not None:
        allowed = getattr(view_cls, "http_method_names", ())
        methods = [m for m in ("get", "post", "put", "patch", "delete") if m in allowed and hasattr(view_cls, m)]
        if methods:
            return methods
    return ["get"]


def build_openapi_schema() -> dict[str, Any]:
    """Generate a deterministic OpenAPI 3.1.0 schema covering all /api/v1/ endpoints."""
    resolver = get_resolver()
    paths: dict[str, dict[str, Any]] = {}
    schemas: dict[str, dict[str, Any]] = {}

    for raw_pattern, callback in _walk_patterns(resolver.url_patterns):
        path, path_params = _normalize_path(raw_pattern)
        if not path.startswith("/api/v1/"):
            continue
        if path.endswith(".(?P<format>[a-z0-9]+)/?") or "{format}" in path:
            continue

        parts = [p for p in path.split("/") if p and not p.startswith("{")]
        tag = parts[2] if len(parts) > 2 else "api"

        view_cls = getattr(callback, "cls", None) or getattr(callback, "view_class", None)
        serializer_cls = getattr(view_cls, "serializer_class", None) if view_cls is not None else None
        resp_schema_ref: dict[str, Any] | None = None
        req_schema_ref: dict[str, Any] | None = None
        patch_schema_ref: dict[str, Any] | None = None
        if serializer_cls is not None and isinstance(serializer_cls, type) and issubclass(serializer_cls, serializers.BaseSerializer):
            base_name = serializer_cls.__name__
            if base_name not in schemas:
                schemas[base_name] = _serializer_to_schema(serializer_cls, mode="response")
            resp_schema_ref = {"$ref": f"#/components/schemas/{base_name}"}

            req_name = f"{base_name}Request"
            if req_name not in schemas:
                schemas[req_name] = _serializer_to_schema(serializer_cls, mode="request", partial=False)
            req_schema_ref = {"$ref": f"#/components/schemas/{req_name}"}

            patch_name = f"{base_name}PatchedRequest"
            if patch_name not in schemas:
                schemas[patch_name] = _serializer_to_schema(serializer_cls, mode="request", partial=True)
            patch_schema_ref = {"$ref": f"#/components/schemas/{patch_name}"}

        path_item = paths.setdefault(path, {})
        for method in _http_methods_for_callback(callback):
            op: dict[str, Any] = {
                "tags": [tag],
                "operationId": f"{method}_{re.sub(r'[^a-zA-Z0-9]+', '_', path).strip('_')}",
                "responses": {
                    "200": {
                        "description": "Success",
                        **(
                            {"content": {"application/json": {"schema": resp_schema_ref}}}
                            if resp_schema_ref
                            else {}
                        ),
                    }
                },
            }
            if path_params:
                op["parameters"] = path_params
            if method in {"post", "put"} and req_schema_ref:
                op["requestBody"] = {
                    "required": True,
                    "content": {"application/json": {"schema": req_schema_ref}},
                }
            elif method == "patch" and patch_schema_ref:
                op["requestBody"] = {
                    "required": False,
                    "content": {"application/json": {"schema": patch_schema_ref}},
                }
            path_item[method] = op

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "QuantNest Algorithmic Trading Platform API",
            "version": "1.0.0",
            "description": "Auto-generated OpenAPI 3.1 contract for QuantNest REST endpoints.",
        },
        "paths": dict(sorted(paths.items())),
        "components": {
            "schemas": dict(sorted(schemas.items())),
        },
    }


def openapi_schema_view(request):
    """Serve OpenAPI 3.1 JSON schema in development/CI environments."""
    if not settings.DEBUG and not getattr(settings, "ENABLE_OPENAPI_SCHEMA", False):
        return JsonResponse({"detail": "Not found."}, status=404)
    return JsonResponse(build_openapi_schema())
