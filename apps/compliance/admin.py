from django.contrib import admin

from apps.compliance.models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "chain_key",
        "seq",
        "action",
        "actor_type",
        "actor_id",
        "target_type",
    )
    list_filter = ("action", "actor_type")
    search_fields = ("action", "target_id", "actor_id")

    def has_add_permission(self, request):  # type: ignore[no-untyped-def]
        return False

    def has_change_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False

    def has_delete_permission(self, request, obj=None):  # type: ignore[no-untyped-def]
        return False
