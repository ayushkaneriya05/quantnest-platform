import hashlib
import hmac
import secrets
import uuid
from typing import Any

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import MinLengthValidator
from django.db import models

_BACKUP_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 32 unambiguous chars (5 bits/char)
_BACKUP_CODE_LENGTH = 16  # 80 bits of entropy, formatted XXXX-XXXX-XXXX-XXXX


class User(AbstractUser):
    id: int
    totpdevice_set: "models.Manager[Any]"
    first_name = models.CharField(max_length=30, blank=True)
    last_name = models.CharField(max_length=30, blank=True)
    email = models.EmailField(unique=True)
    username = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        unique=True,
    )
    bio = models.TextField(
        blank=True,
        max_length=500,
        validators=[MinLengthValidator(10, "Bio must be at least 10 characters long.")],
    )
    avatar = models.ImageField(upload_to="avatars/", blank=True, null=True)
    is_2fa_enabled = models.BooleanField(default=False)
    REQUIRED_FIELDS = ["email"]

    def clean(self):
        super().clean()
        if self.bio and len(self.bio.strip()) < 10:
            raise ValidationError({"bio": "Bio must be at least 10 characters long."})

    def __str__(self):
        return self.username or self.email


class BackupCode(models.Model):
    """One-time-use backup codes for 2FA recovery."""
    id: int
    user_id: int

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="backup_codes")
    code_hash = models.CharField(max_length=128)
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        status = "used" if self.is_used else "active"
        return f"BackupCode({self.user.username}, {status})"

    @staticmethod
    def _hash_code(user_id: int, normalized: str) -> str:
        """Keyed HMAC-SHA256 bound to SECRET_KEY and user_id (resistant to offline DB-dump cracking)."""
        key = settings.SECRET_KEY.encode("utf-8")
        message = f"quantnest:backup-code:v2:{user_id}:{normalized}".encode("utf-8")
        return hmac.new(key, message, hashlib.sha256).hexdigest()

    @staticmethod
    def generate_codes(count: int = 10, *, user_id: int) -> list[tuple[str, str]]:
        """Generate high-entropy backup codes. Returns list of (formatted_code, code_hash)."""
        codes: list[tuple[str, str]] = []
        for _ in range(count):
            raw = "".join(secrets.choice(_BACKUP_CODE_ALPHABET) for _ in range(_BACKUP_CODE_LENGTH))
            formatted = "-".join(raw[i : i + 4] for i in range(0, _BACKUP_CODE_LENGTH, 4))
            codes.append((formatted, BackupCode._hash_code(user_id, raw)))
        return codes

    @staticmethod
    def verify_code(user, raw_code: str) -> bool:
        """Verify a backup code atomically. Returns True if valid and marks it as used."""
        from django.utils import timezone

        if not isinstance(raw_code, str):
            return False
        normalized = raw_code.upper().replace("-", "").replace(" ", "").strip()
        if len(normalized) != _BACKUP_CODE_LENGTH or any(ch not in _BACKUP_CODE_ALPHABET for ch in normalized):
            return False
        code_hash = BackupCode._hash_code(user.pk, normalized)
        updated = BackupCode.objects.filter(
            user=user, code_hash=code_hash, is_used=False
        ).update(is_used=True, used_at=timezone.now())
        return bool(updated)


class UserSession(models.Model):
    """Tracks active JWT sessions for a user with metadata."""
    id: int
    user_id: int

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sessions")
    session_id = models.UUIDField(unique=True, help_text="Constant Session Identifier", default=uuid.uuid4)
    device_id = models.UUIDField(default=uuid.uuid4, editable=False)
    refresh_jti = models.CharField(max_length=255, editable=False)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(null=True, blank=True)
    device_type = models.CharField(max_length=50, default="Unknown")
    browser = models.CharField(max_length=50, default="Unknown")
    os = models.CharField(max_length=50, default="Unknown")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    last_activity = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_activity"]
        constraints = [
            models.UniqueConstraint(fields=["user", "device_id"], name="unique_user_browser_session"),
        ]

    def __str__(self):
        return f"Session({self.user.username}, {self.ip_address})"
