"""Authenticated avatar delivery with Pillow-verified MIME types (no URL tokens)."""
from io import BytesIO
from pathlib import PurePath

from django.http import HttpResponse
from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

_SAFE_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
}


class AvatarView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if not user.avatar:
            raise NotFound("No avatar is set for this account.")
        try:
            with user.avatar.open("rb") as image:
                content = image.read()
            with Image.open(BytesIO(content)) as parsed:
                content_type = _SAFE_MIME.get((parsed.format or "").upper())
        except (FileNotFoundError, OSError, UnidentifiedImageError):
            raise NotFound("This avatar image is unavailable.") from None
        if not content_type:
            raise NotFound("This avatar image is unavailable.")
        filename = PurePath(user.avatar.name).name.replace('"', "").replace("\r", "").replace("\n", "")
        response = HttpResponse(content, content_type=content_type)
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        response["Content-Length"] = len(content)
        response["Cache-Control"] = "private, max-age=300"
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return response
