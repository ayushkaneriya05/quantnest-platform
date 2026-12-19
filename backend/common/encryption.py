"""Credential encryption shared by broker and market-data models."""
import base64
import hashlib
import json
from functools import lru_cache

from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models


@lru_cache(maxsize=8)
def _build_cipher(key_tuple: tuple[str, ...]) -> MultiFernet:
    return MultiFernet([Fernet(key.encode("utf-8")) for key in key_tuple])


def cipher() -> MultiFernet:
    keys = tuple(settings.CREDENTIAL_ENCRYPTION_KEYS or ())
    if not keys:
        if settings.QUANTNEST_DEPLOYMENT_MODE != "development":
            raise ImproperlyConfigured(
                "Configure separate credential encryption keys before storing broker/source credentials"
            )
        derived = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()).decode("ascii")
        keys = (derived,)
    return _build_cipher(keys)


class EncryptedTextField(models.TextField):
    """Encrypt on storage; keep this path stable for historical migrations."""

    def from_db_value(self, value, expression, connection):
        return cipher().decrypt(value.encode("utf-8")).decode("utf-8") if value else value

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return cipher().encrypt(value.encode("utf-8")).decode("utf-8") if value else value


class EncryptedJSONField(models.TextField):
    """Encrypt arbitrary provider/broker configuration dicts transparently at rest."""

    def from_db_value(self, value, expression, connection):
        if not value:
            return {}
        raw = cipher().decrypt(value.encode("utf-8")).decode("utf-8")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}

    def to_python(self, value):
        if value is None or value == "":
            return {}
        if isinstance(value, dict):
            return value
        return json.loads(value)

    def get_prep_value(self, value):
        if value is None:
            value = {}
        serialized = json.dumps(value, sort_keys=True, separators=(",", ":"))
        return cipher().encrypt(serialized.encode("utf-8")).decode("utf-8")
