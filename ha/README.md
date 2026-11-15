# Этап 5 — Отказоустойчивость и надёжность

Здесь собраны отдельные стенды для демонстрации отказоустойчивости СУБД
и брокера сообщений, скрипты резервного копирования, а также параметры
обслуживания (MTBF, MTTR, SLO) с обоснованием.

---

## 1. Репликация PostgreSQL (master → standby) и переключение

### Запуск стенда
```bash
docker compose -f ha/docker-compose.pg-ha.yml up -d
```
- `postgres-primary` — ведущий узел, доступен на `localhost:5433`
- `postgres-standby` — реплика (hot standby, только чтение), `localhost:5434`

### Проверка репликации
```bash
# на primary видно подключённую реплику:
docker exec -it postgres-primary psql -U app -d microblog -c \
  "SELECT client_addr, state, sync_state FROM pg_stat_replication;"

# пишем на primary:
docker exec -it postgres-primary psql -U app -d microblog -c \
  "CREATE TABLE IF NOT EXISTS repl_test(x int); INSERT INTO repl_test VALUES (42);"

# читаем на standby — данные уже приехали:
docker exec -it postgres-standby psql -U app -d microblog -c "SELECT * FROM repl_test;"

# попытка записи на standby завершится ошибкой (read-only) — это и есть реплика:
docker exec -it postgres-standby psql -U app -d microblog -c "INSERT INTO repl_test VALUES (1);"
```

### Сценарий отказа master и переключение на standby
```bash
# 1) имитируем аварию primary:
docker compose -f ha/docker-compose.pg-ha.yml stop postgres-primary

# 2) повышаем standby до нового master (promote):
docker exec postgres-standby pg_ctl -D /bitnami/postgresql/data promote

# 3) теперь бывший standby принимает запись:
docker exec -it postgres-standby psql -U app -d microblog -c \
  "INSERT INTO repl_test VALUES (100); SELECT * FROM repl_test;"
```
После починки старый primary возвращается в кластер уже как standby
(re-basebackup с нового master).

---

## 2. Кластер RabbitMQ (2 узла) + quorum-очереди

### Запуск
```bash
docker compose -f ha/docker-compose.rabbitmq-ha.yml up -d
```
Панель управления: http://localhost:15673 (app / app_password)

### Проверка кластера и устойчивости
```bash
# статус кластера — видно оба узла:
docker exec rabbit-node1 rabbitmqctl cluster_status

# создаём quorum-очередь (реплицируется на оба узла):
docker exec rabbit-node1 rabbitmqadmin -u app -p app_password \
  declare queue name=demo durable=true arguments='{"x-queue-type":"quorum"}'

# публикуем сообщение:
docker exec rabbit-node1 rabbitmqadmin -u app -p app_password \
  publish routing_key=demo payload='hello-ha'

# имитируем падение одного узла:
docker compose -f ha/docker-compose.rabbitmq-ha.yml stop rabbit-node2

# очередь и сообщение остаются доступны на оставшемся узле:
docker exec rabbit-node1 rabbitmqctl list_queues name type messages
```
Quorum-очередь продолжает работать, пока доступно большинство узлов,
и не теряет подтверждённые (persistent) сообщения.

> В основном приложении (`posts-service`, `worker`) очередь `post.events`
> уже объявлена как `quorum` и сообщения публикуются как persistent
> (`delivery_mode=2`), поэтому код приложения менять для кластера не нужно.

---

## 3. Резервное копирование и восстановление

На основном стенде (`docker compose up`):
```bash
bash scripts/backup.sh                                  # создаёт backups/microblog_<ts>.dump
bash scripts/restore.sh backups/microblog_<ts>.dump     # восстанавливает из дампа
```
Формат — `pg_dump -F c` (custom), восстановление `pg_restore --clean --if-exists`.
Рекомендуемая периодичность для учебного стенда: ежедневный полный дамп →
**RPO ≈ 24 ч** (максимально теряемые данные). Для продакшена дополняется
непрерывной архивацией WAL (PITR), что снижает RPO до секунд.

---

## 4. Параметры обслуживания (MTBF / MTTR / SLO)

Термины:
- **MTBF** (Mean Time Between Failures) — среднее время между отказами.
- **MTTR** (Mean Time To Repair) — среднее время восстановления.
- **SLO** (Service Level Objective) — целевой уровень доступности.
- **RPO/RTO** — допустимая потеря данных / допустимое время простоя.

| Компонент        | MTBF (оценка) | MTTR (оценка)        | Как достигается низкий MTTR                        |
|------------------|---------------|----------------------|---------------------------------------------------|
| PostgreSQL       | ~30 сут       | ~1–2 мин             | hot standby + promote (переключение без дампа)     |
| RabbitMQ         | ~30 сут       | ~10–30 с             | кластер 2 узла, quorum-очереди, авто-reconnect     |
| Redis (кэш)      | ~60 сут       | ~5 с                 | кэш не критичен: промах → чтение из БД             |
| Stateless-сервис | ~30 сут       | ~5–10 с              | рестарт контейнера (`restart: unless-stopped`)     |

### Расчёт целевого SLO
Доступность компонента: `A = MTBF / (MTBF + MTTR)`.

Для PostgreSQL: MTBF = 30 сут = 43200 мин, MTTR = 2 мин →
`A = 43200 / 43202 ≈ 0.99995` (99.995%).

Для приложения в целом (последовательная зависимость от БД, брокера и
stateless-сервисов) перемножаем доступности компонентов и закладываем
запас на незапланированные простои. **Целевой SLO = 99.5% в месяц.**

- Допустимый простой при 99.5%/мес: `30 сут × 0.5% ≈ 3 ч 39 мин` в месяц
  (**error budget** — бюджет ошибок).
- **RTO** (цель восстановления) = 5 мин: укладываемся за счёт promote standby
  и рестарта stateless-сервисов.
- **RPO** (цель по потере данных) = 24 ч на логических дампах; снижается до
  секунд при включении PITR (архивация WAL).

### Обоснование выбранных значений
- SLO 99.5% (а не 99.99%) — реалистичная цель для учебного стенда на одном
  хосте: четыре «девятки» требуют мультизонального размещения и дублирования
  сети/питания, что выходит за рамки проекта.
- MTTR в минутах достигается тем, что все критичные компоненты имеют резерв
  (standby БД, второй узел брокера) и переключение не требует восстановления
  из бэкапа — бэкап остаётся «последней линией обороны» (катастрофа, потеря
  обоих узлов).
- Бюджет ошибок 3 ч 39 мин/мес используется на плановые работы (обновления,
  миграции схемы) и как сигнал: если он исчерпан — приостанавливаем изменения
  и занимаемся стабилизацией.
