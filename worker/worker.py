"""
worker — фоновый микросервис-консьюмер (Этап 3).

Читает сообщения из RabbitMQ (очередь post.events) и на каждое:
  * пишет запись в таблицу events (PostgreSQL)  -> consumer умеет писать в БД;
  * увеличивает счётчик stats:posts_created (Redis) -> запись в кэш.

Устойчивость: бесконечный цикл переподключения — если брокер/БД
перезапустились (Этап 5), worker сам восстанавливает соединение.
"""
import os
import json
import time
import logging

import pika
import psycopg2
import redis

logging.basicConfig(level=logging.INFO, format="%(asctime)s worker %(levelname)s %(message)s")
log = logging.getLogger("worker")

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

rds = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)


def db_connect():
    return psycopg2.connect(host=PG_HOST, port=PG_PORT, dbname=PG_DB,
                            user=PG_USER, password=PG_PASS)


def handle_message(body: bytes):
    msg = json.loads(body)
    etype = msg.get("type", "unknown")
    payload = msg.get("payload", {})
    # запись события в БД (параметризованный запрос)
    conn = db_connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO events (type, payload) VALUES (%s, %s)",
                (etype, json.dumps(payload)),
            )
    finally:
        conn.close()
    # счётчик в кэше
    if etype == "post.created":
        rds.incr("stats:posts_created")
    log.info("Обработано событие %s: %s", etype, payload)


def consume_loop():
    creds = pika.PlainCredentials(RABBIT_USER, RABBIT_PASS)
    params = pika.ConnectionParameters(host=RABBIT_HOST, port=RABBIT_PORT,
                                       credentials=creds,
                                       heartbeat=30,
                                       connection_attempts=10, retry_delay=3)
    conn = pika.BlockingConnection(params)
    ch = conn.channel()
    ch.queue_declare(queue=QUEUE_NAME, durable=True,
                     arguments={"x-queue-type": "quorum"})
    ch.basic_qos(prefetch_count=10)

    def on_message(channel, method, properties, body):
        try:
            handle_message(body)
            channel.basic_ack(delivery_tag=method.delivery_tag)
        except Exception as e:  # noqa: BLE001
            log.error("Ошибка обработки, requeue: %s", e)
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
            time.sleep(1)

    ch.basic_consume(queue=QUEUE_NAME, on_message_callback=on_message)
    log.info("Жду сообщения из очереди %s ...", QUEUE_NAME)
    ch.start_consuming()


def main():
    while True:
        try:
            consume_loop()
        except Exception as e:  # noqa: BLE001 — переподключаемся при любом сбое
            log.warning("Соединение потеряно (%s). Переподключение через 5с...", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
