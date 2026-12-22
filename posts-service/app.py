"""
posts-service — микросервис ленты постов (Этапы 3, 7).

Демонстрирует все три внешние зависимости:
  * PostgreSQL — чтение/запись постов (select/insert), параметризованные запросы;
  * Redis      — кэширование ленты (TTL) + чтение счётчика от worker;
  * RabbitMQ   — публикация события post.created (producer).

Авторизация: проверяем JWT локально (общий секрет с auth-service)
и наличие активной сессии в Redis.
RBAC (Этап 7): удалить пост может только его автор или пользователь с ролью admin.
"""
import os
import json
import time
import logging

import jwt
import pika
import psycopg2
import psycopg2.extras
import redis
from flask import Flask, request, jsonify

logging.basicConfig(level=logging.INFO, format="%(asctime)s posts %(levelname)s %(message)s")
log = logging.getLogger("posts")

PG_HOST = os.getenv("PG_HOST", "postgres")
PG_PORT = int(os.getenv("PG_PORT", "5432"))
PG_DB   = os.getenv("PG_DB", "microblog")
PG_USER = os.getenv("PG_USER", "app")
PG_PASS = os.getenv("PG_PASSWORD", "app_password")

REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

RABBIT_HOST = os.getenv("RABBITMQ_HOST", "rabbitmq")
RABBIT_PORT = int(os.getenv("RABBITMQ_PORT", "5672"))
RABBIT_USER = os.getenv("RABBITMQ_USER", "app")
RABBIT_PASS = os.getenv("RABBITMQ_PASSWORD", "app_password")
QUEUE_NAME  = os.getenv("QUEUE_NAME", "post.events")

JWT_SECRET  = os.getenv("JWT_SECRET", "change-me-in-prod")

FEED_CACHE_KEY = "feed:all"
FEED_CACHE_TTL = int(os.getenv("FEED_CACHE_TTL", "30"))   # сек

app = Flask(__name__)
rds = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)


def db_connect():
    return psycopg2.connect(
        host=PG_HOST, port=PG_PORT, dbname=PG_DB,
        user=PG_USER, password=PG_PASS,
        cursor_factory=psycopg2.extras.RealDictCursor,
    )


def wait_for_db(retries=30, delay=2):
    for i in range(retries):
        try:
            db_connect().close()
            log.info("PostgreSQL доступен")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("Жду PostgreSQL (%s/%s): %s", i + 1, retries, e)
            time.sleep(delay)
    raise RuntimeError("PostgreSQL недоступен")


def publish_event(event_type, payload):
    """Публикуем сообщение в RabbitMQ (durable queue, persistent message)."""
    creds = pika.PlainCredentials(RABBIT_USER, RABBIT_PASS)
    params = pika.ConnectionParameters(host=RABBIT_HOST, port=RABBIT_PORT,
                                       credentials=creds,
                                       connection_attempts=5, retry_delay=2)
    conn = pika.BlockingConnection(params)
    try:
        ch = conn.channel()
        # quorum-очередь — переживает перезапуск узла (Этап 5)
        ch.queue_declare(queue=QUEUE_NAME, durable=True,
                         arguments={"x-queue-type": "quorum"})
        body = json.dumps({"type": event_type, "payload": payload})
        ch.basic_publish(
            exchange="", routing_key=QUEUE_NAME, body=body,
            properties=pika.BasicProperties(delivery_mode=2),  # persistent
        )
        log.info("Опубликовано событие %s", event_type)
    finally:
        conn.close()


def current_user():
    """Достаём и проверяем JWT из заголовка Authorization: Bearer ..."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    token = auth[7:]
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if not rds.exists(f"session:{claims['jti']}"):   # сессия отозвана?
        return None
    return claims


# ============================================================
#  Endpoints
# ============================================================
@app.get("/health")
def health():
    return jsonify(status="ok", service="posts"), 200


@app.get("/posts")
def list_posts():
    # 1) пробуем кэш
    cached = rds.get(FEED_CACHE_KEY)
    if cached is not None:
        return app.response_class(cached, mimetype="application/json",
                                  headers={"X-Cache": "HIT"})
    # 2) промах кэша — читаем из БД
    conn = db_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT p.id, p.title, p.body, p.created_at, u.username AS author "
                "FROM posts p JOIN users u ON u.id = p.author_id "
                "ORDER BY p.created_at DESC LIMIT 50"
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    body = json.dumps(rows, default=str)
    rds.setex(FEED_CACHE_KEY, FEED_CACHE_TTL, body)   # кладём в кэш
    return app.response_class(body, mimetype="application/json",
                              headers={"X-Cache": "MISS"})


@app.post("/posts")
def create_post():
    user = current_user()
    if user is None:
        return jsonify(error="требуется авторизация"), 401

    data = request.get_json(force=True, silent=True) or {}
    title = (data.get("title") or "").strip()
    body  = (data.get("body") or "").strip()
    if not title or not body:
        return jsonify(error="title и body обязательны"), 400

    conn = db_connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO posts (author_id, title, body) "
                "VALUES (%s, %s, %s) RETURNING id, created_at",
                (user["sub"], title, body),      # параметризовано
            )
            new = cur.fetchone()
    finally:
        conn.close()

    rds.delete(FEED_CACHE_KEY)                    # инвалидация кэша ленты
    try:
        publish_event("post.created", {
            "post_id": new["id"], "author": user["username"], "title": title,
        })
    except Exception as e:  # noqa: BLE001 — брокер не должен ронять запрос
        log.error("Не удалось опубликовать событие: %s", e)

    return jsonify(id=new["id"], created_at=str(new["created_at"])), 201


@app.delete("/posts/<int:post_id>")
def delete_post(post_id):
    """RBAC (Этап 7): удалить пост может только его АВТОР или ADMIN.
    Чужой пользователь получает 403."""
    user = current_user()
    if user is None:
        return jsonify(error="требуется авторизация"), 401

    conn = db_connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT author_id FROM posts WHERE id = %s", (post_id,))
            row = cur.fetchone()
            if row is None:
                return jsonify(error="пост не найден"), 404

            is_author = (row["author_id"] == user["sub"])
            is_admin  = (user.get("role") == "admin")
            # ПРОВЕРКА ПРАВ (RBAC)
            if not (is_author or is_admin):
                return jsonify(error="доступ запрещён: можно удалять только свои посты"), 403

            cur.execute("DELETE FROM posts WHERE id = %s", (post_id,))
    finally:
        conn.close()

    rds.delete(FEED_CACHE_KEY)                    # сбрасываем кэш ленты
    return jsonify(status="deleted", post_id=post_id,
                   by=("admin" if is_admin and not is_author else "author")), 200


@app.get("/stats")
def stats():
    """Счётчик создан worker'ом (чтение из кэша)."""
    created = rds.get("stats:posts_created") or "0"
    return jsonify(posts_created_events=int(created)), 200


wait_for_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
