# Фронтенд: решения владельца 2026-11-30 (вопросы 2–7 сводки ревью)

Редакция 1 (2026-11-30, HEAD `32f8462`, миграции не затрагиваются). Основа: `docs/reviews/2026-11-26-frontend-summary.md`, раздел «Решения владельца 2026-11-30» (пункты 2–7); `docs/proposals/site-404.md` (раздел 6 «Формат `routes.json`», AC-9, «Общие имена»); контракт `POST /api/v2/account/deletion-preview` — `docs/API.md` (утверждён владельцем, серверная часть на master: `5ad233f`, `0dcc616`, `app/api/frontend.py`).

## 0. Цель, границы, критерий

**Цель:** выполнить во фронтенде шесть решений владельца: единые плитки снимков, честный масштаб радиации по умолчанию, одна подсказка «API» вместо россыпи строк, выделение без боковых полос, файл маршрутов для настоящего `404` и маска адреса перед удалением данных.

**Входит:**
- плитки снимков — единая сетка 4:3, кадр целиком (AC-1);
- радиация — «Fit to the range» по умолчанию (AC-2);
- строки `API: GET …` — одна сворачиваемая подсказка на экран данных, без строк в потоке ключей и пустых состояниях (AC-3);
- выделение без полос 3–4 px слева (AC-4);
- выпуск `dist/routes.json` из таблицы `matchRoute` (AC-5, AC-6 — это AC-9 `site-404.md`);
- `/keys/delete`: маска адреса до подтверждения (AC-7, AC-8).

**Не входит:**
- серверная часть `404` (`app/`, на master) и `Caddyfile` (`devops`);
- пакеты 6 «Касание» и 7 «Отчёт по солу, второй круг»;
- макеты `design/` (расхождение `design/NOTES.md:31` «4:3 с обрезкой» → «4:3 целиком» — сообщается `designer`, не правится здесь);
- `frontend/package.json` и `package-lock.json` (сессия зависимостей).

**Готово, когда:**
- AC-1…AC-8 выполнены, vitest и e2e (с axe) зелёные, прежние тесты не ослаблены;
- `npm run build` кладёт `dist/routes.json`, его принимает `load_route_table` из `app/api/frontend.py`;
- `reviewer` без открытых замечаний (плюс `security-reviewer` — поток удаления и `routes.json` публичны);
- живая проверка на `localhost:8000`, 375 и 1280 px, обе темы;
- `/design-review` Photos (сетка заметно меняется).

## 2. Критерии приёмки

