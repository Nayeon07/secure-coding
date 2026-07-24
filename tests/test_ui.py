import pytest

from app import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-only-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
        "WTF_CSRF_ENABLED": False,
        "RATELIMIT_ENABLED": False,
    })
    return app.test_client()


def test_not_found_uses_branded_error_page(client):
    response = client.get("/page-that-does-not-exist")
    body = response.get_data(as_text=True)
    assert response.status_code == 404
    assert "페이지를 찾을 수 없습니다" in body
    assert "error-card" in body


def test_pages_do_not_use_inline_style_or_inline_event_handlers(client):
    for path in ("/", "/login", "/register", "/page-that-does-not-exist"):
        body = client.get(path).get_data(as_text=True)
        assert "style=" not in body
        assert "onclick=" not in body
