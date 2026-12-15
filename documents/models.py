import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

INVITE_LIFETIME_DAYS = 7


def generate_invite_token():
    return secrets.token_urlsafe(32)


def default_invite_expiry():
    return timezone.now() + timedelta(days=INVITE_LIFETIME_DAYS)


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


class DocumentInvite(models.Model):
    """Одноразовая ссылка-приглашение: по ней человек становится соавтором документа."""
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="invites")
    token = models.CharField(max_length=64, unique=True, default=generate_invite_token, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=default_invite_expiry)
    used_at = models.DateTimeField(null=True, blank=True)
    used_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )

    def is_valid(self):
        return self.used_at is None and self.expires_at > timezone.now()
