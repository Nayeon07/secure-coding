from io import BytesIO

import pytest
from PIL import Image

from app import Product, User, create_app, db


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


def image_file():
    stream = BytesIO()
    Image.new("RGB", (32, 32), "blue").save(stream, "PNG")
    stream.seek(0)
    return stream


def register_and_login(client, username):
    client.post("/register", data={"username": username, "password": "SecurePass123"})
    client.post("/login", data={"username": username, "password": "SecurePass123"})


def test_create_product_reencodes_image(app, client):
    register_and_login(client, "seller")
    response = client.post("/product/new", data={
        "title": "안전한 노트북",
        "description": "정상 작동합니다.",
        "price": "120000",
        "image": (image_file(), "photo.png"),
    }, content_type="multipart/form-data")
    assert response.status_code == 302
    with app.app_context():
        product = Product.query.one()
        assert product.image_name.endswith(".jpg")
        assert len(product.image_name) == 36


def test_rejects_non_image_upload(client):
    register_and_login(client, "seller")
    response = client.post("/product/new", data={
        "title": "가짜 이미지",
        "description": "실행 파일을 이미지처럼 올립니다.",
        "price": "1000",
        "image": (BytesIO(b"not an image"), "attack.jpg"),
    }, content_type="multipart/form-data")
    assert response.status_code == 400


def test_search_finds_matching_product(app, client):
    with app.app_context():
        user = User(username="seller")
        user.set_password("SecurePass123")
        db.session.add(user)
        db.session.flush()
        db.session.add(Product(seller_id=user.id, title="파란 자전거", description="거의 새 제품", price=50000))
        db.session.commit()
    response = client.get("/?q=자전거")
    assert response.status_code == 200
    assert "파란 자전거" in response.get_data(as_text=True)


def test_other_user_cannot_edit_or_delete_product(app, client):
    with app.app_context():
        owner = User(username="owner")
        owner.set_password("SecurePass123")
        other = User(username="other")
        other.set_password("SecurePass123")
        db.session.add_all([owner, other])
        db.session.flush()
        product = Product(seller_id=owner.id, title="소유자 상품", description="권한 테스트", price=1000)
        db.session.add(product)
        db.session.commit()
        product_id = product.id
    client.post("/login", data={"username": "other", "password": "SecurePass123"})
    assert client.get(f"/product/{product_id}/edit").status_code == 403
    assert client.post(f"/product/{product_id}/delete").status_code == 403


def test_owner_can_soft_delete_product(app, client):
    register_and_login(client, "owner")
    with app.app_context():
        owner = User.query.filter_by(username="owner").one()
        product = Product(seller_id=owner.id, title="삭제 상품", description="삭제 테스트", price=1000)
        db.session.add(product)
        db.session.commit()
        product_id = product.id
    assert client.post(f"/product/{product_id}/delete").status_code == 302
    with app.app_context():
        assert db.session.get(Product, product_id).status == "DELETED"


def test_my_product_links_to_detail_and_actions_are_on_detail(app, client):
    register_and_login(client, "owner")
    with app.app_context():
        owner = User.query.filter_by(username="owner").one()
        product = Product(seller_id=owner.id, title="관리 상품", description="상세 관리", price=1000)
        db.session.add(product); db.session.commit(); product_id = product.id
    dashboard = client.get("/dashboard").get_data(as_text=True)
    assert f'href="/product/{product_id}"' in dashboard
    assert f'action="/product/{product_id}/delete"' not in dashboard
    detail = client.get(f"/product/{product_id}").get_data(as_text=True)
    assert f'href="/product/{product_id}/edit"' in detail
    assert f'action="/product/{product_id}/delete"' in detail


def test_owner_can_view_blocked_product_for_management(app, client):
    register_and_login(client, "owner")
    with app.app_context():
        owner = User.query.filter_by(username="owner").one()
        product = Product(seller_id=owner.id, title="차단 상품", description="관리 필요", price=1000, status="BLOCKED")
        db.session.add(product); db.session.commit(); product_id = product.id
    assert client.get(f"/product/{product_id}").status_code == 200


@pytest.mark.parametrize(("status", "label", "css_class"), [
    ("ACTIVE", "판매중", "status-active"),
    ("SOLD", "판매완료", "status-sold"),
    ("BLOCKED", "검토중", "status-blocked"),
])
def test_product_detail_uses_localized_status_badge(app, client, status, label, css_class):
    register_and_login(client, "owner")
    with app.app_context():
        owner = User.query.filter_by(username="owner").one()
        product = Product(
            seller_id=owner.id,
            title="상태 표시 상품",
            description="상태 배지 테스트",
            price=1000,
            status=status,
        )
        db.session.add(product)
        db.session.commit()
        product_id = product.id
    detail = client.get(f"/product/{product_id}").get_data(as_text=True)
    assert f"status-badge {css_class}" in detail
    assert label in detail
    assert f"상품 상태: {status}" not in detail
