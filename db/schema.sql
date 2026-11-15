-- ============================================================
--  VKS Microblog — схема базы данных (Этап 3)
--  СУБД: PostgreSQL
--  Файл подключается автоматически при первом старте контейнера
--  через /docker-entrypoint-initdb.d/.
--
--  Начальные данные (админ Kirill + приветственный пост)
--  создаёт auth-service при старте — там пароль хэшируется
--  корректно (pbkdf2), а не задаётся строкой в SQL.
-- ============================================================

-- Пользователи приложения
CREATE TABLE IF NOT EXISTS users (
    id            SERIAL PRIMARY KEY,
    username      VARCHAR(64)  NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,                 -- храним только хэш (pbkdf2)
    role          VARCHAR(16)  NOT NULL DEFAULT 'user',  -- 'user' | 'admin'
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Посты ленты
CREATE TABLE IF NOT EXISTS posts (
    id         SERIAL PRIMARY KEY,
    author_id  INTEGER      NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title      VARCHAR(200) NOT NULL,
    body       TEXT         NOT NULL,
    created_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_posts_created_at ON posts (created_at DESC);

-- Журнал событий, который наполняет worker, читая сообщения из RabbitMQ.
-- Показывает, что консьюмер брокера умеет писать в БД.
CREATE TABLE IF NOT EXISTS events (
    id         SERIAL PRIMARY KEY,
    type       VARCHAR(64) NOT NULL,
    payload    JSONB       NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
