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


def test_export_docx_requires_access_and_returns_docx(doc, alice, bob):
    import io
    import docx as docx_lib
    from documents.delta import Delta
    import json
    Document.objects.filter(pk=doc.pk).update(content=json.dumps([{"insert": "Привет\n"}]))

    assert login(bob, "pw-bob-123").get(reverse("export_docx", args=[doc.id])).status_code == 404
    assert Client().get(reverse("export_docx", args=[doc.id])).status_code == 302

    r = login(alice, "pw-alice-123").get(reverse("export_docx", args=[doc.id]))
    assert r.status_code == 200
    assert r["Content-Type"].endswith("wordprocessingml.document")
    assert ".docx" in r["Content-Disposition"]
    assert docx_lib.Document(io.BytesIO(r.content)).paragraphs[0].text == "Привет"


# ------------------------------------------------------------ ссылки-приглашения
from datetime import timedelta  # noqa: E402
from django.utils import timezone  # noqa: E402
from documents.models import DocumentInvite  # noqa: E402


def make_invite(doc, owner):
    return DocumentInvite.objects.create(document=doc, created_by=owner)


def test_owner_creates_and_revokes_invite(doc, alice):
    c = login(alice, "pw-alice-123")
    c.post(reverse("share_doc", args=[doc.id]), {"action": "invite"})
    invite = DocumentInvite.objects.get(document=doc)
    page = c.get(reverse("share_doc", args=[doc.id])).content.decode()
    assert reverse("accept_invite", args=[invite.token]) in page
    c.post(reverse("share_doc", args=[doc.id]), {"action": "revoke_invite", "invite_id": invite.id})
    assert not DocumentInvite.objects.filter(document=doc).exists()


def test_only_owner_can_create_invites(doc, bob):
    doc.collaborators.add(bob)
    c = login(bob, "pw-bob-123")
    assert c.post(reverse("share_doc", args=[doc.id]), {"action": "invite"}).status_code == 404
    assert not DocumentInvite.objects.exists()


def test_invite_page_for_anonymous_offers_login_and_signup_with_next(doc, alice):
    inv = make_invite(doc, alice)
    url = reverse("accept_invite", args=[inv.token])
    r = Client().get(url)
    body = r.content.decode()
    assert r.status_code == 200
    assert "?next=" in body and url in body
    inv.refresh_from_db()
    assert inv.used_at is None            # простой просмотр ссылку не тратит


def test_accepting_invite_adds_collaborator_once(doc, alice, bob):
    inv = make_invite(doc, alice)
    url = reverse("accept_invite", args=[inv.token])
    c = login(bob, "pw-bob-123")
    assert c.get(url).status_code == 200
    assert not doc.collaborators.filter(pk=bob.pk).exists()      # GET ничего не меняет
    r = c.post(url)
    assert r.status_code == 302 and r["Location"] == reverse("doc_view", args=[doc.id])
    assert doc.collaborators.filter(pk=bob.pk).exists()
    inv.refresh_from_db()
    assert inv.used_by_id == bob.pk and inv.used_at is not None

    carol = User.objects.create_user("carol", password="pw-carol-123")
    c2 = login(carol, "pw-carol-123")
    assert c2.post(url).status_code == 404                       # ссылка одноразовая
    assert not doc.collaborators.filter(pk=carol.pk).exists()


def test_expired_invite_is_rejected(doc, alice, bob):
    inv = make_invite(doc, alice)
    DocumentInvite.objects.filter(pk=inv.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
    c = login(bob, "pw-bob-123")
    url = reverse("accept_invite", args=[inv.token])
    assert c.get(url).status_code == 404
    assert c.post(url).status_code == 404
    assert not doc.collaborators.filter(pk=bob.pk).exists()


def test_unknown_token_gives_404():
    assert Client().get(reverse("accept_invite", args=["nope"])).status_code == 404


def test_owner_or_existing_collaborator_does_not_burn_invite(doc, alice, bob):
    doc.collaborators.add(bob)
    inv = make_invite(doc, alice)
    url = reverse("accept_invite", args=[inv.token])
    for user, pw in ((alice, "pw-alice-123"), (bob, "pw-bob-123")):
        r = login(user, pw).post(url)
        assert r.status_code == 302
    inv.refresh_from_db()
    assert inv.used_at is None


def test_signup_honours_next_and_ignores_foreign_redirects():
    c = Client()
    r = c.post(reverse("signup"), {
        "username": "dave", "password1": "Str0ng-pass-42", "password2": "Str0ng-pass-42",
        "next": "/invite/abc/",
    })
    assert r["Location"] == "/invite/abc/"
    c2 = Client()
    r = c2.post(reverse("signup"), {
        "username": "erin", "password1": "Str0ng-pass-42", "password2": "Str0ng-pass-42",
        "next": "https://evil.example/",
    })
    assert r["Location"] == reverse("index")
