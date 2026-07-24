import pytest

from app import AuditLog, Product, Report, User, Wallet, create_app, db


@pytest.fixture()
def app(tmp_path):
    return create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'db.sqlite'}", "UPLOAD_FOLDER": str(tmp_path / "uploads"), "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False})


@pytest.fixture()
def client(app): return app.test_client()


def add_user(name, role="USER"):
    user = User(username=name, role=role); user.set_password("SecurePass123")
    db.session.add(user); db.session.flush(); db.session.add(Wallet(user_id=user.id)); db.session.commit(); return user


def login(client, name, password="SecurePass123"):
    return client.post("/login", data={"username": name, "password": password})


def test_public_profile_shows_bio_and_active_products(app, client):
    with app.app_context():
        user = add_user("seller"); user.bio = "안전 거래를 선호합니다"
        product = Product(seller_id=user.id, title="책상", description="좋은 상태", price=10000)
        db.session.add(product); db.session.commit(); user_id = user.id
    response = client.get(f"/user/{user_id}")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "안전 거래를 선호합니다" in html and "책상" in html


def test_profile_and_product_offer_contextual_report_links(app, client):
    with app.app_context():
        viewer = add_user("viewer"); seller = add_user("seller")
        product = Product(seller_id=seller.id, title="책상", description="좋은 상태", price=10000)
        db.session.add(product); db.session.commit(); seller_id, product_id = seller.id, product.id
    login(client, "viewer")
    profile_html = client.get(f"/user/{seller_id}").get_data(as_text=True)
    product_html = client.get(f"/product/{product_id}").get_data(as_text=True)
    assert f"target_type=USER&amp;target_id={seller_id}" in profile_html
    assert f"target_type=PRODUCT&amp;target_id={product_id}" in product_html
    report_html = client.get(f"/report?target_type=PRODUCT&target_id={product_id}").get_data(as_text=True)
    assert f'name="target_id" value="{product_id}"' in report_html
    assert 'name="target_type" value="PRODUCT"' in report_html


def test_password_change_requires_current_and_logs_out(app, client):
    with app.app_context(): add_user("alice")
    login(client, "alice")
    response = client.post("/profile/password", data={"current_password": "SecurePass123", "new_password": "NewSecure456", "new_password_confirmation": "NewSecure456"})
    assert response.status_code == 302 and response.headers["Location"].endswith("/login")
    assert client.get("/dashboard").status_code == 302
    assert login(client, "alice", "NewSecure456").status_code == 302
    with app.app_context(): assert AuditLog.query.one().action == "PASSWORD_CHANGED"


def test_wrong_current_password_does_not_change_password(app, client):
    with app.app_context(): add_user("alice")
    login(client, "alice")
    client.post("/profile/password", data={"current_password": "wrong", "new_password": "NewSecure456", "new_password_confirmation": "NewSecure456"})
    client.post("/logout")
    assert login(client, "alice", "SecurePass123").status_code == 302


def test_three_reports_make_user_dormant(app, client):
    with app.app_context():
        target = add_user("target"); target_id = target.id
        reporters = [add_user(name) for name in ("one", "two", "three")]
        for reporter in reporters:
            db.session.add(Report(reporter_id=reporter.id, target_type="USER", target_id=target_id, reason="충분히 구체적인 신고 사유"))
        db.session.flush()
        from app import apply_report_threshold
        apply_report_threshold("USER", target_id); db.session.commit()
        assert db.session.get(User, target_id).status == "DORMANT"
    assert login(client, "target").status_code == 401
