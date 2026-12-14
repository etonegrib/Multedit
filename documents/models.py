from django.conf import settings
from django.db import models


class Document(models.Model):
    title = models.CharField(max_length=200, default="Без названия")
    content = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="owned_documents",
    )
    collaborators = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="shared_documents",
    )

    def __str__(self):
        return self.title

    def user_can_access(self, user):
        """Документы без владельца (созданные до авторизации) открыты всем вошедшим."""
        if not user.is_authenticated:
            return False
        if self.owner_id is None or self.owner_id == user.pk:
            return True
        return self.collaborators.filter(pk=user.pk).exists()


class DocumentImage(models.Model):
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to="doc_images/")
    uploaded_at = models.DateTimeField(auto_now_add=True)
