# backend/marketdata/admin.py
from django.contrib import admin

from .models import Candle, MarketDataCredential, MarketDataToken


@admin.register(MarketDataToken)
class MarketDataTokenAdmin(admin.ModelAdmin):
    list_display = ("id", "is_active", "expires_at", "updated_at")
    # Never render decrypted market-data access_token in Django Admin HTML forms.
    fields = ("id", "is_active", "expires_at", "created_at", "updated_at")
    readonly_fields = ("id", "expires_at", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(MarketDataCredential)
class MarketDataCredentialAdmin(admin.ModelAdmin):
    list_display = ("id", "provider", "account_key", "is_active", "priority", "expires_at", "updated_at")
    list_filter = ("provider", "is_active")
    # Never render decrypted access_token, refresh_token, or config secrets in Django Admin.
    fields = ("provider", "account_key", "is_active", "priority", "expires_at", "created_at", "updated_at")
    readonly_fields = ("provider", "account_key", "expires_at", "created_at", "updated_at")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Candle)
class CandleAdmin(admin.ModelAdmin):
    """Inspect acquired data; writes belong to history ingestion and its coverage."""
    list_display = ("symbol", "timeframe", "time", "open", "high", "low", "close", "volume")
    list_filter = ("timeframe",)
    search_fields = ("symbol",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
