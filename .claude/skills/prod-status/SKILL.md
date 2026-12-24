---
name: prod-status
description: Состояние продакшена (VPS) только на чтение — контейнеры, /health, /health/sync, хвост логов, место на диске и публичный адрес. Короткий вывод в 5 строк. Дешевле запуска devops; любые действия, меняющие состояние, — только после моего «ок».
---

Ты тимлид. Нужно быстро понять, жив ли продакшен: VPS Contabo, compose в `/srv/mars` (проект `mars`), Caddy впереди, наружу `api.solindex.net` и `solindex.net`. Ноутбук за Tailscale Funnel — отключённый резерв, его не проверяй. Ничего не меняй: никаких перезапусков, `update.sh`, `backup.sh`, `restore.sh`, очистки диска.

## 1. Сбор (только чтение)
Подключение — как в `/release` (`.claude/skills/release/SKILL.md`): системный OpenSSH, `deploy@api.solindex.net`, ключ в ssh-agent. IP сервера в отчёт не пиши.

Всё одним вызовом SSH:
```
cd /srv/mars
docker compose ps
curl -s -m 10 http://127.0.0.1:8000/health; echo
curl -s -m 10 http://127.0.0.1:8000/health/sync; echo
docker compose logs --tail 200 app | grep -i -E 'error|traceback|partial|" (429|503)' | tail -n 40
grep ^APP_TAG= .env; readlink www/current
df -h /; df -i /
ls -lt backups | head -n 6
```
- 503 в `/health/sync` — данные устарели или база недоступна.
- Из `.env` читай только `APP_TAG`: файл целиком и `env` контейнера не выводи, там секреты.
- `docker system df` и `du -sh backups` — только если диск занят на 85% и больше.
- Публичный адрес, со своей машины: `curl -sI -m 15 https://api.solindex.net/health` и `curl -sI -m 15 https://solindex.net/` — по одному запросу.
- SSH не подключился — скажи об этом, приведи ответ публичного адреса и остановись. Локальный Docker — это не продакшен, по нему не суди.

## 2. Вывод — 5 строк
1. Жив или нет и с какого времени (`docker compose ps`: Up/Restarting и сколько), какой коммит (`APP_TAG`).
2. База и синхронизация: `/health`, `/health/sync`, последний успешный запуск.
3. Ошибки в логах за последние 200 строк: что и как часто, свои или источника (JPL, PDS, NASA).
4. Диск и бэкап: свободное место, возраст последнего еженедельного `mars-*.dump` (норма — до 8 дней).
5. Что видят клиенты (v1, v2, фронтенд, RSS) и нужен ли мой «ок» на действие — какое именно.

Если есть сбой, предложи действия списком (перезапуск, повтор синхронизации, откат, восстановление) и **жди «ок»**; первые проверки по симптомам — `deploy/README.md`, «8. Incidents (quick reference)»; глубокий разбор — `devops`, раздел «Дежурство».
