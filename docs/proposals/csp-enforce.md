# Доработка: CSP веб-интерфейса — из `Report-Only` в обязательную

**Решение владельца 2026-12-14:** спецификация принята.

Редакция 1 (2026-12-14, HEAD `99bedf8`). Основа: `docs/PLAN.md`, аудит 2026-11-26 («переход с `Report-Only` на обязательную политику не сделан»); `deploy/vps/Caddyfile` — сниппет `(web_csp)` и блок «4. Everything else».

## 0. Цель, границы, критерий

**Входит:** полная политика веб-интерфейса (`solindex.net`, интерфейс на `api.solindex.net`, `/developers`) становится обязательной (`Content-Security-Policy`) с тем же значением, что сейчас в `Content-Security-Policy-Report-Only`; страховка от «тихой» поломки — автоматическая сверка хэшей встроенных скриптов собранного `index.html` с политикой в `Caddyfile` (тест в CI и проверка в `update.sh` до переключения версии).

**Не входит:** ужесточение самой политики (убрать `style-src 'unsafe-inline'`, сузить `*.nasa.gov`), сбор отчётов о нарушениях (`report-to`), политики `/docs`, `/redoc` и API (уже обязательные), панель `stats.solindex.net`.

**Готово, когда:** на проде страницы интерфейса отдают обязательную политику, обход страниц во встроенном браузере не даёт нарушений, а изменение встроенного скрипта без правки хэша роняет CI и останавливает `update.sh` до переключения.

## 1. Факты

- Обход живого сайта 2026-12-14 (встроенный браузер, `securitypolicyviolation` + консоль): главная, страницы роверов (Perseverance, Curiosity, Spirit, Ingenuity), таймлайн, полёты, образцы, условия сола, фото, `/data`, `/search`, `/stats`, `/status`, `/keys`, `/keys/delete`, карта маршрута и «Photos near a point» с подложкой, 3D-модели Perseverance и Curiosity, `/developers`, 404 — **0 нарушений** `Report-Only`. Внешние хосты: `mars.nasa.gov`, `planetarydata.jpl.nasa.gov`, `assets.science.nasa.gov` — все разрешены политикой.
- Во встроенном `index.html` один встроенный скрипт (тема); его SHA-256 в сборке `99bedf8` совпадает с хэшем в политике. Автоматической сверки нет: после правки скрипта обязательная политика молча заблокирует его на проде.
- Тег Umami — внешний файл `/_s/s.js` того же источника, встроенных скриптов не добавляет.

## 2. Критерии приёмки

| № | Критерий (вход → результат) | Кто проверяет | Слой теста |
|---|---|---|---|
| AC-1 | `caddy adapt` для `deploy/vps/Caddyfile` → у ответов веб-интерфейса (`@csp_web` и страница при недоступном приложении `@page_down`) заголовок `Content-Security-Policy` с полным значением политики (`default-src 'self'; script-src 'self' 'sha256-…' 'wasm-unsafe-eval'; …; frame-ancestors 'none'`), заголовка `Content-Security-Policy-Report-Only` нет; политики `/api/*`, `/docs`, `/redoc` не изменились; `caddy validate` проходит | devops | — |
| AC-2 | `npm run build`, затем проверка (`frontend/scripts/check-csp.mjs` или тест vitest) → каждый встроенный `<script>` без `src` в `frontend/dist/**/*.html` имеет `'sha256-…'` в `script-src` политики `(web_csp)` из `deploy/vps/Caddyfile`; изменённый на один символ скрипт → проверка падает с именем файла и нужным хэшем; проверка входит в CI | frontend-qa | unit |
| AC-3 | `update.sh` на сборке, у которой хэш встроенного скрипта отсутствует в политике копируемого `Caddyfile` → `UPDATE FAILED at step: …` до переключения `www/current` и `APP_TAG`, старая версия продолжает работать; на исправной сборке → шаг проходит | devops | — |
| AC-4 | после выкладки: `curl -sI https://solindex.net/` и `https://api.solindex.net/rovers/curiosity` → `Content-Security-Policy` с полной политикой, без `Report-Only`; обход страниц из раздела 1 во встроенном браузере → 0 событий `securitypolicyviolation`, 3D-модель и подложка карты грузятся | тимлид | — |

## 3. Решения

1. Значение политики не меняется — только имя заголовка; ужесточение — отдельной задачей.
2. Хэши сверяются по собранным файлам, а не по исходнику: Vite может менять встроенный скрипт при сборке.
3. Проверка в `update.sh` — страховка на случай сборки в обход CI.

## 7. Задания ролям и общие имена

**Общие имена:** скрипт `frontend/scripts/check-csp.mjs` (без зависимостей: читает `deploy/vps/Caddyfile`, находит `script-src` в `(web_csp)`, сверяет хэши встроенных скриптов `frontend/dist/**/*.html`; код выхода 1 и сообщение с файлом и ожидаемым `'sha256-…'`), команда `npm run check:csp`.

- `frontend-dev`: `frontend/scripts/check-csp.mjs`, `npm run check:csp` в `package.json`; зона `frontend/` кроме тестов.
- `frontend-qa`: тест AC-2 на временных html и Caddyfile (верный хэш, изменённый скрипт, скрипт с `src` не учитывается); зона `frontend/tests/`.
- `devops`: AC-1 (`Caddyfile`: обязательный заголовок, комментарий блока 4), AC-3 (`update.sh`: шаг сверки до переключения — вызовом `node frontend/scripts/check-csp.mjs` в контейнере сборки фронтенда или эквивалентом на `sha256sum`/`openssl`), шаг `npm run check:csp` в `.github/workflows/ci.yml` после сборки фронтенда, строка в разделе 6 `deploy/README.md` и обновление раздела «Content-Security-Policy».
- `backend-dev`, `qa-engineer`, `designer`, `tech-writer`, `architect`, `data-engineer` — не участвуют.

## 8. Проверка и бюджет

- Команды: в `frontend/` — `npm run build`, `npm run check:csp`, `npm test`, `npm run lint`; `caddy adapt`/`validate` в контейнере образа из `compose.yml`.
- Ревью: `reviewer`; `security-reviewer` — один короткий круг (меняется заголовок безопасности).
- Выкладка — `/release` с «ок» владельца; AC-4 — после неё.
- Расход: `frontend-dev`, `frontend-qa`, `devops` — малые задания (порядок десятков тысяч токенов каждая), ревью — около 100 тыс.

## 9. Внешние запросы (для «ок» владельца)

Нет, кроме проверки AC-4 к нашему же сайту после выкладки.

## 10. Вопросы владельцу

Нет: перевод на обязательную политику — пункт аудита, уже согласованный.
