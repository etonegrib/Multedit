from django.contrib import admin

from .models import Document, DocumentImage


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "updated_at")
    search_fields = ("title",)
    filter_horizontal = ("collaborators",)


@admin.register(DocumentImage)
class DocumentImageAdmin(admin.ModelAdmin):
    list_display = ("image", "document", "uploaded_at")
