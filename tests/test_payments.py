import pytest

from app import Conversation, ConversationMember, Product, Transaction, User, Wallet, create_app, db


@pytest.fixture()
def app(tmp_path):
    return create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'db.sqlite'}", "UPLOAD_FOLDER": str(tmp_path / "uploads"), "WTF_CSRF_ENABLED": False, "RATELIMIT_ENABLED": False})


@pytest.fixture()
def client(app): return app.test_client()


def add_user(name, balance=100000):
    user = User(username=name); user.set_password("SecurePass123")
    db.session.add(user); db.session.flush(); db.session.add(Wallet(user_id=user.id, balance=balance)); db.session.commit(); return user


def setup_trade():
    buyer = add_user("buyer"); seller = add_user("seller")
    product = Product(seller_id=seller.id, title="노트북", description="정상 작동", price=25000)
    db.session.add(product); db.session.flush()
    conversation = Conversation(direct_key=f"{buyer.id}:{seller.id}:{product.id}", product_id=product.id)
    db.session.add(conversation); db.session.flush()
    db.session.add_all([ConversationMember(conversation_id=conversation.id, user_id=buyer.id), ConversationMember(conversation_id=conversation.id, user_id=seller.id)])
    db.session.commit()
    return buyer.id, seller.id, product.id, conversation.id


def login(client, name): client.post("/login", data={"username": name, "password": "SecurePass123"})


def purchase(client, conversation_id, key="a" * 64):
    return client.post(f"/conversation/{conversation_id}/purchase", data={"idempotency_key": key})


def test_product_purchase_updates_wallets_and_marks_sold(app, client):
    with app.app_context(): buyer_id, seller_id, product_id, conversation_id = setup_trade()
    login(client, "buyer")
    assert purchase(client, conversation_id).status_code == 302
    with app.app_context():
        assert db.session.get(Wallet, Wallet.query.filter_by(user_id=buyer_id).one().id).balance == 75000
        assert Wallet.query.filter_by(user_id=seller_id).one().balance == 125000
        assert db.session.get(Product, product_id).status == "SOLD"
        assert Transaction.query.one().product_id == product_id


def test_insufficient_balance_rolls_back_product_and_wallets(app, client):
    with app.app_context():
        buyer_id, seller_id, product_id, conversation_id = setup_trade()
        Wallet.query.filter_by(user_id=buyer_id).one().balance = 100
        db.session.commit()
    login(client, "buyer"); purchase(client, conversation_id)
    with app.app_context():
        assert db.session.get(Product, product_id).status == "ACTIVE"
        assert Wallet.query.filter_by(user_id=buyer_id).one().balance == 100
        assert Wallet.query.filter_by(user_id=seller_id).one().balance == 100000
        assert Transaction.query.count() == 0


def test_duplicate_purchase_is_prevented(app, client):
    with app.app_context(): buyer_id, seller_id, product_id, conversation_id = setup_trade()
    login(client, "buyer"); purchase(client, conversation_id); purchase(client, conversation_id, "b" * 64)
    with app.app_context():
        assert Transaction.query.count() == 1
        assert Wallet.query.filter_by(user_id=buyer_id).one().balance == 75000


def test_seller_cannot_purchase_own_product(app, client):
    with app.app_context(): buyer_id, seller_id, product_id, conversation_id = setup_trade()
    login(client, "seller")
    assert purchase(client, conversation_id).status_code == 403


def test_wallet_has_no_arbitrary_transfer_form(app, client):
    with app.app_context(): add_user("buyer")
    login(client, "buyer")
    html = client.get("/wallet").get_data(as_text=True)
    assert "포인트 보내기" not in html
    assert 'action="/transfer"' not in html
