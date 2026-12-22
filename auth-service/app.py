"""
auth-service — микросервис аутентификации (Этапы 3, 7, 9).

Отвечает за:
  * регистрацию пользователей        -> запись в PostgreSQL
  * вход (login)                      -> проверка пароля, выдача JWT
  * хранение активных сессий (jti)    -> Redis (кэш)
  * проверку токена (/verify)         -> используется другими сервисами
  * выход (logout)                    -> отзыв jti из Redis
  * RBAC (Этап 7): админский эндпоинт /admin/users только для роли admin
  * метрики Prometheus (Этап 9): /metrics — свои прикладные метрики

Безопасность:
  * все SQL-запросы ПАРАМЕТРИЗОВАНЫ (psycopg2 %s), SQL-инъекция невозможна;
  * пароли хранятся только в виде pbkdf2-хэша (werkzeug);
  * JWT подписывается секретом из переменной окружения.
"""
import os
import time
import uuid
import datetime
import logging

import jwt
import psycopg2
import psycopg2.extras
import redis
from flask import Flask, request, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from prometheus_client import Counter, generate_latest, CONTENT_TYPE_LATEST

logging.basicConfig(level=logging.INFO, format="%(asctime)s auth %(levelname)s %(message)s")
log = logging.getLogger("auth")

# ----- конфигурация из окружения -----
PG_HOST = os.getenv("PG_HOST", "postgres")
PG_PORT = int(os.getenv("PG_PORT", "5432"))
PG_DB   = os.getenv("PG_DB", "microblog")
PG_USER = os.getenv("PG_USER", "app")
PG_PASS = os.getenv("PG_PASSWORD", "app_password")

REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

JWT_SECRET = os.getenv("JWT_SECRET", "change-me-in-prod")
JWT_TTL    = int(os.getenv("JWT_TTL_SECONDS", "3600"))      # время жизни токена

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "Kirill")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "Admin123!")

app = Flask(__name__)

# ============================================================
#  Прикладные метрики для Prometheus (Этап 9)
#  Экспортируем несколько СВОИХ метрик приложения:
#    * app_login_attempts_total{result="success"|"fail"} — попытки входа
#    * app_registrations_total                           — успешные регистрации
#  (плюс prometheus_client автоматически отдаёт метрики процесса Python)
# ============================================================
LOGIN_ATTEMPTS = Counter("app_login_attempts_total", "Попытки входа пользователей", ["result"])
REGISTRATIONS  = Counter("app_registrations_total", "Успешные регистрации пользователей")


# ============================================================
#  Подключения к инфраструктуре (с ретраями — контейнеры стартуют не мгновенно)
# ============================================================
def db_connect():
    return psycopg2.connect(
        host=PG_HOST, port=PG_PORT, dbname=PG_DB,
        user=PG_USER, password=PG_PASS,
        cursor_factory=psycopg2.extras.RealDictCursor,
    )


def wait_for_db(retries=30, delay=2):
    for i in range(retries):
        try:
            conn = db_connect()
            conn.close()
            log.info("PostgreSQL доступен")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Жду PostgreSQL (%s/%s): %s", i + 1, retries, e)
            time.sleep(delay)
    raise RuntimeError("PostgreSQL недоступен")


rds = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)


def ensure_admin():
    """Идемпотентно создаёт админа и приветственный пост.
    Безопасно при параллельном запуске нескольких воркеров (ON CONFLICT)."""
    try:
        conn = db_connect()
    except Exception as e:  # noqa: BLE001
        log.warning("ensure_admin: БД недоступна (%s)", e)
        return
    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (username, password_hash, role) "
                "VALUES (%s, %s, 'admin') ON CONFLICT (username) DO NOTHING",
                (ADMIN_USERNAME, generate_password_hash(ADMIN_PASSWORD)),
            )
            cur.execute("SELECT id FROM users WHERE username = %s", (ADMIN_USERNAME,))
            admin_id = cur.fetchone()["id"]
            # приветственный пост создаём один раз
            cur.execute("SELECT 1 FROM posts WHERE author_id = %s LIMIT 1", (admin_id,))
            if cur.fetchone() is None:
                cur.execute(
                    "INSERT INTO posts (author_id, title, body) VALUES (%s, %s, %s)",
                    (admin_id,
                     "Добро пожаловать в VKS Microblog",
                     "Микросервисное приложение для курса «Безопасность ВС». "
                     "Регистрируйтесь и публикуйте посты."),
                )
        log.info("Админ %s готов (id=%s)", ADMIN_USERNAME, admin_id)
    except Exception as e:  # noqa: BLE001
        log.warning("ensure_admin: пропускаю (%s)", e)
    finally:
        conn.close()


