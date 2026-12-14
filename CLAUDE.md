# Mars Rover API

Открытая неофициальная замена архивированного Mars Rover Photos API. Монолит на Python: забирает фото и метаданные марсоходов из фидов JPL, хранит их в PostgreSQL и отдаёт через две версии API: **v1** — совместимая со старым API (клиенты переезжают сменой хоста), **v2** — собственная. Веб-интерфейс Sol Index (`frontend/`) работает только на v2.

## Документы — источник правды
- `docs/LEGACY-API.md` — контракт v1: поведение старого API, восстановленное по его коду, тестовые векторы, допустимые расхождения.
- `docs/API.md` — контракт v2. От обоих контрактов отступать нельзя без моего подтверждения.
- `docs/DATA-SOURCES.md` — источники, их поля и причуды, таблица сопоставления.
- `docs/ARCHITECTURE.md` — слои, структура кода, модель данных, синхронизация, решения.
- `docs/PLAN.md` — таблица статусов этапов, открытые этапы с критериями готовности, свежий журнал; закрытые этапы и журнал до 2026-12-01 — `docs/PLAN-archive.md` (читать только нужный этап).

Перед работой прочитай раздел, который касается задачи. Если документ и код расходятся — сообщи, сам не выбирай.

`docs/API.md` и `docs/DATA-SOURCES.md` (по ~110 КБ) целиком не читай: сначала `uv run --no-project python .claude/tools/doc_index.py <файл>` (оглавление с диапазонами строк; `--grep <слово>` — только нужные заголовки), затем Read нужного раздела с `offset` и `limit`.

## Стек
Python 3.13+, FastAPI, SQLAlchemy 2.0 (async) + asyncpg, Alembic, httpx + tenacity, APScheduler, pydantic-settings. Тесты: pytest, pytest-asyncio, respx. Инструменты: uv, ruff. БД: PostgreSQL 16 в Docker Compose.

## Команды
- поднять БД: `docker compose up -d db` — Postgres 16 на `localhost:5433`, базы `mars` (разработка) и `mars_test` (тесты)
- зависимости: `uv sync`; добавить пакет: `uv add <pkg>` (dev: `uv add --dev <pkg>`)
- миграции: `uv run alembic upgrade head`; новая: `uv run alembic revision --autogenerate -m "<msg>"`
- сервер: `uv run uvicorn app.main:app --reload`
- тесты: `uv run pytest -q -n 12` (параллельно, у каждого воркера своя БД `mars_test_gwN`, ~3 мин; без `-n` — последовательно, ~16 мин); по слоям: `-m unit`, `-m integration`, `-m api`. Тестовую БД мигрирует сама фикстура `migrated_db` — подключай её в тестах, которым нужна база.
- фронтенд (`frontend/`, Node 26): `npm ci`, `npm run lint`, `npm run typecheck`, `npm test`, `npm run build` → `frontend/dist`, сервер раздаёт его на `/`; `npm run dev` — с прокси на `127.0.0.1:8000`
- линтер: `uv run ruff check .` и `uv run ruff format .`
- типы (пока отчёт, не гейт CI): `uv run mypy app`; покрытие: `uv run pytest -q -n 12 --cov` (`pytest-cov`)
- инструменты проверки — группа зависимостей `tools` (`uv run --group tools ...`): `bandit -r app -ll` (небезопасные шаблоны), `pip-audit` (уязвимые зависимости — только с моего «ок», ходит в сеть), `schemathesis` (генерация запросов по `docs/openapi.json`, только против локального сервера), `pre-commit run --all-files` (локальные хуки, `pre-commit install` ставит их в git)
- синхронизация: `uv run python -m app.cli sync --rover perseverance --from-sol 2029 --to-sol 2031`

Работаем на Windows: в командах — только `uv run ...`, `docker compose ...` и `npm ...` в `frontend/`, без make и bash-специфики.

## Старый проект
Оригинал — `github.com/corincerami/mars-photo-api` (Ruby, GPL-3.0, архив с 2025-10-08). Его можно склонировать рядом (`../mars-photo-api-legacy`) и читать для сверки поведения. Код оттуда не копируем — только поведение, описанное в `LEGACY-API.md`.

## Правила кода
- Слои: роутер → сервис → репозиторий → БД. Формат ответов NASA знает только `app/sources/`.
- Всё async. HTTP к источникам — только через общий клиент из `app/sources/http.py`.
- Настройки — только через `Settings`. Никаких секретов, токенов и URL с ключами в коде.
- Pydantic-схемы ответов отдельно от ORM-моделей.
- Каждая миграция обратима (`downgrade` работает). Автогенерацию проверяй глазами.
- Логи через `logging`, не `print`.
- Язык: код, комментарии, docstring, сообщения коммитов и README — на английском. Документы в `docs/` — на русском.
- Проект неофициальный: никаких логотипов NASA и JPL, никаких формулировок про одобрение NASA. Авторство снимков (`credit`) всегда сохраняется. Наклейки и надписи на самих аппаратах (на фото марсоходов и в 3D-моделях NASA) — допустимы, это не наше оформление (решение владельца 2026-11-24).

