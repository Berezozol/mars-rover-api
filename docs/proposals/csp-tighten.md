# Доработка: строгая CSP (шаг 1 — Report-Only) и IP в логе ошибок Caddy

Редакция 1 (2026-12-14, HEAD `fa3eaac`). **Решение владельца 2026-12-14:** «Делай всё кроме 1го пункта» (пункты 2–4 списка «что дальше»). Основа: `docs/proposals/csp-enforce.md`, риски этапа 20 (лог ошибок Caddy хранит IP клиента).

## 0. Цель, границы, критерий

**Входит:**
1. Рядом с действующей обязательной политикой веб-интерфейса отправляется кандидат в режиме `Content-Security-Policy-Report-Only`: `style-src 'self'` (без `'unsafe-inline'`) и `img-src` с перечнем хостов вместо `https://*.nasa.gov`. Остальные директивы те же.
2. Логгер Caddy по умолчанию (записи `http.handlers.reverse_proxy`, `http.log.error`) не пишет `request>remote_ip`, `request>client_ip`, `request>remote_port`.

**Не входит:** перевод кандидата в обязательный режим — только после обхода сайта с кандидатом (шаг 2, отдельный «ок»); `report-to`; журнал доступа (IP там остаётся, кроме путей ключей).

**Готово, когда:** на проде видны оба заголовка, обход страниц даёт список нарушений кандидата (или пустой), в логе ошибок Caddy нет адресов клиентов.

## 1. Факты

- Хосты картинок в базе прода (все 4 поля `img_*`): `mars.nasa.gov` — 3,04 млн, `mars.jpl.nasa.gov` — 0,53 млн, `planetarydata.jpl.nasa.gov` — 0,34 млн. Полные кадры Spirit и Opportunity идут через наш конвертер на `api.solindex.net`.
- Стили фронтенда задаются через `style={…}` (CSSOM), их `style-src` не блокирует. Неизвестно для просмотрщика 3D (`@google/model-viewer`, Lit) — он может вставлять `<style>`. Поэтому сначала Report-Only.
- За 72 ч в логе Caddy 462 записи `http.handlers.reverse_proxy` («aborting with incomplete response») с полями `request.remote_ip`, `client_ip`, `remote_port`.

## 2. Критерии приёмки

| № | Критерий (вход → результат) | Кто проверяет | Слой теста |
|---|---|---|---|
| AC-1 | `caddy adapt` → в `(web_csp)` обязательный заголовок не изменился; добавлен `Content-Security-Policy-Report-Only` = обязательная политика, где `style-src 'self'` и `img-src 'self' data: blob: https://api.solindex.net https://mars.nasa.gov https://mars.jpl.nasa.gov https://planetarydata.jpl.nasa.gov`; `npm run check:csp` по-прежнему проверяет обязательный заголовок и проходит; `caddy validate` проходит | devops | — |
| AC-2 | `caddy adapt` → фильтр логгера по умолчанию удаляет `request>remote_ip`, `request>client_ip`, `request>remote_port`; журнал доступа не изменился | devops | — |
| AC-3 | после выкладки: `curl -sI https://solindex.net/` → оба заголовка; обход страниц из `csp-enforce.md` (раздел 1) с 3D-моделью и картой → список нарушений кандидата записан в этот файл (раздел 3) | тимлид | — |
| AC-4 | после выкладки: новые записи `http.handlers.reverse_proxy` в `docker compose logs caddy` без `remote_ip`, `client_ip`, `remote_port` | тимлид | — |

## 3. Итог обхода (заполняется после AC-3)

Выкладка `7e68dd2` (2026-12-14), оба заголовка на `/` есть. Обход во встроенном браузере (слушатель `securitypolicyviolation`, SPA-переходы): главная, роверы (Perseverance, Curiosity, Spirit, Ingenuity), карта маршрута и «Photos near a point», поиск, статистика, статус, ключи, удаление ключа, `/data`, таймлайн, фото, 404.

- `img-src` с тремя хостами — **0 нарушений** (снимки всех роверов, подложка карты, превью).
- `style-src 'self'` — **2 источника нарушений:**
  1. 3D-просмотрщик: `style-src-elem`, `inline`, из `assets/model-viewer-*.js` (вставляет `<style>`);
  2. `/developers`: в странице один встроенный `<style>` (отдаёт приложение).
- AC-4: за 15 минут после выкладки записей `reverse_proxy`/`http.log.error` не было — проверить на следующих записях.
- AC-4 подтверждён 2026-12-15: за 18 ч в `docker compose logs caddy` 131 запись `http.handlers.reverse_proxy` (`aborting with incomplete response`), ни в одной нет `remote_ip`, `client_ip`, `remote_port`; записей `http.log.error` и `handshake error from` — 0.

## 7. Задания ролям

- `devops`: AC-1, AC-2 в `deploy/vps/Caddyfile`, строки в разделах 6 и 10 `deploy/README.md`.
- Остальные роли не участвуют.

## 8. Проверка и бюджет

`caddy adapt`/`validate` в закреплённом образе, `npm run check:csp`; ревью — `security-reviewer` (один короткий круг). Выкладка — `/release` с «ок» владельца. Расход — малый.

## 9. Внешние запросы (для «ок» владельца)

Нет, кроме проверок нашего сайта после выкладки.

## 10. Вопросы владельцу

Нет.
