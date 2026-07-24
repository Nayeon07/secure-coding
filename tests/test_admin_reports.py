import pytest

from app import AuditLog, Product, Report, User, Wallet, create_app, db


@pytest.fixture()
def app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'db.sqlite'}", "UPLOAD_FOLDER": str(tmp_path / "uploads"), "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False})
    yield app


@pytest.fixture()
def client(app): return app.test_client()


def add_user(name, role="USER"):
    user = User(username=name, role=role); user.set_password("SecurePass123")
    db.session.add(user); db.session.flush(); db.session.add(Wallet(user_id=user.id)); db.session.commit(); return user


def login(client, name): client.post("/login", data={"username": name, "password": "SecurePass123"})


def test_non_admin_is_forbidden(app, client):
    with app.app_context(): add_user("alice")
    login(client, "alice")
    assert client.get("/admin").status_code == 403


def test_three_unique_reports_temporarily_block_product(app, client):
    with app.app_context():
        seller = add_user("seller")
        product = Product(seller_id=seller.id, title="bad", description="bad item", price=1)
        db.session.add(product); db.session.commit(); product_id = product.id
        for name in ("one", "two", "three"): add_user(name)
    for name in ("one", "two", "three"):
        login(client, name)
        client.post("/report", data={"target_type": "PRODUCT", "target_id": product_id, "reason": "신고 사유가 충분합니다"})
        client.post("/logout")
    with app.app_context(): assert db.session.get(Product, product_id).status == "BLOCKED"


def test_admin_review_creates_audit_and_recalculates(app, client):
    with app.app_context():
        admin = add_user("admin", "ADMIN")
        seller = add_user("seller")
        product = Product(seller_id=seller.id, title="item", description="desc", price=1, status="BLOCKED")
        db.session.add(product); db.session.flush()
        reporters = [add_user(name) for name in ("one", "two", "three")]
        for reporter in reporters: db.session.add(Report(reporter_id=reporter.id, target_type="PRODUCT", target_id=product.id, reason="valid reason"))
        db.session.commit(); report_id = Report.query.first().id; product_id = product.id
    login(client, "admin")
    assert client.post(f"/admin/report/{report_id}/reject").status_code == 302
    with app.app_context():
        assert db.session.get(Product, product_id).status == "ACTIVE"
        assert AuditLog.query.count() == 1


def test_admin_can_change_user_status(app, client):
    with app.app_context():
        add_user("admin", "ADMIN"); target = add_user("target"); target_id = target.id
    login(client, "admin")
    assert client.post(f"/admin/user/{target_id}/status", data={"status": "SUSPENDED"}).status_code == 302
    with app.app_context():
        assert db.session.get(User, target_id).status == "SUSPENDED"
        assert AuditLog.query.one().action == "USER_STATUS_SUSPENDED"
