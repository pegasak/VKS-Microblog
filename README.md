# VKS Microblog

Мини-блог (лента постов) в микросервисной архитектуре. Проект по курсу
«Безопасность высоконагруженных систем»: несколько сервисов, база данных,
кэш и брокер сообщений, с сегментацией сетей, балансировкой нагрузки,
встроенными мерами защиты, WAF и подсистемами технического мониторинга и
мониторинга информационной безопасности.

---

## Архитектура

```
                    ┌─────────────── edge_net (DMZ) ───────────────┐
 HTTPS :8443  ───►  │  gateway (nginx): TLS, WAF, ACL              │
  HTTP :8088  ─┐    └───────────────┬──────────────────────────────┘
   (→ HTTPS)   │                    │  app_net
        ┌──────┴────────────────────┼───────────────────────────┐
        │                           │                            │
   ┌────▼─────┐              ┌───────▼───────┐           ┌────────▼───────┐
   │ frontend │─────────────►│ auth-service  │     ┌────►│   haproxy      │
   │ (Flask)  │   app_net    │ (Flask, JWT)  │     │     │ (балансировщик)│
   └──────────┘              └───────┬───────┘     │     └───────┬────────┘
                                     │  data_net   │   round-robin│ ×3
                                     │             │     ┌────────▼───────┐
                                     │             └─────│ posts-service  │
                                     │                   │ (Flask) ×3     │
        ┌────────────────────────────┼──────────────────┴───┬────────┬───┐
        │                            │                       │        │   │
   ┌────▼─────┐   ┌────────┐   ┌─────▼─────┐          ┌──────▼─┐  ┌───▼───┐│
   │ postgres │   │ redis  │   │ rabbitmq  │◄─────────│ worker │  │  ...  ││
   │  (БД)    │   │ (кэш)  │   │ (брокер)  │ consume  │ (фон)  │  │       ││
   └──────────┘   └────────┘   └───────────┘          └────────┘  └───────┘│
        └─────────────────────── data_net ──────────────────────────────── ┘
```

| Сервис          | Технология    | Роль                                                        | Сети        |
|-----------------|---------------|-------------------------------------------------------------|-------------|
| `gateway`       | nginx         | единая точка входа, reverse-proxy, TLS, WAF, ACL            | edge, app   |
| `frontend`      | Flask + Jinja | веб-интерфейс, обращается к back-сервисам по HTTP           | app         |
| `auth-service`  | Flask + JWT   | регистрация, вход, выдача и проверка токенов, сессии в Redis, RBAC | app, data   |
| `haproxy`       | HAProxy       | балансировка запросов к репликам posts-service (round-robin) | app         |
| `posts-service` | Flask         | CRUD постов, кэш ленты, публикация событий; запускается в 3 репликах | app, data   |
| `worker`        | Python + pika | консьюмер брокера: пишет события в БД и счётчик в кэш       | data        |
| `postgres`      | PostgreSQL 16 | хранение пользователей, постов, событий                     | data        |
| `redis`         | Redis 7       | кэш ленты и хранилище активных сессий                       | data        |
| `rabbitmq`      | RabbitMQ 3.13 | брокер сообщений (очередь `post.events`, quorum)            | data        |

### Наблюдаемость (отдельные compose-стенды)

| Сервис                | Технология       | Роль                                                 |
|-----------------------|------------------|------------------------------------------------------|
| `prometheus`          | Prometheus       | сбор метрик всех систем (pull по `/metrics`)         |
| `grafana`             | Grafana          | визуализация метрик, дашборды                         |
| `node-exporter`       | node_exporter    | метрики Linux-хоста (CPU, память, диск, сеть)         |
| `postgres-exporter`   | postgres_exporter| метрики PostgreSQL                                    |
| `redis-exporter`      | redis_exporter   | метрики Redis                                         |
| `nginx-exporter`      | nginx-exporter   | метрики nginx (через `stub_status`)                  |
| `graylog`             | Graylog          | SIEM: приём, хранение и поиск логов, алерты           |
| `opensearch`          | OpenSearch       | хранилище и полнотекстовый поиск логов                |
| `mongodb`             | MongoDB          | хранение настроек Graylog                             |