# ============================================================
#  JWT-хелперы
# ============================================================
def issue_token(user):
    jti = str(uuid.uuid4())
    now = datetime.datetime.now(tz=datetime.timezone.utc)
    payload = {
        "sub": user["id"],
        "username": user["username"],
        "role": user["role"],
        "jti": jti,
        "iat": now,
        "exp": now + datetime.timedelta(seconds=JWT_TTL),
    }
    token = jwt.encode(payload, JWT_SECRET, algorithm="HS256")
    # сохраняем сессию в Redis — так logout может отозвать токен досрочно
    rds.setex(f"session:{jti}", JWT_TTL, user["id"])
    return token


def decode_token(token):
    data = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    # сессия должна быть активна в кэше (не отозвана через logout)
    if not rds.exists(f"session:{data['jti']}"):
        raise jwt.InvalidTokenError("session revoked")
    return data


# ============================================================
#  RBAC (Этап 7): проверка роли по JWT из заголовка Authorization
# ============================================================
def require_role(required_role):
    """Проверяет JWT из заголовка Authorization: Bearer <token> и роль.
    Возвращает (claims, None) при успехе, либо (None, (json, code)) при ошибке."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None, (jsonify(error="нужен токен (Authorization: Bearer ...)"), 401)
    token = auth[7:]
    try:
        claims = decode_token(token)   # проверяет и подпись, и активную сессию
    except jwt.PyJWTError:
        return None, (jsonify(error="недействительный или отозванный токен"), 401)
    # ПРОВЕРКА РОЛИ — суть RBAC
    if claims.get("role") != required_role:
        return None, (jsonify(error=f"доступ запрещён: нужна роль '{required_role}'"), 403)
    return claims, None


# ============================================================
#  HTTP endpoints
# ============================================================
@app.get("/health")
def health():
    return jsonify(status="ok", service="auth"), 200


@app.get("/metrics")
def metrics():
    """Эндпоинт метрик Prometheus (Этап 9)."""
    return generate_latest(), 200, {"Content-Type": CONTENT_TYPE_LATEST}


@app.post("/register")
def register():
    data = request.get_json(force=True, silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if len(username) < 3 or len(password) < 4:
        return jsonify(error="username>=3 и password>=4 символов"), 400

    conn = db_connect()
    try:
        with conn, conn.cursor() as cur:
            # ПАРАМЕТРИЗОВАННЫЙ запрос — инъекция невозможна
            cur.execute("SELECT id FROM users WHERE username = %s", (username,))
            if cur.fetchone():
                return jsonify(error="пользователь уже существует"), 409
            cur.execute(
                "INSERT INTO users (username, password_hash, role) "
                "VALUES (%s, %s, 'user') RETURNING id",
                (username, generate_password_hash(password)),
            )
            uid = cur.fetchone()["id"]
        REGISTRATIONS.inc()                       # метрика: +1 регистрация
        return jsonify(id=uid, username=username), 201
    finally:
        conn.close()


@app.post("/login")
def login():
    data = request.get_json(force=True, silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    conn = db_connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, password_hash, role FROM users WHERE username = %s",
                (username,),
            )
            user = cur.fetchone()
    finally:
        conn.close()

    if user is None or not check_password_hash(user["password_hash"], password):
        LOGIN_ATTEMPTS.labels(result="fail").inc()      # метрика: неудачный вход
        return jsonify(error="неверный логин или пароль"), 401

    token = issue_token(user)
    LOGIN_ATTEMPTS.labels(result="success").inc()       # метрика: успешный вход
    return jsonify(token=token, username=user["username"], role=user["role"]), 200


@app.post("/verify")
def verify():
    data = request.get_json(force=True, silent=True) or {}
    token = data.get("token") or ""
    try:
        claims = decode_token(token)
        return jsonify(valid=True, user={
            "id": claims["sub"],
            "username": claims["username"],
            "role": claims["role"],
        }), 200
    except jwt.PyJWTError as e:
        return jsonify(valid=False, error=str(e)), 401


@app.post("/logout")
def logout():
    data = request.get_json(force=True, silent=True) or {}
    token = data.get("token") or ""
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"],
                            options={"verify_exp": False})
        rds.delete(f"session:{claims['jti']}")   # отзыв сессии из кэша
    except jwt.PyJWTError:
        pass
    return jsonify(status="logged_out"), 200


# ----- RBAC: админский эндпоинт (Этап 7) -----
@app.get("/admin/users")
def admin_list_users():
    """Список всех пользователей. Доступен ТОЛЬКО роли admin.
    Обычный пользователь получает 403."""
    claims, err = require_role("admin")
    if err:
        return err                      # 401 (нет/битый токен) или 403 (не админ)
    conn = db_connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, username, role, created_at FROM users ORDER BY id")
            users = cur.fetchall()
    finally:
        conn.close()
    return jsonify(users=users, count=len(users), requested_by=claims["username"]), 200


# инициализация при импорте (gunicorn импортирует модуль)
wait_for_db()
ensure_admin()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
