#!/usr/bin/env bash
# ============================================================
#  Этап 4. Демонстрация сегментации сетей и firewall.
#
#  Показывает:
#   1) разрешённые связи проходят (posts-service -> data-слой);
#   2) запрещённые связи НЕ проходят (frontend -> data-слой);
#   3) при отключении легитимного правила появляются ошибки
#      (posts-service отрезаем от data_net -> приложение ломается).
#
#  Запускать при поднятом стенде:  bash scripts/demo_network.sh
# ============================================================
set -u

DATA_NET="vks_data"

# проверка TCP-доступности host:port изнутри контейнера $1
check() {
  local container="$1" host="$2" port="$3"
  docker exec "$container" python -c "
import socket,sys
s=socket.socket(); s.settimeout(3)
try:
    s.connect(('$host',$port)); print('  [REACHABLE] $container -> $host:$port')
except Exception as e:
    print('  [BLOCKED  ] $container -> $host:$port  (%s)' % e)
" 2>/dev/null || echo "  [ERR] не удалось выполнить проверку в $container"
}

echo "=== Матрица сегментов ==="
echo "edge_net : gateway"
echo "app_net  : gateway, frontend, auth-service, posts-service"
echo "data_net : auth-service, posts-service, worker, postgres, redis, rabbitmq"
echo

echo "=== 1) РАЗРЕШЕНО: back-сервисы в слое данных ==="
check posts-service postgres 5432
check posts-service redis    6379
check posts-service rabbitmq 5672
check auth-service  postgres 5432
echo

echo "=== 2) ЗАПРЕЩЕНО: frontend не имеет доступа к слою данных ==="
check frontend postgres 5432
check frontend redis    6379
check frontend rabbitmq 5672
echo

echo "=== 3) Отключаем легитимное правило: posts-service <-> data_net ==="
echo "    docker network disconnect $DATA_NET posts-service"
docker network disconnect "$DATA_NET" posts-service
sleep 1
echo "    Теперь даже разрешённая ранее связь не проходит:"
check posts-service postgres 5432
echo "    -> запросы к ленте/создание постов будут завершаться ошибкой БД."
echo
echo "    Возвращаем правило обратно:"
echo "    docker network connect $DATA_NET posts-service"
docker network connect "$DATA_NET" posts-service
sleep 1
check posts-service postgres 5432
echo
echo "Готово. Это и есть контролируемая сетевая связность между компонентами."