---

## Быстрый старт

Требования: **Docker** и **Docker Compose**.

### Базовый стенд (приложение)

```bash
git clone https://github.com/pegasak/VKS-Microblog.git
cd vks-microblog
docker compose up -d --build --scale posts-service=3
```

Перед запуском с TLS сгенерируйте самоподписанный сертификат (не хранится в
репозитории):

```powershell
./scripts/gen-certs.ps1
```

### Полный стенд (приложение + мониторинг + SIEM)

```bash
docker compose -f docker-compose.yml -f docker-compose.monitoring.yml \
               -f docker-compose.siem.yml -f docker-compose.logging.yml \
               up -d --scale posts-service=3
```

Адреса после запуска:

| Назначение                | Адрес                      |
|---------------------------|----------------------------|
| Приложение (HTTPS)        | https://localhost:8443     |
| Приложение (HTTP → HTTPS) | http://localhost:8088      |
| Статистика HAProxy        | http://localhost:8404      |
| Prometheus                | http://localhost:9090      |
| Grafana                   | http://localhost:3000      |
| Graylog                   | http://localhost:9000      |
| Панель RabbitMQ           | http://localhost:15672     |

Проверка работы приложения:
1. Регистрация (`/register`) и вход (`/login`).
2. Создание поста (`/new`) — пост появляется в ленте на главной.
3. Счётчик «Событий post.created обработано worker'ом» увеличивается —
   событие прошло цепочку `posts-service → RabbitMQ → worker → БД/кэш`.
4. Бейдж «кэш: HIT/MISS» показывает, отдана ли лента из Redis.

Остановить и удалить данные:
```bash
docker compose down -v
```

---

## Компоненты по этапам

**Микросервисы и инфраструктура.** Отдельные сервисы для фронтенда
(`frontend`), бэкенда (`auth-service`, `posts-service`) и фоновых действий
(`worker`). Вся система поднимается одной командой через `docker-compose.yml`.
Поднимаются база данных (`postgres`), кэш (`redis`) и брокер (`rabbitmq`).

**Работа с БД, кэшем и брокером.**
- **PostgreSQL** — операции `insert/select/update/delete` в `auth-service` и
  `posts-service`; схема БД в [`db/schema.sql`](db/schema.sql).
- **Redis** — кэш ленты с TTL и хранилище активных сессий.
- **RabbitMQ** — `posts-service` публикует событие `post.created` (producer),
  `worker` потребляет его (consumer) и записывает в таблицу `events`.

**Сегментация сетей.** Три сегмента: `edge_net`, `app_net`, `data_net`.
`frontend` и `gateway` не входят в `data_net` и не имеют прямого доступа к
БД, кэшу и брокеру.

**Надёжность и отказоустойчивость** — см. [`ha/README.md`](ha/README.md):
репликация PostgreSQL (master/standby) с переключением, кластер RabbitMQ
с quorum-очередями, резервное копирование и восстановление
(`scripts/backup.sh`, `scripts/restore.sh`), параметры обслуживания
(MTBF, MTTR, SLO, RPO, RTO).

**Балансировка нагрузки.** `posts-service` запускается в трёх репликах; перед
ними стоит `haproxy`, распределяющий запросы по алгоритму round-robin
([`haproxy/haproxy.cfg`](haproxy/haproxy.cfg)). Нагрузочное тестирование —
скрипт [`scripts/loadtest.js`](scripts/loadtest.js) (k6).

**Встроенные меры защиты (на `gateway`, [`gateway/nginx.conf`](gateway/nginx.conf)).**
- **RBAC** — роли `user`/`admin` в JWT; админские операции доступны только роли
  `admin` (например, `auth-service` → `/admin/users`).
