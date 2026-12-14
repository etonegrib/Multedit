import json

import pytest
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model

from documents import room as room_mod
from documents.consumers import DocConsumer
from documents.models import Document

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]
User = get_user_model()


@pytest.fixture(autouse=True)
def clean_rooms(monkeypatch):
    monkeypatch.setattr(room_mod, "SAVE_DELAY", 0.05)
    room_mod.ROOMS.clear()
    yield
    room_mod.ROOMS.clear()


def communicator(user, doc_id):
    comm = WebsocketCommunicator(DocConsumer.as_asgi(), f"/ws/doc/{doc_id}/")
    comm.scope["user"] = user
    comm.scope["url_route"] = {"kwargs": {"doc_id": str(doc_id)}}
    return comm


async def recv(comm, kind=None):
    """Читаем сообщения, пока не встретим нужный тип."""
    while True:
        msg = json.loads(await comm.receive_from(timeout=2))
        if kind is None or msg["type"] == kind:
            return msg


@database_sync_to_async
def make_world():
    alice = User.objects.create_user("alice", password="x")
    bob = User.objects.create_user("bob", password="x")
    stranger = User.objects.create_user("eve", password="x")
    doc = Document.objects.create(title="T", owner=alice)
    doc.collaborators.add(bob)
    return alice, bob, stranger, doc


@database_sync_to_async
def stored_content(doc_id):
    return Document.objects.get(id=doc_id).content


async def test_anonymous_and_stranger_are_rejected():
    from django.contrib.auth.models import AnonymousUser
    alice, bob, stranger, doc = await make_world()
    for user in (AnonymousUser(), stranger):
        comm = communicator(user, doc.id)
        connected, _ = await comm.connect()
        assert not connected


async def test_two_users_sync_ack_and_autosave():
    alice, bob, _, doc = await make_world()
    a, b = communicator(alice, doc.id), communicator(bob, doc.id)
    assert (await a.connect())[0]
    init_a = await recv(a, "init")
    assert init_a["ops"] == [{"insert": "\n"}] and init_a["rev"] == 0
    assert (await b.connect())[0]
    init_b = await recv(b, "init")
    assert {u["name"] for u in init_b["users"]} == {"alice", "bob"}   # общий список участников

    await a.send_to(text_data=json.dumps({"type": "edit", "rev": 0, "delta": [{"insert": "Hi"}]}))
    ack = await recv(a, "ack")
    assert ack["rev"] == 1
    edit = await recv(b, "edit")
    assert edit["rev"] == 1 and edit["delta"] == [{"insert": "Hi"}]

    # автосохранение без нажатия «Сохранить»
    import asyncio
    await asyncio.sleep(0.3)
    assert json.loads(await stored_content(doc.id)) == [{"insert": "Hi\n"}]

    await a.disconnect()
    await b.disconnect()


async def test_save_on_last_disconnect():
    alice, _, _, doc = await make_world()
    a = communicator(alice, doc.id)
    await a.connect()
    await recv(a, "init")
    await a.send_to(text_data=json.dumps({"type": "edit", "rev": 0, "delta": [{"insert": "Z"}]}))
    await recv(a, "ack")
    await a.disconnect()
    assert json.loads(await stored_content(doc.id)) == [{"insert": "Z\n"}]
    assert doc.id not in room_mod.ROOMS


async def test_bad_edit_triggers_resync_and_username_is_server_side():
    alice, _, _, doc = await make_world()
    a = communicator(alice, doc.id)
    await a.connect()
    await recv(a, "init")
    await a.send_to(text_data=json.dumps({"type": "edit", "rev": 0, "delta": [{"insert": {"image": "http://evil/x.png"}}]}))
    resync = await recv(a, "init")
    assert resync["rev"] == 0
    await a.send_to(text_data=json.dumps({"type": "chat", "text": "hello", "username": "admin"}))
    chat = await recv(a, "chat")
    assert chat["username"] == "alice"        # имя из сессии, а не от клиента
    await a.disconnect()
