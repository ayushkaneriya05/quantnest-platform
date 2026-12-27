import hashlib
from io import BytesIO
from pathlib import PurePath
from typing import cast

from allauth.account.models import EmailAddress
from dj_rest_auth.registration.serializers import RegisterSerializer
from dj_rest_auth.serializers import PasswordResetSerializer
from django.conf import settings
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.urls import reverse
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework import serializers
from rest_framework.validators import UniqueValidator
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import User
from .tokens import CustomRefreshToken

_AVATAR_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}
_MAX_AVATAR_BYTES = 2 * 1024 * 1024
_MAX_AVATAR_DIM = 1024


class PrivateAvatarField(serializers.ImageField):
    def to_representation(self, value):
        if not value:
            return None
        # Authenticated cookie endpoint; version tag is a non-secret cache buster.
        digest = hashlib.sha256(value.name.encode("utf-8")).hexdigest()[:12]
        return f"{reverse('avatar-content')}?v={digest}"


class CustomPasswordResetSerializer(PasswordResetSerializer):
    """Build password reset URLs directly against FRONTEND_URL without dummy URL views."""

    def get_email_options(self):
        frontend = settings.FRONTEND_URL.rstrip("/")

        def _url_generator(request, user, temp_key):
            from django.utils.encoding import force_bytes
            from django.utils.http import urlsafe_base64_encode

            uid = urlsafe_base64_encode(force_bytes(user.pk))
            return f"{frontend}/password-reset/confirm/{uid}/{temp_key}/"

        return {"url_generator": _url_generator}


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    token_class = CustomRefreshToken


class CustomRegisterSerializer(RegisterSerializer):
    first_name = serializers.CharField(required=True, max_length=30)
    last_name = serializers.CharField(required=True, max_length=30)

    def get_cleaned_data(self):
        data = super().get_cleaned_data()
        validated = cast(dict, self.validated_data)
        data["first_name"] = validated.get("first_name", "")
        data["last_name"] = validated.get("last_name", "")
        return data


class UserProfileSerializer(serializers.ModelSerializer):
    """Serializer for viewing and updating the user's profile."""

    is_email_verified = serializers.SerializerMethodField()
    avatar = PrivateAvatarField(required=False, allow_null=True)
    workspace_plan = serializers.SerializerMethodField()

    def get_workspace_plan(self, obj):
        from commercial.usage import get_account_policy
        plan = get_account_policy(obj)["plan"]
        return {"code": plan["code"], "name": plan["name"]}

    def validate_avatar(self, value):
        if not value:
            return value
        if value.size > _MAX_AVATAR_BYTES:
            raise serializers.ValidationError("Upload a PNG, JPEG or WebP image no larger than 2 MiB.")
        try:
            raw = value.read()
            with Image.open(BytesIO(raw)) as probe:
                fmt = (probe.format or "").upper()
                if fmt not in _AVATAR_FORMATS:
                    raise serializers.ValidationError("Upload a valid PNG, JPEG or WebP image.")
                probe.verify()
            with Image.open(BytesIO(raw)) as img:
                img = ImageOps.exif_transpose(img)
                img.thumbnail((_MAX_AVATAR_DIM, _MAX_AVATAR_DIM))
                if fmt == "JPEG" and img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                # Re-encode cleanly to strip all EXIF/GPS metadata and neutralize polyglots.
                clean = BytesIO()
                save_kwargs = {"quality": 88, "optimize": True} if fmt in ("JPEG", "WEBP") else {"optimize": True}
                img.save(clean, format=fmt, **save_kwargs)
        except serializers.ValidationError:
            raise
        except (UnidentifiedImageError, OSError, ValueError):
            raise serializers.ValidationError("Upload a valid PNG, JPEG or WebP image.") from None
        clean_bytes = clean.getvalue()
        if len(clean_bytes) > _MAX_AVATAR_BYTES:
            raise serializers.ValidationError("Upload a PNG, JPEG or WebP image no larger than 2 MiB.")
        ext, mime = _AVATAR_FORMATS[fmt]
        stem = PurePath(value.name).stem[:40] or "avatar"
        clean.seek(0)
        return InMemoryUploadedFile(
            file=clean,
            field_name="avatar",
            name=f"{stem}.{ext}",
            content_type=mime,
            size=len(clean_bytes),
            charset=None,
        )

    def get_is_email_verified(self, obj):
        email_obj = EmailAddress.objects.filter(user=obj, email=obj.email).first()
        return email_obj.verified if email_obj else False

    has_usable_password = serializers.SerializerMethodField()

    def get_has_usable_password(self, obj):
        return bool(obj.has_usable_password())

    username = serializers.CharField(
        min_length=3,
        required=False,
        allow_blank=True,
        allow_null=True,
        validators=[
            UniqueValidator(
                queryset=User.objects.all(),
                message="This username is already taken.",
            )
        ],
    )

    def validate_username(self, value):
        if value is None or value.strip() == "":
            return None
        return value.strip()
    first_name = serializers.CharField(required=False, allow_blank=True, max_length=30)
    last_name = serializers.CharField(required=False, allow_blank=True, max_length=30)

    class Meta:
        model = User
        fields = (
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "bio",
            "avatar",
            "is_2fa_enabled",
            "is_email_verified",
            "has_usable_password",
            "date_joined",
            "workspace_plan",
            "is_staff",
        )
        read_only_fields = ("id", "email", "is_2fa_enabled", "has_usable_password", "date_joined", "workspace_plan", "is_staff")

    def validate_bio(self, value):
        if value and len(value.strip()) < 10:
            raise serializers.ValidationError(
                "Bio must be at least 10 characters long."
            )
        return value
