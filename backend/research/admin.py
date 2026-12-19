from django.contrib import admin

from .models import ResearchAction, ResearchRun, ResearchSession


@admin.register(ResearchSession)
class ResearchSessionAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "title", "created_at", "updated_at"]
    raw_id_fields = ["user"]
    search_fields = ["title", "user__username", "user__email"]


@admin.register(ResearchRun)
class ResearchRunAdmin(admin.ModelAdmin):
    list_display = ["id", "user", "session", "mode", "status", "tool_attempts", "created_at"]
    list_filter = ["mode", "status"]
    raw_id_fields = ["user", "session"]
    readonly_fields = ["created_at", "updated_at"]


@admin.register(ResearchAction)
class ResearchActionAdmin(admin.ModelAdmin):
    list_display = ["id", "run", "action_type", "status", "created_at"]
    list_filter = ["action_type", "status"]
    raw_id_fields = ["run"]