| № | Критерий (вход → результат) | Кто проверяет | Слой теста |
|---|---|---|---|
| AC-1 | Сетки снимков (Photos `/rovers/perseverance?sol=…`, `/rovers/curiosity?sol=344`, Search, «Photos near a point», вкладка снимков Samples) → у каждой плитки `.thumb` соотношение сторон 4:3 (±1 px) независимо от `width/height` кадра и от загруженного изображения; `img` внутри — `object-fit: contain` на нейтральном фоне (токен), ничего не обрезано и не растянуто; страница снимка `/photos/{id}` по-прежнему показывает кадр в собственных пропорциях. AC-4 пакета 5 (низ первой строки ≤ 800 px на 1280 у Curiosity sol 344) выполняется. | frontend-qa, тимлид | компонент + e2e |
| AC-2 | `/data/radiation` при первом заходе (без сохранённого выбора) → режим шкалы «Fit to the range», подпись «scale fitted to the range»; выбор «Auto» и «From zero» по-прежнему доступен и работает; если режим хранится в адресе или в состоянии страницы, явный выбор пользователя сохраняется как раньше. | frontend-qa | компонент |
| AC-3 | Все экраны сайта, строки с `GET /api/v2…` (класс `.api-line`, `span.api` в карточке последней позиции и подобные) → (а) нет в потоке ключей (`/keys`, `/keys/confirm`, `/keys/manage`, `/keys/delete`) и нет внутри пустых состояний и ошибок; (б) на каждом экране данных (Photos, Timeline, карта обоих режимов, Samples, Flights, Search, Stats, страница снимка) ровно одна подсказка `details.api-hint` с `summary` «API», свёрнутая по умолчанию, внутри — те же адреса запросов, что были на экране (с текущими параметрами там, где они были); (в) экраны `/data/*` сохраняют блок API в «About this data» (это и есть их подсказка), отдельной `details.api-hint` не получают; главная — прежний блок «API v2» для разработчиков. | frontend-qa, тимлид | компонент + e2e |
| AC-4 | Карта, `/data/*`, панели фильтров, таблица солов с выделенной строкой, обе темы → вычисленный `border-left-width` ≥ 3 px с цветом, отличным от остальных сторон рамки, и `box-shadow` вида `inset 3px 0 0` отсутствуют у: `.latest-pos` (карта), `.source` (Data), `.smp-card` и `.smp-card-apx` (карта), `.filters-panel .note`, `.note.warn`, `table.sol-table tr.hl th`. Выделение передано фоном (`--accent-soft`, `--warn-soft`, `--surface-2`) или полной рамкой одного цвета; приблизительная проба (`.smp-card-apx`) по-прежнему отличима от точной (например, пунктирная полная рамка). Контраст текста в обеих темах ≥ 4.5:1. | frontend-qa, тимлид | e2e |
| AC-5 | `npm run build` → файл `frontend/dist/routes.json`: `{"version": 1, "routes": [...], "params": {...}}` ровно по разделу 6 `site-404.md` (17 шаблонов, параметры `rover` `{"kind":"rover"}`, `sol` с `pattern` и `max` 2147483647, `photo_id` с `pattern`, `data_set` с `enum`), сформирован из той же таблицы, которую использует `matchRoute` (не отдельный список). | frontend-qa | unit |
| AC-6 | Для каждого пути набора AC-1…AC-4 `site-404.md` — 200: `/rovers/curiosity/sols/1000/conditions`, `/photos/1`, `/data/weather`, `/keys/delete`, `/search/`, `//search`, `/rovers/%63uriosity`, `/rovers/Curiosity`; notfound: `/nope`, `/rovers`, `/rovers/curiosity/nope`, `/photos/abc`, `/photos/0`, `/rovers/curiosity/sols/-1/conditions`, `/rovers/curiosity/sols/2147483648/conditions`, `/data/nope`, `/keys/nope`, `/search/extra`, `/Search` → решение по `dist/routes.json` (по правилам раздела 6: пустые части отброшены, части декодированы, литералы с учётом регистра, `rover` — любой известный без учёта регистра) совпадает с `matchRoute(path).name !== "notfound"`; поведение `matchRoute` на всех прежних тестах не меняется. | frontend-qa | unit |
| AC-7 | `/keys/delete#token=T` (действующий токен) → до показа кнопки подтверждения страница делает `POST /api/v2/account/deletion-preview` с телом `{"token":"T"}` и показывает «… u***@example.org …» (маску из ответа как текст) рядом с кнопкой; токен не попадает в адрес, журнал браузера и заголовок `Referer`; сама кнопка по-прежнему шлёт `deletion-confirm` только по нажатию. | frontend-qa | компонент + e2e |
| AC-8 | Ответ `deletion-preview` `400 invalid_token` или `422` → то же состояние «ссылка недействительна», что и сейчас при отказе `deletion-confirm` (он тоже считает 400 и 422 недействительной ссылкой; поправка по `security-reviewer`), кнопки удаления нет; сетевая ошибка, `5xx`, `413/415` → кнопка подтверждения доступна, маски нет, короткое пояснение «Couldn't check the address for this link» без кода ошибки; пока запрос идёт — состояние загрузки, кнопка недоступна. | frontend-qa | компонент |

## 3. Решения

1. **Плитки.** `Thumb` всегда даёт коробку 4:3 (`aspect-ratio: 4 / 3`), `img` — `width: 100%; height: 100%; object-fit: contain` на фоне токена (`--surface-2` или новый нейтральный `--thumb-bg` в обеих темах). Ветка `thumb-whole` и подбор пропорций по `width/height` из плитки уходят; `thumbRatio` остаётся, если используется вне плиток, иначе удаляется. Атрибуты `width`/`height` у `img` — 320×240.
2. **Радиация.** В `DataRadiation.tsx` начальное значение `mode` — `"fit"`; порядок опций не меняется.
3. **Подсказка «API».** Новый компонент `components/ApiHint.tsx`: `<details class="api-hint"><summary>API</summary>…строки <code>…</code>…</details>`, по одному на экран данных, в конце основного содержимого (там, где сейчас `.api-line`). Строки из `KeysManage.tsx`, из пустых состояний и ошибок (например, карта без данных о местоположении, `RouteMap.tsx` ~316) и `span.api` в `LatestPosition` (`RouteMap.tsx:189`) переходят в подсказку экрана или удаляются, если экран не данных. Страница снимка: блок с `GET /api/v2/photos/{id}` становится той же подсказкой. Блок API в `DataAbout` и «API v2» на главной не трогаются.
4. **Выделение без полос.** `.latest-pos` — фон `--surface-2` (или `--accent-soft`) без `border-left`; `.source` — полная рамка `--border` и фон `--surface-2`; `.smp-card` — полная рамка цвета `--map-sample`, `.smp-card-apx` — та же рамка пунктиром; `.filters-panel .note` — фон `--surface-2` с отступом вместо полосы; `.note.warn` — фон `--warn-soft`; `table.sol-table tr.hl th` — без `box-shadow`, выделение строки фоном `--accent-soft` (уже есть) плюс полужирный номер сола или полная рамка строки. Новые цвета — только токены.
5. **Таблица маршрутов.** Новый модуль без зависимостей от DOM, `src/routeTable.ts`: массив шаблонов (`"/rovers/{rover}/sols/{sol}/conditions"` и т. д., каждый с именем маршрута `RouteMatch`) и `params` в формате раздела 6. `matchRoute` переписывается так, чтобы разбирать путь по этой таблице (разбиение, `safeDecode`, сравнение частей, проверка параметров), а `rover` приводить к нижнему регистру, как сейчас; выход `RouteMatch` не меняется. Плагин в `vite.config.ts` (хук `generateBundle`, `emitFile` с `fileName: "routes.json"`) импортирует `src/routeTable.ts` и пишет `{"version":1,"routes":[…],"params":{…}}`. Во фронтенде `kind: "rover"` пропускает любое значение (страница сама показывает «Rover not found»), сервер проверяет по своему реестру — это расхождение по замыслу (`site-404.md`, решение 4).
6. **Маска при удалении.** В `KeysDelete.tsx` фаза `confirm` начинается с `keysApi.previewDeletion(token)` (новый вызов в `api/`, `POST`, тело JSON, без токена в адресе, `credentials` и `referrerPolicy` как у `confirmDeletion`); фазы `checking` → `confirm` (с `masked` или без) / `invalid`. Текст: «This link will delete the account u***@example.org: its email, keys and usage counters.» Маска выводится как текст (без `dangerouslySetInnerHTML`).

