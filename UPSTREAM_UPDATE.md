# Обновление форка Remnashop

Начиная с `v1.2.1-zchk2`, ветка `main` основана на оригинальном теге `v1.2.1` (`08521ce2848f52ec94e726cb965edeca0242bc46`). В истории сохранены обе линии разработки. Последний код старой архитектуры доступен по тегу `v0.10.42-zchk0`. Его нельзя запускать поверх рабочей базы 1069.

Для установки на `v1.2.1-zchk1` с временной правкой ToBeVPN сначала выполнить [обновление до zchk2](https://github.com/zchk0/remnashop/blob/v1.2.1-zchk2/UPSTREAM_1.2.1_STEP_5.3.8-5.3.9.md). Для действующего проекта `remnashop-121-r1` на zchk2 доступна [настройка стандартной команды](deploy/standard.md).

## Как получить следующую версию

Проверить `git status --short` и `git remote -v`. Работать в чистой копии новой линии. В свежем клоне один раз добавить источник командой `git remote add upstream https://github.com/remnashop/remnashop.git`. Для защиты от пересечения тегов двух репозиториев загрузить нужный тег в отдельное пространство ссылок. Ниже пример для Bash, переменная RELEASE должна содержать существующий тег.

```bash
git switch main
git pull --ff-only origin main
git fetch --no-tags upstream "refs/tags/${RELEASE:?set RELEASE}:refs/upstream-tags/$RELEASE"
git switch -c "update/$RELEASE"
git log --oneline HEAD.."refs/upstream-tags/$RELEASE"
git merge --no-ff --no-commit "refs/upstream-tags/$RELEASE"
git status
```

Сверить коммит тега с опубликованным релизом и изучить миграции. Конфликты разбирать по файлам. Для отмены незавершённого слияния в изначально чистом дереве использовать `git merge --abort`. После проверки изменений создать merge-коммит и сохранить в нём обе линии истории. Стратегия `-s ours` применялась однократно для присоединения истории старого форка. При обновлении из upstream она отбросит новые изменения.

## Карта изменений

- В `backend/app/modules/transactions` находятся правила проверки счетов, автоплатежи Platega, ручная выдача, цены устройств, отчёт Valutix и адаптеры шлюзов. Проверить повторные события, отказ от двойной выдачи и отказ при несовпадении суммы, валюты или магазина.
- В `backend/app/telegram` находятся меню, устройства и оформление подписки. Переводы лежат в `backend/assets/translations`. Кнопки документов должны сохранять исходные URL.
- В `frontend/src` находятся экран ручной выдачи, отчёт и аудитория рассылки. При изменении API обновить снимок тестом `UPDATE_OPENAPI=1 uv run pytest tests/api/test_openapi_snapshot.py` на отдельной тестовой БД и выполнить `npm run api:types`.
- Сервис `migration/tobevpn` использует код форка из закреплённого образа 0.10.42. Проверять совместимость таблиц, представлений, триггеров, старых сессий и обработки удалённых профилей с новыми миграциями upstream.
- В `migration/` сохранены проверки переноса 0075 → 1069. Утилиты рассчитаны на проверенные архивы, локальные имена БД и одноразовые контейнеры. При изменении версии сверить базовые образы в `pilot.py`, `rehearse.py` и схему БД. Для обычного обновления 1.x не повторять импорт 0075.
- Сценарий выпуска собирает версионные теги API, Telegram и ToBeVPN. После включения `FORK_LATEST_ENABLED` успешный стабильный выпуск также обновляет три тега `latest`. Перед выпуском проверить совместимость схемы с ToBeVPN и изменения Compose.

## Проверки

В `backend` выполнить `uv sync --frozen --extra telegram`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy --platform linux .` и `uv run lint-imports`. В `frontend` выполнить `npm ci --ignore-scripts`, `npm run api:types`, `git diff --exit-code -- src/shared/api/schema.d.ts`, `npm run lint` и `npm run build`. При осознанном обновлении схемы проверить diff и добавить сгенерированный файл в коммит.

Для тестов использовать только одноразовые PostgreSQL и Valkey. Тесты создают и удаляют БД, очищают индексы Valkey. Встроенный запуск из корня на Windows изолирует контейнеры от внешней сети. Повышенные права в PostgreSQL требуются исключительно тестам исторической миграции 0023 внутри отдельного контейнера с синтетическими данными. Проверки архива создают другие контейнеры и используют ограниченную роль.

```powershell
backend/.venv/Scripts/python -X utf8 migration/payment_suite.py tests
backend/.venv/Scripts/python -X utf8 migration/check_tobevpn.py $archive
backend/.venv/Scripts/python -X utf8 migration/check_admin.py $archive
```

В переменной `$archive` указать путь к проверенной резервной копии. Для приёмки также повторить проверки сессий, рассылок и восстановления. В `migration/compose.yaml` оставлены тестовые адреса. Перед производственным переключением нужны отдельный Compose, проверенная конфигурация и план отката.