## Правила тестов
- Тесты не ходят в сеть: источники мокаются через respx на записанных фикстурах из `tests/fixtures/upstream/`.
- БД в тестах — настоящий Postgres (`TEST_DATABASE_URL`), каждый тест изолирован.
- Маркеры: `unit`, `integration`, `api`.
- Падающий тест не ослабляют, чтобы он позеленел: сначала выясняют, кто не прав — код, тест или контракт.

## Команда ролей
- `/stage <N>` — провести этап из `docs/PLAN.md`: план → моё «ок» → `backend-dev` и `qa-engineer` параллельно → прогон → `reviewer` → итог.
- Роли (`.claude/agents/`, назначение — в описании каждой): `architect`, `backend-dev`, `qa-engineer`, `data-engineer`, `reviewer`, `security-reviewer`, `designer`, `devops`, `frontend-dev`, `frontend-qa`, `tech-writer`, `debugger`.
- Скиллы (`.claude/skills/`, назначение — в `description` каждого `SKILL.md`): `/release`, `/sync-check`, `/contract-change`, `/record-fixtures`, `/budget`, `/commit-msg`, `/spec`, `/usage-by-role`, `/fix-bug`, `/prod-status`, `/ui-check`, `/design-review`, `/docs-sync`, `/migration-check`, `/perf-check`, `/new-source`, `/stage-close`, `/weekly-report`, `/retro`.
- Автоматика (`.claude/settings.json`, `.claude/hooks/`, `.claude/tools/`): `git commit` и `git push` всегда спрашивают разрешение; хук `zone_guard` не пускает роль писать за пределы её зоны (ниже); хук `format_on_write` форматирует записанный файл (`ruff format`, prettier во `frontend/`); `.claude/tools/ac_trace.py` и `spec_lint.py` проверяют покрытие критериев приёмки и форму спецификации без токенов, `doc_index.py` выводит оглавление документа с диапазонами строк.

Цикл разработки (этап или отдельная доработка):
1. План — спецификация `/spec` (AC-N, задания ролям); `/budget` вокруг каждого запуска `architect` и `data-engineer`; правка контракта — шаги 1–2 `/contract-change`; новые фикстуры — `/record-fixtures`; все внешние запросы этапа — одним списком на моё «ок».
2. Разработка — пары `backend-dev` + `qa-engineer`, `frontend-dev` + `frontend-qa`; `tech-writer`, если меняется то, что видят пользователи API.
3. Сборка — ruff, pytest, `openapi.json`, проверки фронтенда; ревью — `reviewer`, плюс `security-reviewer` при изменении публичной поверхности, плюс `/design-review` на каждый новый или заметно изменённый экран фронтенда (P0–P1 — в этом же цикле, P2–P3 — мне на выбор). Новый экран можно прогнать через `/design-review` ещё макетом из `design/`, до разработки.
4. Живые данные — `/sync-check`, если менялись источники или синхронизация.
5. Коммит — `/commit-msg` и моё «ок»; выкладка — `/release`, запускаю я сам.
Сбой на продакшене — сначала `/prod-status` (только чтение), глубокий разбор — `devops` (раздел «Дежурство»); любые действия, меняющие состояние, — после моего «ок». Дефект вне этапа — `/fix-bug`; закрытие этапа — `/stage-close`.

Владение файлами, чтобы параллельная работа не конфликтовала:
- зоны записи ролей — источник правды `.claude/hooks/zone_guard.py` (`ZONES` и `EXCLUDED`): хук не пускает роль писать за их пределы; при смене владения правь его;
- тимлид (основная сессия) — `docs/` (кроме зон `architect` и `data-engineer`), `CLAUDE.md`, `.claude/`;
- `reviewer`, `security-reviewer` и `debugger` — ничего не меняют;
- агенты не запускают команды в фоне (`run_in_background`): каждое промежуточное уведомление будит основную сессию и стоит токенов;
- скилл Impeccable — только через `/design-review`, рамки там.

## Автономия architect и data-engineer
Тимлид запускает `architect` и `data-engineer` сам, без моего «ок» на запуск, — не больше 5% недельного лимита токенов за запуск; учёт до и после, очевидный перерасход и превышение — `/budget`. Мои «ок» на контракты, запросы к внешним сайтам (исключение для `data-engineer` — в `.claude/agents/data-engineer.md`), коммиты и удаление данных остаются в силе.

## Git
Не коммитить и не пушить без моего «ок». В конце этапа предложи сообщение коммита (`/commit-msg`).