- **ACL** — ограничение обработки запросов по IP (директивы `allow`/`deny`).
- **TLS** — весь внешний трафик по HTTPS (порт 8443), HTTP редиректится на
  HTTPS; процедура отзыва и замены сертификатов — в
  [`docs/tls-rotation.md`](docs/tls-rotation.md).

**WAF (на `gateway`).** Ограничение частоты запросов (не более 10 в минуту с
одного IP → 429), блокировка SQL-инъекций по сигнатуре в query string (403),
блокировка сканеров по User-Agent (403).

**Технический мониторинг.** `prometheus` собирает встроенные метрики всех
систем (Linux-хост, PostgreSQL, Redis, nginx, HAProxy, RabbitMQ) через
экспортёры, а также собственные прикладные метрики `auth-service`
(`app_login_attempts_total`, `app_registrations_total`). `grafana`
визуализирует их на дашборде
([`monitoring/`](monitoring/), `docker-compose.monitoring.yml`).

**Мониторинг ИБ (SIEM).** Логи всех контейнеров отправляются в `graylog`
(драйвер логирования `gelf`, `docker-compose.logging.yml`); хранение и поиск —
в `opensearch`, настройки — в `mongodb`. Настроены правила-события:
предупреждение о подозрительной активности (отказы 401/403) и уведомление о
сбое (ошибки уровня ERROR в логах). Стенд — `docker-compose.siem.yml`.

---

## Безопасность

Реализованные меры:
- весь внешний трафик по TLS (HTTPS), HTTP редиректится на HTTPS;
- WAF на входном nginx: ограничение частоты запросов, блокировка SQL-инъекций и
  вредоносных User-Agent;
- RBAC: ролевое разграничение доступа (роли `user`/`admin` в JWT);
- ACL: ограничение доступа по IP-адресам;
- запросы к БД параметризованы (`psycopg2`, плейсхолдеры `%s`) —
  пользовательский ввод не склеивается в текст SQL-запроса;
- пароли хранятся в виде pbkdf2-хэшей (`werkzeug.security`);
- аутентификация по JWT (HS256), активные сессии — в Redis, что позволяет
  `logout` отзывать токен досрочно;
- cookie с флагами `HttpOnly` и `SameSite=Lax`;
- сетевая изоляция: слой данных вынесен в отдельный сегмент `data_net`,
  недоступный напрямую из сегмента фронтенда и внешнего периметра;
- приватный ключ TLS (`gateway/certs/`) не хранится в репозитории и
  генерируется локально.

---

## Структура репозитория

```
vks-microblog/
├── docker-compose.yml             # основной стенд (приложение)
├── docker-compose.monitoring.yml  # Prometheus + Grafana + экспортёры
├── docker-compose.siem.yml        # Graylog + OpenSearch + MongoDB
├── docker-compose.logging.yml     # перенаправление логов в Graylog (gelf)
├── db/
│   └── schema.sql                 # схема БД
├── gateway/                       # nginx — точка входа (TLS, WAF, ACL)
├── frontend/                      # веб-интерфейс (Flask)
├── auth-service/                  # аутентификация, JWT, RBAC, метрики
├── posts-service/                 # лента, кэш, публикация событий
├── worker/                        # консьюмер брокера
├── haproxy/                       # конфиг балансировщика
├── monitoring/                    # prometheus.yml, дашборды и провижининг Grafana
├── scripts/                       # демо-скрипты, бэкап/восстановление, генерация сертов, k6
├── docs/                          # процедура ротации сертификатов
└── ha/                            # стенды отказоустойчивости + инструкции
```

---

## Учётные данные по умолчанию

| Назначение    | Логин    | Пароль         |
|---------------|----------|----------------|
| Админ-аккаунт | `Kirill` | `Admin123!`    |
| RabbitMQ      | `app`    | `app_password` |
| PostgreSQL    | `app`    | `app_password` |
| Grafana       | `admin`  | `admin`        |
| Graylog       | `admin`  | `admin`        |

Значения заданы для локального запуска.
