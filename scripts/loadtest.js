// ============================================================
//  Нагрузочный тест (Этап 6) — k6
//
//  20 виртуальных пользователей в течение 30 секунд шлют запросы
//  к ленте постов через балансировщик HAProxy. После теста на
//  странице статистики HAProxy (http://localhost:8404) видно,
//  как запросы распределились по трём копиям posts-service.
//
//  Запуск (из корня проекта):
//    Get-Content scripts/loadtest.js | docker run --rm -i --network vks_app grafana/k6 run -
// ============================================================
import http from 'k6/http';
import { check, sleep } from 'k6';

export const options = {
  vus: 20,            // 20 параллельных "пользователей"
  duration: '30s',    // в течение 30 секунд
  thresholds: {
    http_req_failed:   ['rate<0.01'],   // < 1% ошибок
    http_req_duration: ['p(95)<800'],   // 95% запросов быстрее 800 мс
  },
};

export default function () {
  // Идём через балансировщик HAProxy (он раскидает по копиям posts-service)
  const res = http.get('http://haproxy:8000/posts');
  check(res, { 'статус 200': (r) => r.status === 200 });
  sleep(0.1);
}
