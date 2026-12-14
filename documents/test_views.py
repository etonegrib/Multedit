import io

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from documents.models import Document

pytestmark = pytest.mark.django_db
User = get_user_model()


def png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def alice():
    return User.objects.create_user("alice", password="pw-alice-123")


@pytest.fixture
def bob():
    return User.objects.create_user("bob", password="pw-bob-123")


@pytest.fixture
def doc(alice):
    return Document.objects.create(title="Тест", owner=alice)


def login(user, password):
    c = Client()
    assert c.login(username=user.username, password=password)
    return c


def test_anonymous_is_redirected_to_login(doc):
    c = Client()
    for url in (reverse("index"), reverse("doc_view", args=[doc.id]), reverse("create_doc")):
        r = c.get(url)
        assert r.status_code == 302 and "/accounts/login/" in r["Location"]


def test_signup_creates_user_and_logs_in():
    c = Client()
    r = c.post(reverse("signup"), {"username": "carol", "password1": "Str0ng-pass-42", "password2": "Str0ng-pass-42"})
    assert r.status_code == 302
    assert c.get(reverse("index")).status_code == 200


def test_owner_can_open_document_and_title_is_json_escaped(alice):
    doc = Document.objects.create(title='"</script><script>alert(1)</script>', owner=alice)
    r = login(alice, "pw-alice-123").get(reverse("doc_view", args=[doc.id]))
    assert r.status_code == 200
    body = r.content.decode()
    assert "<script>alert(1)</script>" not in body
    assert 'id="doc-data"' in body


def test_other_user_gets_404_until_shared(doc, bob):
    c = login(bob, "pw-bob-123")
    assert c.get(reverse("doc_view", args=[doc.id])).status_code == 404
    doc.collaborators.add(bob)
    assert c.get(reverse("doc_view", args=[doc.id])).status_code == 200


def test_only_owner_can_share(doc, alice, bob):
    doc.collaborators.add(bob)
    assert login(bob, "pw-bob-123").get(reverse("share_doc", args=[doc.id])).status_code == 404
    c = login(alice, "pw-alice-123")
    carol = User.objects.create_user("carol", password="pw-carol-123")
    c.post(reverse("share_doc", args=[doc.id]), {"username": "carol", "action": "add"})
    assert doc.collaborators.filter(pk=carol.pk).exists()
    c.post(reverse("share_doc", args=[doc.id]), {"username": "carol", "action": "remove"})
    assert not doc.collaborators.filter(pk=carol.pk).exists()


def test_legacy_documents_without_owner_are_visible(bob):
    legacy = Document.objects.create(title="Старый")
    assert login(bob, "pw-bob-123").get(reverse("doc_view", args=[legacy.id])).status_code == 200


def test_upload_requires_csrf_token(doc, alice):
    c = Client(enforce_csrf_checks=True)
    c.login(username="alice", password="pw-alice-123")
    img = SimpleUploadedFile("a.png", png_bytes(), content_type="image/png")
    assert c.post(reverse("upload_image", args=[doc.id]), {"image": img}).status_code == 403


def test_upload_valid_image(doc, alice):
    c = login(alice, "pw-alice-123")
    img = SimpleUploadedFile("evil name.php.png", png_bytes(), content_type="image/png")
    r = c.post(reverse("upload_image", args=[doc.id]), {"image": img})
    assert r.status_code == 200
    url = r.json()["url"]
    assert url.startswith("/media/doc_images/") and url.endswith(".png")
    assert "evil" not in url          # имя файла от клиента не используется


@pytest.mark.parametrize("payload,name", [
    (b"<script>alert(1)</script>", "x.png"),
    (b"<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>", "x.svg"),
    (b"GIF", "x.gif"),
])
def test_upload_rejects_non_images(doc, alice, payload, name):
    c = login(alice, "pw-alice-123")
    r = c.post(reverse("upload_image", args=[doc.id]), {"image": SimpleUploadedFile(name, payload)})
    assert r.status_code == 400


def test_upload_rejects_too_large(doc, alice, monkeypatch):
    monkeypatch.setattr("documents.views.MAX_UPLOAD_SIZE", 10)
    c = login(alice, "pw-alice-123")
    r = c.post(reverse("upload_image", args=[doc.id]), {"image": SimpleUploadedFile("a.png", png_bytes())})
    assert r.status_code == 413


def test_upload_forbidden_for_stranger(doc, bob):
    c = login(bob, "pw-bob-123")
    r = c.post(reverse("upload_image", args=[doc.id]), {"image": SimpleUploadedFile("a.png", png_bytes())})
    assert r.status_code == 404
