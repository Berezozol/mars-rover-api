# Адреса картинок и ссылок из фидов: только https и разрешённые хосты

Редакция 1 (2026-11-30, HEAD `6ed7a8b`, миграции до `0021`). Основа: пункт «Адреса картинок и ссылок из фидов» раздела «Аудит безопасности 2026-11-26» `docs/PLAN.md`; `docs/API.md` (ручка `/api/v2/photos/{id}/image`); код `app/sources/`, `app/services/v2.py`, `app/api/v2/photos.py`; данные базы разработки.

## 0. Цель, границы, критерий

**Входит:**
- общая проверка адреса из фида: только `https`, хост из списка разрешённых, без логина в адресе, без чужого порта, без пробелов и управляющих символов;
- проверка при загрузке: снимки (`img_full`, `img_small`, `img_medium`, `img_large`, `source_link`), миниатюры Curiosity, ссылка `dossier_url` образцов;
- проверка перед редиректом `GET /api/v2/photos/{id}/image`: неразрешённый адрес из базы не уходит в `Location`.

**Не входит:** очистка уже загруженных строк (в базе разработки все адреса проходят проверку, см. раздел 1); проверка адресов в выдаче списков v1/v2 (в базу неразрешённый адрес больше не попадёт); конвертация Spirit/Opportunity — у неё уже своя проверка хоста `MER_PDS_BASE_URL` (`app/services/mer_images.py:197`); RSS/Atom-ленты (`_http_url` в `app/api/v2/feeds.py` не трогаем).

**Готово, когда:** адрес не `https` или с чужого хоста не сохраняется при загрузке и не отдаётся редиректом `/image`, а все адреса, уже лежащие в базе, по-прежнему проходят.

## 1. Факты

- Адреса снимков в базе разработки (2026-11-30, запрос по всем строкам `photos`): только `https`, хосты `mars.nasa.gov`, `mars.jpl.nasa.gov` (Curiosity, `img_full` и `img_small`), `planetarydata.jpl.nasa.gov` (Spirit, Opportunity). `source_link` — те же хосты.
- `rover_samples.dossier_url`: 25 строк `https://pds-geosciences.wustl.edu/...` (узел PDS Geosciences в Вашингтонском университете, не домен NASA), 5 строк `NULL`. `_dossier_url` уже берёт только `https` (`app/sources/samples.py:277`).
- Все снимки проходят через `build_record` (`app/sources/base.py:144`): обязательное поле `img_full`; при отсутствии обязательного поля запись пропускается с предупреждением.
- Источники адресов: MSL `https_url` или `url` (`app/sources/msl.py:163`), миниатюры MSL (`msl.py:87`), относительный `link` дополняется `https://mars.nasa.gov` (`msl.py:135`); M2020 `link` (`m2020.py:78`); MER — адрес продукта PDS (`mer.py:295`).
- Редирект: `resolve_image` (`app/services/v2.py:457`) берёт адрес из базы, роутер отдаёт его в `Location` как есть (`app/api/v2/photos.py:274`).
- Продовая база не проверялась `[не проверено]`; на проде те же источники и та же история загрузки.

## 2. Критерии приёмки

| № | Критерий (вход → результат) | Кто проверяет | Слой теста |
|---|---|---|---|
| AC-1 | `safe_media_url("https://mars.nasa.gov/a.jpg")`, а также хосты `mars.jpl.nasa.gov`, `planetarydata.jpl.nasa.gov`, `pds-geosciences.wustl.edu`, явный порт `:443`, хост в верхнем регистре → адрес возвращается без изменений | qa-engineer | unit |
| AC-2 | `http://mars.nasa.gov/a.jpg`, `ftp://…`, `javascript:…`, `data:…`, относительный `/a.jpg`, `//mars.nasa.gov/a.jpg`, пустая строка, `None` → `None` | qa-engineer | unit |
| AC-3 | Чужие и похожие хосты: `https://evil.com/a.jpg`, `https://nasa.gov.evil.com/`, `https://evilnasa.gov/`, `https://mars.nasa.gov@evil.com/`, `https://user:pw@mars.nasa.gov/`, `https://mars.nasa.gov:8443/`, IP-адрес `https://127.0.0.1/`, `https://[::1]/` → `None` | qa-engineer | unit |
| AC-4 | Адреса с пробелом, табуляцией, переводом строки, `\` или не-ASCII символом в хосте (`https://mаrs.nasa.gov/` с кириллической «а»), длиннее 2048 символов → `None` | qa-engineer | unit |
| AC-5 | Фид MSL/M2020/MER (respx, фикстура с подменённым полем): `img_full` неразрешённый → запись пропущена с предупреждением в логе, остальные записи сола загружены; неразрешённый `img_small`/`img_medium`/`img_large`/`source_link` → запись загружена, поле `NULL` | qa-engineer | integration |
| AC-6 | Миниатюра MSL с неразрешённым адресом → не сохраняется, прежнее значение `img_small` не затирается | qa-engineer | integration |
| AC-7 | Страница образцов с `dossier_url` на чужом хосте → `dossier_url` `NULL`, образец сохранён; на `pds-geosciences.wustl.edu` → сохранён как есть | qa-engineer | integration |
| AC-8 | `GET /api/v2/photos/{id}/image` для снимка, у которого в базе (вставлено напрямую) нужный размер — неразрешённый адрес, а `full` разрешённый → `302` на `full`; если и `full` неразрешённый → ошибка по решению вопроса 1 раздела 10, без `Location`, `Cache-Control: no-store`, предупреждение в логе | qa-engineer | api |
| AC-9 | Все записанные фикстуры `tests/fixtures/upstream/` и адреса базы разработки → проходят проверку; существующие тесты загрузки и редиректа зелёные без правки ожиданий | qa-engineer | все |

