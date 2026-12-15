import re
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header, url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from PIL import Image

from . import room as room_mod
from .delta import Delta
from .docx_export import delta_to_docx
from .models import INVITE_LIFETIME_DAYS, Document, DocumentImage, DocumentInvite

MAX_UPLOAD_SIZE = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
ALLOWED_FORMATS = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp"}
INVITE_LIMIT = 20          # активных ссылок на документ


def _accessible_doc(request, doc_id):
    doc = get_object_or_404(Document, id=doc_id)
    if not doc.user_can_access(request.user):
        raise Http404()          # не раскрываем, что документ существует
    return doc


def _safe_next(request):
    """Адрес возврата после входа/регистрации (только на наш сайт)."""
    url = request.POST.get("next") or request.GET.get("next") or ""
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return ""


def signup(request):
    next_url = _safe_next(request)
    if request.user.is_authenticated:
        return redirect(next_url or "index")
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect(next_url or "index")
    return render(request, "registration/signup.html", {"form": form, "next": next_url})


@login_required
def index(request):
    docs = (
        Document.objects
        .filter(Q(owner=request.user) | Q(collaborators=request.user) | Q(owner__isnull=True))
        .select_related("owner")
        .distinct()
        .order_by("-updated_at")
    )
    return render(request, "documents/index.html", {"docs": docs})


@login_required
def create_doc(request):
    if request.method == "POST":
        title = (request.POST.get("title") or "").strip()[:200] or "Без названия"
        doc = Document.objects.create(title=title, owner=request.user)
        return redirect("doc_view", doc_id=doc.id)
    return render(request, "documents/create.html")


@login_required
def doc_view(request, doc_id):
    doc = _accessible_doc(request, doc_id)
    doc_data = {"id": doc.id, "title": doc.title, "username": request.user.get_username()}
    return render(request, "documents/editor.html", {"doc": doc, "doc_data": doc_data})


def _active_invites(doc):
    return doc.invites.filter(used_at__isnull=True, expires_at__gt=timezone.now())


@login_required
def share_doc(request, doc_id):
    doc = _accessible_doc(request, doc_id)
    if doc.owner_id != request.user.pk:
        raise Http404()
    User = get_user_model()
    if request.method == "POST":
        action = request.POST.get("action", "add")
        if action == "invite":
            if _active_invites(doc).count() >= INVITE_LIMIT:
                messages.error(request, "Слишком много активных ссылок. Отзовите ненужные.")
            else:
                DocumentInvite.objects.create(document=doc, created_by=request.user)
                messages.success(request, "Ссылка создана.")
        elif action == "revoke_invite":
            invite_id = request.POST.get("invite_id", "")
            if invite_id.isdigit():
                doc.invites.filter(pk=int(invite_id), used_at__isnull=True).delete()
                messages.success(request, "Ссылка отозвана.")
        else:
            username = (request.POST.get("username") or "").strip()
            target = User.objects.filter(username=username).first()
            if target is None:
                messages.error(request, "Пользователь не найден.")
            elif target.pk == request.user.pk:
                messages.error(request, "Вы уже владелец документа.")
            elif action == "remove":
                doc.collaborators.remove(target)
                messages.success(request, f"{target.username} больше не имеет доступа.")
            else:
                doc.collaborators.add(target)
                messages.success(request, f"{target.username} добавлен в соавторы.")
        return redirect("share_doc", doc_id=doc.id)

    invites = [
        {
            "id": inv.id,
            "url": request.build_absolute_uri(reverse("accept_invite", args=[inv.token])),
            "expires_at": inv.expires_at,
        }
        for inv in _active_invites(doc).order_by("-created_at")
    ]
    return render(request, "documents/share.html", {
        "doc": doc,
        "collaborators": doc.collaborators.all(),
        "invites": invites,
        "invite_days": INVITE_LIFETIME_DAYS,
    })


def accept_invite(request, token):
    """GET только показывает приглашение (ссылку могут «открыть» боты мессенджеров),
    а присоединение происходит по POST."""
    invite = DocumentInvite.objects.select_related("document", "created_by").filter(token=token).first()
    if invite is None or not invite.is_valid():
        return render(request, "documents/invite_invalid.html", status=404)
    doc = invite.document
    user = request.user

    if user.is_authenticated and doc.user_can_access(user):
        return redirect("doc_view", doc_id=doc.id)     # доступ уже есть, ссылку не тратим

    if request.method == "POST":
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        with transaction.atomic():
            # условный UPDATE атомарен: двое не смогут использовать одну ссылку
            now = timezone.now()
            claimed = DocumentInvite.objects.filter(
                pk=invite.pk, used_at__isnull=True, expires_at__gt=now,
            ).update(used_at=now, used_by=user)
            if claimed:
                doc.collaborators.add(user)
        if not claimed:
            return render(request, "documents/invite_invalid.html", status=404)
        return redirect("doc_view", doc_id=doc.id)

    return render(request, "documents/invite.html", {"invite": invite, "doc": doc, "next": request.path})


@login_required
@require_POST
def upload_image(request, doc_id):
    doc = _accessible_doc(request, doc_id)
    f = request.FILES.get("image")
    if f is None:
        return JsonResponse({"error": "No image provided"}, status=400)
    if f.size > MAX_UPLOAD_SIZE:
        return JsonResponse({"error": "Image is too large (max 5 MB)"}, status=413)
    try:
        with Image.open(f) as img:
            fmt = img.format
            width, height = img.size
            img.verify()
    except Exception:
        return JsonResponse({"error": "Not a valid image"}, status=400)
    if fmt not in ALLOWED_FORMATS:
        return JsonResponse({"error": "Unsupported image format"}, status=400)
    if width * height > MAX_IMAGE_PIXELS:
        return JsonResponse({"error": "Image dimensions are too large"}, status=400)
    f.seek(0)
    record = DocumentImage(document=doc)
    # имя генерируем сами: имя файла от клиента не используется
    record.image.save(f"{uuid.uuid4().hex}.{ALLOWED_FORMATS[fmt]}", f, save=True)
    return JsonResponse({"url": record.image.url})


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@login_required
def export_docx(request, doc_id):
    doc = _accessible_doc(request, doc_id)
    # если документ сейчас открыт, берём живую версию (в БД она может отставать на пару секунд)
    live = room_mod.ROOMS.get(doc.id)
    delta = live.doc if live is not None else Delta.from_stored(doc.content)
    data = delta_to_docx(delta, settings.MEDIA_ROOT, settings.MEDIA_URL, doc.title)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", doc.title).strip()[:100] or "document"
    response = HttpResponse(data, content_type=DOCX_MIME)
    response["Content-Disposition"] = content_disposition_header(True, f"{name}.docx")
    return response
