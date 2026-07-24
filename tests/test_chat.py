from datetime import timedelta

import pytest

from app import Conversation, ConversationMember, Message, User, create_app, db, utcnow


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-only-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def add_user(username):
    user = User(username=username)
    user.set_password("SecurePass123")
    db.session.add(user)
    db.session.commit()
    return user


def login(client, username):
    return client.post("/login", data={"username": username, "password": "SecurePass123"})


def test_start_conversation_is_idempotent(app, client):
    with app.app_context():
        alice = add_user("alice")
        bob = add_user("bob")
        bob_id = bob.id
    login(client, "alice")
    assert client.post(f"/conversation/start/{bob_id}").status_code == 302
    assert client.post(f"/conversation/start/{bob_id}").status_code == 302
    with app.app_context():
        assert Conversation.query.count() == 1
        assert ConversationMember.query.count() == 2


def test_non_member_cannot_read_conversation(app, client):
    with app.app_context():
        alice = add_user("alice")
        bob = add_user("bob")
        add_user("mallory")
        pair = sorted([alice.id, bob.id])
        conversation = Conversation(direct_key=f"{pair[0]}:{pair[1]}")
        db.session.add(conversation)
        db.session.flush()
        db.session.add_all([
            ConversationMember(conversation_id=conversation.id, user_id=alice.id),
            ConversationMember(conversation_id=conversation.id, user_id=bob.id),
        ])
        db.session.commit()
        conversation_id = conversation.id
    login(client, "mallory")
    assert client.get(f"/conversation/{conversation_id}").status_code == 403


def test_global_message_uses_authenticated_identity(app, client):
    with app.app_context():
        add_user("alice")
    login(client, "alice")
    from app import socketio
    socket_client = socketio.test_client(app, flask_test_client=client)
    assert socket_client.is_connected()
    socket_client.emit("send_message", {"username": "admin", "message": "hello"})
    with app.app_context():
        saved = Message.query.one()
        assert saved.sender.username == "alice"
        assert saved.body == "hello"


def test_chat_pages_use_external_script_not_inline_handlers(app, client):
    with app.app_context():
        add_user("alice")
    login(client, "alice")
    response = client.get("/dashboard")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'src="/static/js/chat.js"' in html
    assert "onclick=" not in html
    assert "socket.emit(" not in html
    script = client.get("/static/js/chat.js")
    assert script.status_code == 200
    assert "send_message" in script.get_data(as_text=True)
    assert "scrollToLatest" in script.get_data(as_text=True)
    assert "Intl.DateTimeFormat" in script.get_data(as_text=True)
    assert "chat-date-separator" in script.get_data(as_text=True)
    assert "timeLabel" in script.get_data(as_text=True)


def test_dashboard_loads_recent_global_messages_in_time_order(app, client):
    with app.app_context():
        alice = add_user("alice")
        first_time = utcnow()
        db.session.add_all([
            Message(sender_id=alice.id, body="첫 번째", created_at=first_time),
            Message(sender_id=alice.id, body="두 번째", created_at=first_time + timedelta(seconds=1)),
        ])
        db.session.commit()
    login(client, "alice")
    html = client.get("/dashboard").get_data(as_text=True)
    assert html.index("첫 번째") < html.index("두 번째")
    assert 'class="chat-message" data-timestamp="' in html
