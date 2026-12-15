from django.contrib import admin

from .models import Document, DocumentImage, DocumentInvite


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "updated_at")
    search_fields = ("title",)
    filter_horizontal = ("collaborators",)


@admin.register(DocumentImage)
class DocumentImageAdmin(admin.ModelAdmin):
    list_display = ("image", "document", "uploaded_at")


@admin.register(DocumentInvite)
class DocumentInviteAdmin(admin.ModelAdmin):
    list_display = ("document", "created_by", "created_at", "expires_at", "used_by", "used_at")
    readonly_fields = ("token",)
