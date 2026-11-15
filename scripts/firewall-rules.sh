#!/usr/bin/env bash
# ============================================================
#  Этап 4. Политика межсервисного доступа (firewall).
#
#  Система безопасности, контролирующая сетевую связь между
#  компонентами, реализована через СЕГМЕНТАЦИЮ docker-сетей:
#  контейнер видит только те контейнеры, с которыми делит сеть.
#  Между разными сетями трафик по умолчанию НЕ ходит (default deny).
#
#  Ниже — полный перечень правил (все правила в системе) и
#  команда для инспекции фактического состояния.
# ============================================================

cat <<'RULES'
ПОЛИТИКА ПО УМОЛЧАНИЮ: deny (запрет любого трафика между сегментами)

РАЗРЕШАЮЩИЕ ПРАВИЛА (allow):
  # Внешний периметр
  ALLOW client        -> gateway:80            (edge, публикуемый порт 8080)
  ALLOW gateway       -> frontend:8000         (app_net)

  # Слой приложения
  ALLOW frontend      -> auth-service:8000      (app_net)
  ALLOW frontend      -> posts-service:8000     (app_net)

  # Слой данных
  ALLOW auth-service  -> postgres:5432          (data_net)
  ALLOW auth-service  -> redis:6379             (data_net)
  ALLOW posts-service -> postgres:5432          (data_net)
  ALLOW posts-service -> redis:6379             (data_net)
  ALLOW posts-service -> rabbitmq:5672          (data_net)
  ALLOW worker        -> postgres:5432          (data_net)
  ALLOW worker        -> redis:6379             (data_net)
  ALLOW worker        -> rabbitmq:5672          (data_net)

ЗАПРЕЩАЮЩИЕ ПРАВИЛА (следствие default deny, проверяется в demo_network.sh):
  DENY  gateway       -> postgres/redis/rabbitmq   (gateway не в data_net)
  DENY  frontend      -> postgres/redis/rabbitmq   (frontend не в data_net)
  DENY  client(извне) -> auth/posts/postgres/...    (нет публикуемых портов)
RULES

echo
echo "=== Фактическая изоляция (членство контейнеров в сетях) ==="
for net in vks_edge vks_app vks_data; do
  echo "--- сеть $net ---"
  docker network inspect "$net" \
    --format '{{range .Containers}}{{.Name}} {{end}}' 2>/dev/null \
    || echo "(сеть не найдена — поднимите стенд)"
done

# ------------------------------------------------------------
#  Опционально: эквивалент на уровне хоста (nftables).
#  Docker уже обеспечивает изоляцию, этот блок — иллюстрация того,
#  как та же политика выглядела бы явными правилами пакетного фильтра.
#
#  table inet seg {
#    chain forward {
#      type filter hook forward priority 0; policy drop;   # default deny
#      iifname "vks_app"  oifname "vks_app"  accept
#      iifname "vks_data" oifname "vks_data" accept
#      ct state established,related accept
#    }
#  }
# ------------------------------------------------------------