## 3. Решения

1. Одна функция `safe_media_url` в `app/sources/urls.py` — для загрузки и для редиректа, чтобы правила не разошлись.
2. Список хостов — константа `MEDIA_HOST_SUFFIXES = ("nasa.gov", "pds-geosciences.wustl.edu")` в том же модуле: хост равен элементу или оканчивается на `.` + элемент. Это политика безопасности, а не настройка развёртывания (как `SITE_ORIGIN` в `msl.py`); новый хост добавляется правкой кода с тестом.
3. `http` не повышаем до `https`, а отклоняем: в базе таких адресов нет, тихая подмена схемы скрыла бы изменение источника.
4. Проверка `img_full` — в `build_record`: неразрешённый адрес обнуляется до проверки обязательных полей, так что запись пропускается тем же путём, что и при отсутствии `img_full` (с предупреждением, в счёт отброшенных).

## 7. Задания ролям и общие имена

**Общие имена:** модуль `app/sources/urls.py`; функция `safe_media_url(value: str | None) -> str | None`; константа `MEDIA_HOST_SUFFIXES`; константа `MAX_MEDIA_URL_LENGTH = 2048`.

- `backend-dev`: `app/sources/urls.py`; вызов в `build_record` для пяти полей снимка (`app/sources/base.py`); миниатюры MSL (`app/sources/msl.py`, `parse_thumbnail`); `_dossier_url` (`app/sources/samples.py`); `resolve_image` (`app/services/v2.py`) — неразрешённый размер → `full`, неразрешённый `full` → ошибка по вопросу 1 с логом `warning`; роутер `/image` отдаёт её с `no-store`. Миграции нет. Контракт не меняет до «ок» владельца.
- `qa-engineer`: тесты AC-1…AC-9, имена с номерами AC (`test_ac3_…`), таблица «AC → тест» в отчёте. Тесты в `tests/unit/test_media_urls.py`, `tests/integration/…`, `tests/api/…` по слоям.

## 8. Проверка и бюджет

- Команды: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pytest -q -n 12`, `uv run python -m app.cli openapi --output docs/openapi.json` (если меняются ответы `/image`).
- Живая проверка: не нужна (источники и синхронизация не меняются по смыслу; данные базы разработки уже сверены, раздел 1).
- Ревью: `reviewer`, `security-reviewer` (меняется публичная ручка `/image`).
- Ожидаемый расход: backend-dev и qa-engineer — малый (один модуль, четыре точки вызова), ревью — малый.

## 9. Внешние запросы (для «ок» владельца)

Нет.

## 10. Вопросы владельцу

1. **Что отвечает `/image`, если адрес `full` в базе не прошёл проверку** (после этой правки такое возможно только для строк, загруженных раньше; в базе разработки таких нет). Рекомендация: `502 upstream_error` — источник дал негодные данные; код уже описан в схеме ручки. Нужна одна строка в `docs/API.md`, раздел ручки `/image`, после «`404 photo_not_found` · `422` на неверный `size`.»:
   > Адрес снимка берётся только с `https` и хостов NASA (и узла PDS Geosciences для ссылок образцов); если сохранённый адрес не проходит проверку — `502 upstream_error`, `Cache-Control: no-store`.

   Альтернатива без правки контракта — `404 photo_not_found`, но это неправда: снимок есть.
2. **Хост `pds-geosciences.wustl.edu` в списке разрешённых.** Рекомендация: да — с него все 25 ссылок досье образцов Perseverance; без него ссылки пропадут из ответов про образцы.