## 7. Задания ролям и общие имена

**Общие имена:** `details.api-hint` / `ApiHint`; `src/routeTable.ts` (`ROUTE_TABLE`, `ROUTE_PARAMS`); `dist/routes.json`; `keysApi.previewDeletion`; фаза `checking` на `/keys/delete`; `[data-testid=deletion-mask]` — элемент с маской.

Исполнители:
- `frontend-dev` (`frontend/` кроме тестов; `vite.config.ts` — можно): решения 1–6. Файлы: `components/Thumb.tsx`, `app.css`, `map.css`, `data.css`, `stage19.css`, `components/DataRadiation.tsx`, новый `components/ApiHint.tsx`, страницы с `.api-line` (`Photos`, `Timeline`, `RouteMap`, `NearView`, `Samples`, `Flights`, `Search`, `Stats`, `Photo`, `KeysManage`), `router.tsx`, новый `routeTable.ts`, `vite.config.ts`, `pages/KeysDelete.tsx`, `api/` (клиент ключей). Не трогать `frontend/package.json` и `package-lock.json`. Без `git stash/reset/checkout --/switch`, без коммитов.
- `frontend-qa` (`frontend/tests/`, `frontend/e2e/`): тесты AC-1…AC-8 с префиксом `owner-2-7 AC-N` — компонентные в новом `tests/owner-decisions.test.tsx`, unit AC-5/AC-6 в `tests/routes-json.test.ts` (читает `dist/routes.json` после сборки или строит его тем же кодом, что плагин; реализует правила раздела 6 на стороне теста), e2e в новом `e2e/owner-decisions.spec.ts` (с axe), добавить в `e2e/preview.config.ts`. Старые тесты, которые ждут пропорции плитки по кадру, режим «auto» по умолчанию, строки `.api-line` или полосы, обновить и перечислить.
- `reviewer`: соответствие AC и решениям; `matchRoute` не изменил поведения; поток удаления не утекает токеном.
- `security-reviewer`: `/keys/delete` (токен, маска, ошибки), `dist/routes.json` (нет внутренней информации, формат безопасно разбирается сервером).

## 8. Проверка и бюджет

- **Команды** в `frontend/`: `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` (есть `dist/routes.json`), `npx playwright test -c e2e/preview.config.ts`. Сверка с сервером: `uv run python -c "from pathlib import Path; from app.api.frontend import load_route_table; print(load_route_table(Path('frontend/dist')))"` — таблица разобрана, не `None`.
- **Живая проверка:** `localhost:8000`, 375 и 1280 px, обе темы: Photos двух марсоходов, Search, `/data/radiation`, карта (подсказка API, карточка без полосы), Samples, `/rovers/curiosity/sols/1000/conditions`, `/nope` (код `404` от сервера, страница «не найдено»), `/keys/delete` (форма; маска — только на моках e2e, письма локально не шлём).
- **`/design-review`:** Photos (сетка плиток).
- **Ожидаемый расход:** `architect` и `data-engineer` не запускаются; `frontend-dev` и `frontend-qa` — по одному среднему запуску, `reviewer` и `security-reviewer` — короткие, `/design-review` — два субагента.

## 9. Внешние запросы (для «ок» владельца)

Нет. Тесты на моках, живая проверка только на `localhost:8000`; снимки страница грузит с хостов NASA/JPL сама, как в продукте.

## 10. Вопросы владельцу

Нет: решения приняты владельцем 2026-11-30 («как того гласит теория»), формат `routes.json` и контракт `deletion-preview` утверждены. Расхождение для `designer`: `design/NOTES.md:31` («4:3 с обрезкой») теперь расходится с решением 2 («4:3 целиком») — сообщаю тимлиду, сам не правлю.
