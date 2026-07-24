import os
import re
import secrets
import uuid
from functools import wraps
from io import BytesIO
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, UserMixin, current_user, login_required, login_user, logout_user
from flask_socketio import SocketIO, disconnect, emit, join_room, send
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import CheckConstraint, UniqueConstraint, inspect, text
from werkzeug.security import check_password_hash, generate_password_hash
import click


db = SQLAlchemy()
csrf = CSRFProtect()
login_manager = LoginManager()
socketio = SocketIO(cors_allowed_origins=[])
limiter = Limiter(key_func=get_remote_address, default_limits=["200 per hour"])

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{3,30}$")


def utcnow():
    return datetime.now(timezone.utc)


def utc_iso(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def product_status_label(value):
    return {
        "ACTIVE": "판매중",
        "SOLD": "판매완료",
        "BLOCKED": "검토중",
        "DELETED": "삭제됨",
    }.get(value, "상태 미확인")


def product_status_class(value):
    return {
        "ACTIVE": "status-active",
        "SOLD": "status-sold",
        "BLOCKED": "status-blocked",
        "DELETED": "status-deleted",
    }.get(value, "status-unknown")


class User(UserMixin, db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username = db.Column(db.String(30), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    bio = db.Column(db.String(500), nullable=False, default="")
    role = db.Column(db.String(10), nullable=False, default="USER")
    status = db.Column(db.String(12), nullable=False, default="ACTIVE")
    failed_login_count = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime(timezone=True))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        CheckConstraint("role IN ('USER', 'ADMIN')", name="ck_user_role"),
        CheckConstraint("status IN ('ACTIVE', 'SUSPENDED', 'DORMANT')", name="ck_user_status"),
    )

    @property
    def is_active(self):
        return self.status == "ACTIVE"

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method="pbkdf2:sha256:600000")

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Product(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    seller_id = db.Column(db.String(36), db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(100), nullable=False)
    description = db.Column(db.String(2000), nullable=False)
    price = db.Column(db.Integer, nullable=False)
    image_name = db.Column(db.String(255))
    status = db.Column(db.String(10), nullable=False, default="ACTIVE")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    seller = db.relationship("User", backref=db.backref("products", lazy=True))

    __table_args__ = (
        CheckConstraint("price >= 0 AND price <= 1000000000", name="ck_product_price"),
        CheckConstraint("status IN ('ACTIVE', 'SOLD', 'BLOCKED', 'DELETED')", name="ck_product_status"),
    )


class Report(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    reporter_id = db.Column(db.String(36), db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    target_type = db.Column(db.String(10), nullable=False)
    target_id = db.Column(db.String(36), nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(10), nullable=False, default="PENDING")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        UniqueConstraint("reporter_id", "target_type", "target_id", name="uq_report_once"),
        CheckConstraint("target_type IN ('USER', 'PRODUCT')", name="ck_report_target_type"),
        CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED')", name="ck_report_status"),
    )


class Wallet(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.String(36), db.ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False)
    balance = db.Column(db.Integer, nullable=False, default=100000)
    user = db.relationship("User", backref=db.backref("wallet", uselist=False))
    __table_args__ = (CheckConstraint("balance >= 0", name="ck_wallet_balance"),)


class Transaction(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    sender_id = db.Column(db.String(36), db.ForeignKey("user.id"), nullable=False)
    receiver_id = db.Column(db.String(36), db.ForeignKey("user.id"), nullable=False)
    product_id = db.Column(db.String(36), db.ForeignKey("product.id"), index=True)
    amount = db.Column(db.Integer, nullable=False)
    idempotency_key = db.Column(db.String(64), unique=True, nullable=False)
    status = db.Column(db.String(10), nullable=False, default="COMPLETED")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    product = db.relationship("Product")
    __table_args__ = (CheckConstraint("amount > 0", name="ck_transaction_amount"),)


class Conversation(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    direct_key = db.Column(db.String(73), unique=True, nullable=False)
    product_id = db.Column(db.String(36), db.ForeignKey("product.id"), index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    product = db.relationship("Product")


class ConversationMember(db.Model):
    conversation_id = db.Column(
        db.String(36), db.ForeignKey("conversation.id", ondelete="CASCADE"), primary_key=True
    )
    user_id = db.Column(db.String(36), db.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    conversation = db.relationship("Conversation", backref=db.backref("members", cascade="all, delete-orphan"))
    user = db.relationship("User")


class Message(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    conversation_id = db.Column(db.String(36), db.ForeignKey("conversation.id", ondelete="CASCADE"), index=True)
    sender_id = db.Column(db.String(36), db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    body = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    sender = db.relationship("User")
    conversation = db.relationship("Conversation", backref=db.backref("messages", cascade="all, delete-orphan"))


class AuditLog(db.Model):
    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    actor_id = db.Column(db.String(36), db.ForeignKey("user.id"), nullable=False)
    action = db.Column(db.String(50), nullable=False)
    target_type = db.Column(db.String(20), nullable=False)
    target_id = db.Column(db.String(36), nullable=False)
    result = db.Column(db.String(20), nullable=False, default="SUCCESS")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    actor = db.relationship("User")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, user_id)


def validate_password(password):
    if not 10 <= len(password) <= 128:
        return "비밀번호는 10자 이상 128자 이하여야 합니다."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "비밀번호에는 영문자와 숫자가 각각 하나 이상 필요합니다."
    return None


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if current_user.role != "ADMIN" or not current_user.is_active:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def apply_report_threshold(target_type, target_id):
    active_count = Report.query.filter(
        Report.target_type == target_type,
        Report.target_id == target_id,
        Report.status.in_(["PENDING", "APPROVED"]),
    ).count()
    blocked = active_count >= 3
    if target_type == "PRODUCT":
        target = db.session.get(Product, target_id)
        if target and target.status != "DELETED":
            if blocked:
                target.status = "BLOCKED"
            elif target.status == "BLOCKED":
                target.status = "ACTIVE"
    else:
        target = db.session.get(User, target_id)
        if target and target.role != "ADMIN":
            if blocked:
                target.status = "DORMANT"
            elif target.status == "DORMANT":
                target.status = "ACTIVE"


def save_product_image(upload):
    if not upload or not upload.filename:
        return None, "상품 이미지를 선택해 주세요."
    raw = upload.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        return None, "이미지는 5MB 이하여야 합니다."
    try:
        image = Image.open(BytesIO(raw))
        image.load()
        if image.format not in {"JPEG", "PNG", "WEBP"}:
            return None, "JPEG, PNG, WEBP 이미지만 사용할 수 있습니다."
        if image.width * image.height > 20_000_000:
            return None, "이미지 해상도가 너무 큽니다."
        image = ImageOps.exif_transpose(image)
        image.thumbnail((1600, 1600))
        if image.mode not in {"RGB", "RGBA"}:
            image = image.convert("RGB")
        output_format = "PNG" if image.mode == "RGBA" else "JPEG"
        suffix = ".png" if output_format == "PNG" else ".jpg"
        name = f"{secrets.token_hex(16)}{suffix}"
        destination = Path(current_app.config["UPLOAD_FOLDER"]) / name
        image.save(destination, format=output_format, optimize=True, quality=85)
        return name, None
    except (UnidentifiedImageError, OSError, ValueError):
        return None, "올바른 이미지 파일이 아닙니다."


def create_app(test_config=None):
    app = Flask(__name__)
    instance_path = Path(app.instance_path)
    instance_path.mkdir(parents=True, exist_ok=True)
    secret_key = os.environ.get("SECRET_KEY") or secrets.token_urlsafe(32)
    app.config.from_mapping(
        SECRET_KEY=secret_key,
        SQLALCHEMY_DATABASE_URI=f"sqlite:///{instance_path / 'market.db'}",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        UPLOAD_FOLDER=str(instance_path / "uploads"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
        RATELIMIT_STORAGE_URI=os.environ.get("RATELIMIT_STORAGE_URI", "memory://"),
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        WTF_CSRF_TIME_LIMIT=3600,
    )
    if test_config:
        app.config.update(test_config)
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.login_message = "로그인이 필요합니다."
    limiter.init_app(app)
    socketio.init_app(app)
    app.jinja_env.filters["utc_iso"] = utc_iso
    app.jinja_env.filters["product_status_label"] = product_status_label
    app.jinja_env.filters["product_status_class"] = product_status_class

    error_messages = {
        400: ("요청을 처리할 수 없습니다", "입력값을 다시 확인한 뒤 시도해 주세요."),
        403: ("접근 권한이 없습니다", "이 작업을 수행할 권한이 없습니다."),
        404: ("페이지를 찾을 수 없습니다", "주소가 변경되었거나 존재하지 않는 페이지입니다."),
        429: ("요청이 너무 많습니다", "잠시 기다린 뒤 다시 시도해 주세요."),
        500: ("일시적인 오류가 발생했습니다", "잠시 후 다시 시도해 주세요."),
    }

    def render_error(error):
        status_code = getattr(error, "code", 500)
        title, message = error_messages.get(status_code, error_messages[500])
        return render_template(
            "error.html",
            status_code=status_code,
            error_title=title,
            error_message=message,
        ), status_code

    for error_code in error_messages:
        app.register_error_handler(error_code, render_error)

    @app.after_request
    def add_security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://cdnjs.cloudflare.com; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self' ws: wss:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cache-Control"] = "no-store" if current_user.is_authenticated else "private, max-age=0"
        return response

    @app.route("/")
    def index():
        query = request.args.get("q", "").strip()
        products_query = Product.query.filter_by(status="ACTIVE")
        if query:
            if len(query) > 100:
                abort(400)
            pattern = f"%{query}%"
            products_query = products_query.filter(db.or_(Product.title.ilike(pattern), Product.description.ilike(pattern)))
        products = products_query.order_by(Product.created_at.desc()).all()
        return render_template("index.html", products=products, query=query)

    @app.route("/register", methods=["GET", "POST"])
    @limiter.limit("5 per minute", methods=["POST"])
    def register():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            if not USERNAME_RE.fullmatch(username):
                flash("사용자명은 3~30자의 영문자, 숫자, 밑줄만 사용할 수 있습니다.", "error")
                return render_template("register.html"), 400
            password_error = validate_password(password)
            if password_error:
                flash(password_error, "error")
                return render_template("register.html"), 400
            if User.query.filter_by(username=username).first():
                flash("해당 사용자명은 사용할 수 없습니다.", "error")
                return render_template("register.html"), 400
            user = User(username=username)
            user.set_password(password)
            db.session.add(user)
            db.session.flush()
            db.session.add(Wallet(user_id=user.id))
            db.session.commit()
            flash("회원가입이 완료되었습니다. 로그인해 주세요.", "success")
            return redirect(url_for("login"))
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    @limiter.limit("10 per minute", methods=["POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(username=username).first()
            now = utcnow()
            locked = user and user.locked_until and user.locked_until.replace(tzinfo=timezone.utc) > now
            if not user or locked or not user.check_password(password) or not user.is_active:
                if user and not locked:
                    user.failed_login_count += 1
                    if user.failed_login_count >= 5:
                        user.locked_until = now + timedelta(minutes=15)
                        user.failed_login_count = 0
                    db.session.commit()
                flash("사용자명 또는 비밀번호를 확인해 주세요.", "error")
                return render_template("login.html"), 401
            user.failed_login_count = 0
            user.locked_until = None
            db.session.commit()
            login_user(user)
            flash("로그인했습니다.", "success")
            return redirect(url_for("dashboard"))
        return render_template("login.html")

    @app.post("/logout")
    @login_required
    def logout():
        logout_user()
        flash("로그아웃했습니다.", "success")
        return redirect(url_for("index"))

    @app.route("/dashboard")
    @login_required
    def dashboard():
        query = request.args.get("q", "").strip()
        products_query = Product.query.filter_by(status="ACTIVE")
        if query:
            if len(query) > 100:
                abort(400)
            pattern = f"%{query}%"
            products_query = products_query.filter(db.or_(Product.title.ilike(pattern), Product.description.ilike(pattern)))
        products = products_query.order_by(Product.created_at.desc()).all()
        mine = Product.query.filter(
            Product.seller_id == current_user.id, Product.status != "DELETED"
        ).order_by(Product.created_at.desc()).all()
        recent_global = Message.query.filter_by(conversation_id=None).order_by(Message.created_at.desc()).limit(100).all()
        recent_global.reverse()
        return render_template(
            "dashboard.html", products=products, my_products=mine, user=current_user,
            query=query, global_messages=recent_global,
        )

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        if request.method == "POST":
            bio = request.form.get("bio", "").strip()
            if len(bio) > 500:
                flash("소개글은 500자 이하여야 합니다.", "error")
                return render_template("profile.html", user=current_user), 400
            current_user.bio = bio
            db.session.commit()
            flash("프로필을 수정했습니다.", "success")
            return redirect(url_for("profile"))
        return render_template("profile.html", user=current_user)

    @app.post("/profile/password")
    @login_required
    @limiter.limit("5 per hour")
    def change_password():
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirmation = request.form.get("new_password_confirmation", "")
        if not current_user.check_password(current_password):
            flash("현재 비밀번호가 올바르지 않습니다.", "error")
            return redirect(url_for("profile"))
        error = validate_password(new_password)
        if error:
            flash(error, "error")
            return redirect(url_for("profile"))
        if new_password != confirmation:
            flash("새 비밀번호 확인이 일치하지 않습니다.", "error")
            return redirect(url_for("profile"))
        if current_user.check_password(new_password):
            flash("현재 비밀번호와 다른 비밀번호를 사용해 주세요.", "error")
            return redirect(url_for("profile"))
        current_user.set_password(new_password)
        db.session.add(AuditLog(
            actor_id=current_user.id, action="PASSWORD_CHANGED", target_type="USER", target_id=current_user.id
        ))
        db.session.commit()
        logout_user()
        flash("비밀번호를 변경했습니다. 새 비밀번호로 다시 로그인해 주세요.", "success")
        return redirect(url_for("login"))

    @app.get("/users")
    @login_required
    def users():
        query = request.args.get("q", "").strip().lower()
        users_query = User.query.filter(User.status == "ACTIVE")
        if query:
            if len(query) > 30:
                abort(400)
            users_query = users_query.filter(User.username.ilike(f"%{query}%"))
        return render_template("users.html", users=users_query.order_by(User.username).all(), query=query)

    @app.get("/user/<user_id>")
    def user_profile(user_id):
        user = db.get_or_404(User, user_id)
        if user.status != "ACTIVE" and (not current_user.is_authenticated or current_user.role != "ADMIN"):
            abort(404)
        products = Product.query.filter_by(seller_id=user.id, status="ACTIVE").order_by(Product.created_at.desc()).all()
        return render_template("user_profile.html", profile_user=user, products=products)

    @app.get("/messages")
    @login_required
    def messages():
        memberships = ConversationMember.query.filter_by(user_id=current_user.id).all()
        conversations = []
        for membership in memberships:
            other = next((member.user for member in membership.conversation.members if member.user_id != current_user.id), None)
            conversations.append((membership.conversation, other))
        users = User.query.filter(User.id != current_user.id, User.status == "ACTIVE").order_by(User.username).all()
        return render_template("messages.html", conversations=conversations, users=users)

    @app.post("/conversation/start/<user_id>")
    @login_required
    def start_conversation(user_id):
        other = db.get_or_404(User, user_id)
        if other.id == current_user.id or not other.is_active:
            abort(400)
        pair = sorted([current_user.id, other.id])
        direct_key = f"{pair[0]}:{pair[1]}"
        conversation = Conversation.query.filter_by(direct_key=direct_key).first()
        if not conversation:
            conversation = Conversation(direct_key=direct_key)
            db.session.add(conversation)
            db.session.flush()
            db.session.add_all([
                ConversationMember(conversation_id=conversation.id, user_id=current_user.id),
                ConversationMember(conversation_id=conversation.id, user_id=other.id),
            ])
            db.session.commit()
        return redirect(url_for("conversation", conversation_id=conversation.id))

    @app.post("/product/<product_id>/conversation")
    @login_required
    def start_product_conversation(product_id):
        product = db.get_or_404(Product, product_id)
        if product.status != "ACTIVE" or product.seller_id == current_user.id:
            abort(400)
        seller = db.session.get(User, product.seller_id)
        if not seller or not seller.is_active:
            abort(400)
        pair = sorted([current_user.id, seller.id])
        direct_key = f"{pair[0]}:{pair[1]}:{product.id}"
        conversation_obj = Conversation.query.filter_by(direct_key=direct_key).first()
        if not conversation_obj:
            conversation_obj = Conversation(direct_key=direct_key, product_id=product.id)
            db.session.add(conversation_obj)
            db.session.flush()
            db.session.add_all([
                ConversationMember(conversation_id=conversation_obj.id, user_id=current_user.id),
                ConversationMember(conversation_id=conversation_obj.id, user_id=seller.id),
            ])
            db.session.commit()
        return redirect(url_for("conversation", conversation_id=conversation_obj.id))

    @app.get("/conversation/<conversation_id>")
    @login_required
    def conversation(conversation_id):
        conversation_obj = db.get_or_404(Conversation, conversation_id)
        member = ConversationMember.query.filter_by(
            conversation_id=conversation_id, user_id=current_user.id
        ).first()
        if not member:
            abort(403)
        messages_list = Message.query.filter_by(conversation_id=conversation_id).order_by(Message.created_at).limit(200).all()
        other = next((item.user for item in conversation_obj.members if item.user_id != current_user.id), None)
        return render_template(
            "conversation.html", conversation=conversation_obj, messages=messages_list,
            other=other, purchase_key=secrets.token_hex(32),
        )

    @app.post("/conversation/<conversation_id>/purchase")
    @login_required
    @limiter.limit("10 per hour")
    def purchase_product(conversation_id):
        conversation_obj = db.get_or_404(Conversation, conversation_id)
        membership = ConversationMember.query.filter_by(
            conversation_id=conversation_id, user_id=current_user.id
        ).first()
        product = conversation_obj.product
        key = request.form.get("idempotency_key", "").strip()
        if not membership or not product or current_user.id == product.seller_id:
            abort(403)
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            abort(400)
        if Transaction.query.filter_by(idempotency_key=key).first():
            flash("이미 처리된 거래 요청입니다.", "error")
            return redirect(url_for("conversation", conversation_id=conversation_id))
        if Transaction.query.filter_by(product_id=product.id, status="COMPLETED").first():
            flash("이미 거래가 완료된 상품입니다.", "error")
            return redirect(url_for("conversation", conversation_id=conversation_id))
        seller = db.session.get(User, product.seller_id)
        if not seller or not seller.is_active or product.price < 1:
            flash("현재 거래할 수 없는 상품입니다.", "error")
            return redirect(url_for("conversation", conversation_id=conversation_id))
        try:
            claim = db.session.execute(
                db.update(Product).where(Product.id == product.id, Product.status == "ACTIVE").values(status="SOLD")
            )
            if claim.rowcount != 1:
                db.session.rollback()
                flash("이미 판매되었거나 거래할 수 없는 상품입니다.", "error")
                return redirect(url_for("conversation", conversation_id=conversation_id))
            debit = db.session.execute(
                db.update(Wallet)
                .where(Wallet.user_id == current_user.id, Wallet.balance >= product.price)
                .values(balance=Wallet.balance - product.price)
            )
            if debit.rowcount != 1:
                db.session.rollback()
                flash("잔액이 부족합니다.", "error")
                return redirect(url_for("conversation", conversation_id=conversation_id))
            credit = db.session.execute(
                db.update(Wallet).where(Wallet.user_id == seller.id).values(balance=Wallet.balance + product.price)
            )
            if credit.rowcount != 1:
                raise RuntimeError("seller wallet missing")
            db.session.add(Transaction(
                sender_id=current_user.id, receiver_id=seller.id, product_id=product.id,
                amount=product.price, idempotency_key=key,
            ))
            db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.exception("product purchase failed")
            flash("거래를 처리하지 못했습니다.", "error")
            return redirect(url_for("conversation", conversation_id=conversation_id))
        flash("상품 거래가 완료되었습니다.", "success")
        return redirect(url_for("conversation", conversation_id=conversation_id))

    @app.get("/wallet")
    @login_required
    def wallet():
        wallet_obj = Wallet.query.filter_by(user_id=current_user.id).first_or_404()
        transactions = Transaction.query.filter(
            db.or_(Transaction.sender_id == current_user.id, Transaction.receiver_id == current_user.id)
        ).order_by(Transaction.created_at.desc()).limit(100).all()
        return render_template(
            "wallet.html",
            wallet=wallet_obj,
            transactions=transactions,
        )

    @app.route("/product/new", methods=["GET", "POST"])
    @login_required
    def new_product():
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            price_text = request.form.get("price", "").strip()
            if not 1 <= len(title) <= 100 or not 1 <= len(description) <= 2000:
                flash("상품 제목과 설명의 길이를 확인해 주세요.", "error")
                return render_template("new_product.html"), 400
            try:
                price = int(price_text)
            except ValueError:
                price = -1
            if not 0 <= price <= 1_000_000_000:
                flash("가격은 0원 이상 10억원 이하의 정수여야 합니다.", "error")
                return render_template("new_product.html"), 400
            image_name, image_error = save_product_image(request.files.get("image"))
            if image_error:
                flash(image_error, "error")
                return render_template("new_product.html"), 400
            db.session.add(Product(title=title, description=description, price=price, seller_id=current_user.id, image_name=image_name))
            db.session.commit()
            flash("상품을 등록했습니다.", "success")
            return redirect(url_for("dashboard"))
        return render_template("new_product.html")

    @app.route("/product/<product_id>")
    def view_product(product_id):
        product = db.get_or_404(Product, product_id)
        may_manage = current_user.is_authenticated and (
            current_user.id == product.seller_id or current_user.role == "ADMIN"
        )
        if product.status not in {"ACTIVE", "SOLD"} and not may_manage:
            abort(404)
        if product.status == "DELETED":
            abort(404)
        return render_template("view_product.html", product=product, seller=product.seller)

    @app.get("/product-image/<path:image_name>")
    def product_image(image_name):
        if not re.fullmatch(r"[0-9a-f]{32}\.(?:jpg|png)", image_name):
            abort(404)
        return send_from_directory(app.config["UPLOAD_FOLDER"], image_name, max_age=3600)

    @app.route("/product/<product_id>/edit", methods=["GET", "POST"])
    @login_required
    def edit_product(product_id):
        product = db.get_or_404(Product, product_id)
        if product.seller_id != current_user.id and current_user.role != "ADMIN":
            abort(403)
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            status = request.form.get("status", "ACTIVE")
            try:
                price = int(request.form.get("price", ""))
            except ValueError:
                price = -1
            if not 1 <= len(title) <= 100 or not 1 <= len(description) <= 2000:
                flash("상품 제목과 설명의 길이를 확인해 주세요.", "error")
                return render_template("edit_product.html", product=product), 400
            if not 0 <= price <= 1_000_000_000 or status not in {"ACTIVE", "SOLD"}:
                flash("가격 또는 상품 상태가 올바르지 않습니다.", "error")
                return render_template("edit_product.html", product=product), 400
            upload = request.files.get("image")
            if upload and upload.filename:
                new_name, image_error = save_product_image(upload)
                if image_error:
                    flash(image_error, "error")
                    return render_template("edit_product.html", product=product), 400
                old_name = product.image_name
                product.image_name = new_name
                if old_name:
                    (Path(app.config["UPLOAD_FOLDER"]) / old_name).unlink(missing_ok=True)
            product.title, product.description, product.price, product.status = title, description, price, status
            db.session.commit()
            flash("상품을 수정했습니다.", "success")
            return redirect(url_for("view_product", product_id=product.id))
        return render_template("edit_product.html", product=product)

    @app.post("/product/<product_id>/delete")
    @login_required
    def delete_product(product_id):
        product = db.get_or_404(Product, product_id)
        if product.seller_id != current_user.id and current_user.role != "ADMIN":
            abort(403)
        product.status = "DELETED"
        db.session.commit()
        flash("상품을 삭제했습니다.", "success")
        return redirect(url_for("dashboard"))

    @app.route("/report", methods=["GET", "POST"])
    @login_required
    @limiter.limit("5 per hour", methods=["POST"])
    def report():
        if request.method == "POST":
            target_type = request.form.get("target_type", "").upper()
            target_id = request.form.get("target_id", "").strip()
            reason = request.form.get("reason", "").strip()
            if target_type not in {"USER", "PRODUCT"} or not 10 <= len(reason) <= 500:
                flash("신고 대상과 10~500자의 신고 사유를 확인해 주세요.", "error")
                return render_template("report.html"), 400
            target_exists = db.session.get(User if target_type == "USER" else Product, target_id)
            protected_admin = target_type == "USER" and target_exists and target_exists.role == "ADMIN"
            if not target_exists or protected_admin or (target_type == "USER" and target_id == current_user.id):
                flash("신고할 수 없는 대상입니다.", "error")
                return render_template("report.html"), 400
            duplicate = Report.query.filter_by(
                reporter_id=current_user.id, target_type=target_type, target_id=target_id
            ).first()
            if duplicate:
                flash("이미 신고한 대상입니다.", "error")
                return render_template("report.html"), 409
            db.session.add(Report(reporter_id=current_user.id, target_type=target_type, target_id=target_id, reason=reason))
            db.session.flush()
            apply_report_threshold(target_type, target_id)
            db.session.commit()
            flash("신고를 접수했습니다.", "success")
            return redirect(url_for("dashboard"))
        return render_template("report.html")

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        return render_template(
            "admin.html",
            users=User.query.order_by(User.created_at.desc()).all(),
            products=Product.query.order_by(Product.created_at.desc()).all(),
            reports=Report.query.order_by(Report.created_at.desc()).all(),
            transactions=Transaction.query.order_by(Transaction.created_at.desc()).limit(100).all(),
            wallets=Wallet.query.order_by(Wallet.user_id).all(),
            conversations=Conversation.query.order_by(Conversation.created_at.desc()).limit(100).all(),
            chat_messages=Message.query.order_by(Message.created_at.desc()).limit(100).all(),
            audits=AuditLog.query.order_by(AuditLog.created_at.desc()).limit(100).all(),
        )

    @app.post("/admin/report/<report_id>/<decision>")
    @admin_required
    def review_report(report_id, decision):
        report_obj = db.get_or_404(Report, report_id)
        if decision not in {"approve", "reject"} or report_obj.status != "PENDING":
            abort(400)
        report_obj.status = "APPROVED" if decision == "approve" else "REJECTED"
        apply_report_threshold(report_obj.target_type, report_obj.target_id)
        db.session.add(AuditLog(
            actor_id=current_user.id,
            action=f"REPORT_{report_obj.status}",
            target_type="REPORT",
            target_id=report_obj.id,
        ))
        db.session.commit()
        flash("신고 검토 결과를 반영했습니다.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/user/<user_id>/status")
    @admin_required
    def admin_user_status(user_id):
        user = db.get_or_404(User, user_id)
        status = request.form.get("status", "")
        if user.role == "ADMIN" or status not in {"ACTIVE", "SUSPENDED", "DORMANT"}:
            abort(400)
        user.status = status
        db.session.add(AuditLog(
            actor_id=current_user.id, action=f"USER_STATUS_{status}", target_type="USER", target_id=user.id
        ))
        db.session.commit()
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/product/<product_id>/status")
    @admin_required
    def admin_product_status(product_id):
        product = db.get_or_404(Product, product_id)
        status = request.form.get("status", "")
        if status not in {"ACTIVE", "SOLD", "BLOCKED", "DELETED"}:
            abort(400)
        product.status = status
        db.session.add(AuditLog(
            actor_id=current_user.id, action=f"PRODUCT_STATUS_{status}", target_type="PRODUCT", target_id=product.id
        ))
        db.session.commit()
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/message/<message_id>/delete")
    @admin_required
    def admin_delete_message(message_id):
        message = db.get_or_404(Message, message_id)
        db.session.add(AuditLog(
            actor_id=current_user.id, action="MESSAGE_DELETED", target_type="MESSAGE", target_id=message.id
        ))
        db.session.delete(message)
        db.session.commit()
        flash("채팅 메시지를 삭제했습니다.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.cli.command("create-admin")
    @click.argument("username")
    @click.password_option(confirmation_prompt=True)
    def create_admin(username, password):
        """Create an administrator without exposing a web registration path."""
        normalized = username.strip().lower()
        if not USERNAME_RE.fullmatch(normalized):
            raise click.ClickException("사용자명 형식이 올바르지 않습니다.")
        password_error = validate_password(password)
        if password_error:
            raise click.ClickException(password_error)
        if User.query.filter_by(username=normalized).first():
            raise click.ClickException("이미 존재하는 사용자명입니다.")
        user = User(username=normalized, role="ADMIN")
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        db.session.add(Wallet(user_id=user.id))
        db.session.commit()
        click.echo("관리자 계정을 생성했습니다.")

    @socketio.on("connect")
    def handle_connect():
        if not current_user.is_authenticated or not current_user.is_active:
            return False

    @socketio.on("send_message")
    def handle_send_message_event(data):
        if not current_user.is_authenticated or not current_user.is_active:
            disconnect()
            return
        message = str((data or {}).get("message", "")).strip()
        if not 1 <= len(message) <= 500:
            return
        record = Message(sender_id=current_user.id, body=message)
        db.session.add(record)
        db.session.commit()
        send({
            "message_id": record.id,
            "username": current_user.username,
            "message": message,
            "created_at": utc_iso(record.created_at),
        }, broadcast=True)

    @socketio.on("join_conversation")
    def handle_join_conversation(data):
        if not current_user.is_authenticated or not current_user.is_active:
            disconnect()
            return
        conversation_id = str((data or {}).get("conversation_id", ""))
        member = ConversationMember.query.filter_by(
            conversation_id=conversation_id, user_id=current_user.id
        ).first()
        if not member:
            emit("chat_error", {"message": "대화에 접근할 권한이 없습니다."})
            return
        join_room(f"conversation:{conversation_id}")

    @socketio.on("send_private_message")
    def handle_private_message(data):
        if not current_user.is_authenticated or not current_user.is_active:
            disconnect()
            return
        conversation_id = str((data or {}).get("conversation_id", ""))
        body = str((data or {}).get("message", "")).strip()
        member = ConversationMember.query.filter_by(
            conversation_id=conversation_id, user_id=current_user.id
        ).first()
        if not member or not 1 <= len(body) <= 500:
            emit("chat_error", {"message": "메시지를 전송할 수 없습니다."})
            return
        record = Message(conversation_id=conversation_id, sender_id=current_user.id, body=body)
        db.session.add(record)
        db.session.commit()
        emit("private_message", {
            "message_id": record.id,
            "conversation_id": conversation_id,
            "username": current_user.username,
            "message": body,
            "created_at": utc_iso(record.created_at),
        }, to=f"conversation:{conversation_id}")

    with app.app_context():
        db.create_all()
        inspector = inspect(db.engine)
        migrations = {
            "conversation": ("product_id", "ALTER TABLE conversation ADD COLUMN product_id VARCHAR(36) REFERENCES product(id)"),
            "transaction": ("product_id", "ALTER TABLE 'transaction' ADD COLUMN product_id VARCHAR(36) REFERENCES product(id)"),
        }
        for table_name, (column_name, statement) in migrations.items():
            columns = {column["name"] for column in inspector.get_columns(table_name)}
            if column_name not in columns:
                db.session.execute(text(statement))
                db.session.commit()
    return app


app = create_app()


if __name__ == "__main__":
    socketio.run(app, debug=os.environ.get("FLASK_DEBUG", "0") == "1")
