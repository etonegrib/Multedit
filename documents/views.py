import re
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST
from PIL import Image

from . import room as room_mod
from .delta import Delta
from .docx_export import delta_to_docx
from .models import Document, DocumentImage

MAX_UPLOAD_SIZE = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
ALLOWED_FORMATS = {"JPEG": "jpg", "PNG": "png", "GIF": "gif", "WEBP": "webp"}


def _accessible_doc(request, doc_id):
    doc = get_object_or_404(Document, id=doc_id)
    if not doc.user_can_access(request.user):
        raise Http404()          # не раскрываем, что документ существует
    return doc


def signup(request):
    if request.user.is_authenticated:
        return redirect("index")
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("index")
    return render(request, "registration/signup.html", {"form": form})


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


@login_required
def share_doc(request, doc_id):
    doc = _accessible_doc(request, doc_id)
    if doc.owner_id != request.user.pk:
        raise Http404()
    User = get_user_model()
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        action = request.POST.get("action", "add")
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
    return render(request, "documents/share.html", {"doc": doc, "collaborators": doc.collaborators.all()})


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
