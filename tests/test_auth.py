import pytest

from app import User, create_app, db


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-only-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def test_register_hashes_password_and_creates_wallet(app, client):
    response = client.post("/register", data={"username": "alice_1", "password": "SecurePass123"})
    assert response.status_code == 302
    with app.app_context():
        user = User.query.filter_by(username="alice_1").one()
        assert user.password_hash != "SecurePass123"
        assert user.check_password("SecurePass123")
        assert user.wallet is not None
        assert user.wallet.balance == 100000


@pytest.mark.parametrize("username,password", [
    ("ab", "SecurePass123"),
    ("bad name", "SecurePass123"),
    ("alice", "short1"),
    ("alice", "onlylettersxx"),
])
def test_register_rejects_invalid_credentials(client, username, password):
    response = client.post("/register", data={"username": username, "password": password})
    assert response.status_code == 400


def test_login_and_post_logout(client):
    client.post("/register", data={"username": "alice", "password": "SecurePass123"})
    response = client.post("/login", data={"username": "alice", "password": "SecurePass123"})
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/dashboard")
    dashboard = client.get("/dashboard").get_data(as_text=True)
    assert 'href="/profile"' in dashboard
    assert 'href="/messages"' in dashboard
    assert 'href="/wallet"' in dashboard
    response = client.post("/logout")
    assert response.status_code == 302


def test_get_logout_is_not_allowed(client):
    assert client.get("/logout").status_code == 405


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_register_with_real_csrf_enabled(tmp_path):
    csrf_app = create_app({
        "TESTING": True,
        "SECRET_KEY": "csrf-test-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'csrf.db'}",
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        "RATELIMIT_ENABLED": False,
    })
    csrf_client = csrf_app.test_client()
    page = csrf_client.get("/register")
    html = page.get_data(as_text=True)
    marker = 'name="csrf_token" value="'
    token = html.split(marker, 1)[1].split('"', 1)[0]
    response = csrf_client.post("/register", data={
        "csrf_token": token,
        "username": "csrf_user",
        "password": "SecurePass123",
    })
    assert response.status_code == 302
