# SQL-демонстрация для защиты по PostgreSQL

Файлы этой папки работают с **отдельной базой `queue_demo`** в том же контейнере `queue_db`. Рабочая база `queue_db` не меняется: `seed.sql`, `demo.sql` и `roles.sql` отказываются запускаться на ней.

| Файл | Что показывает |
|---|---|
| [seed.sql](seed.sql) | демо-данные в настоящих таблицах: 2 преподавателя, 6 работ, 400 студентов, 24 занятия, 1080 сдач, 20 000 заказов, 19 571 платёж |
| [demo.sql](demo.sql) | DDL, DML, ALTER TABLE, ограничения, ON DELETE и ON UPDATE, фильтрация, JOIN, агрегаты, оконные функции, индексы и EXPLAIN ANALYZE, журнал платежей `demo_payment_journal` |
| [transactions.sql](transactions.sql), [transactions.md](transactions.md) | BEGIN, COMMIT, ROLLBACK, SAVEPOINT на заказе и оплате; ACID, изоляция в двух окнах |
| [python_demo.py](python_demo.py) | Python и PostgreSQL: параметры, защита от SQL-инъекции, CRUD, откат транзакции |
| [payment_walkthrough.md](payment_walkthrough.md) | показ тестовой оплаты по шагам и SELECT до и после |
| [start_demo.ps1](start_demo.ps1) | запуск приложения на `queue_demo` с тестовой оплатой одной командой; с `-EngineeringDemo` — инженерное демо |
| [pgagent_setup.ps1](pgagent_setup.ps1) | настройка pgAgent на локальном PostgreSQL одной командой (от администратора, спрашивает пароль) |
| [engineering_demo.py](engineering_demo.py), [engineering_demo.md](engineering_demo.md) | инженерное демо: одновременные входы и вызовы, двойной клик на оплату, повторные и поддельные вебхуки, идемпотентная правка, триггеры журналов |
| [roles.sql](roles.sql), [roles_check.sql](roles_check.sql) | роли `app_admin`, `app_manager`, `app_user` и проверка через `SET ROLE` |
| [backup_demo.md](backup_demo.md), [restore_check.sql](restore_check.sql) | `pg_dump` plain и custom, восстановление в `queue_restore_test`, сверка |
| [pgagent.md](pgagent.md), [pgagent_jobs.sql](pgagent_jobs.sql) | два задания pgAgent: резервная копия и закрытие забытых занятий |
| [pgagent_checklist.md](pgagent_checklist.md) | что сделать руками на этом Windows (PostgreSQL 18 и pgAgent уже стоят) |
| [er.dbml](er.dbml), [pgadmin.md](pgadmin.md) | ER-диаграмма для dbdiagram.io; pgAdmin: структура и ERD Tool |
| [DEFENSE_SCRIPT.md](DEFENSE_SCRIPT.md) | 14 пунктов защиты по порядку, время, запасные варианты, вопросы и ответы |

Сводка по критериям защиты: [docs/DB_DEFENSE.md](../../docs/DB_DEFENSE.md).

## Подготовка (один раз, около минуты)

Нужен запущенный контейнер `queue_db` (`docker compose up -d postgres`).

Git Bash:

```bash
docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_demo"
# схема из миграций; пароль тот же, что в DATABASE_URL из .env
DATABASE_URL="postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_demo" alembic upgrade head
docker exec -i queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 < db/demo/seed.sql
```

PowerShell: перенаправления `<` в нём нет, а передача текста по конвейеру в Windows PowerShell 5.1 портит кириллицу. Поэтому файл копируется в контейнер и выполняется там:

```powershell
docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_demo"
$env:DATABASE_URL = "postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_demo"; alembic upgrade head; Remove-Item Env:DATABASE_URL
docker cp db/demo/seed.sql queue_db:/tmp/seed.sql
docker exec queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 -f /tmp/seed.sql
```

Так же запускаются остальные скрипты (`docker cp` и `psql -f /tmp/имя.sql`). В Git Bash перед такими командами нужен `MSYS_NO_PATHCONV=1`, иначе `/tmp/...` превратится в путь Windows.

## Запуск

```bash
docker exec -i queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 < db/demo/demo.sql
docker exec -i queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 < db/demo/roles.sql
docker exec -i queue_db psql -U postgres -d queue_demo < db/demo/roles_check.sql   # ошибки доступа здесь ожидаемы
docker exec -i queue_db psql -U postgres -d queue_demo < db/demo/transactions.sql   # 4 ожидаемые ошибки
# Python (пароль тот же, что в .env):
DATABASE_URL="postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_demo" python -m db.demo.python_demo
```

`roles.sql` запускайте после `demo.sql`: `demo.sql` пересоздаёт учебные таблицы, и их владельцем снова становится `postgres`.

Все скрипты можно запускать повторно: `seed.sql` сначала удаляет свои строки (`id` начинаются с `demo-`), `demo.sql` пересоздаёт учебные таблицы, а изменения настоящих таблиц делает в `BEGIN … ROLLBACK`.

Для показа по частям удобнее открыть файл в pgAdmin или DBeaver (подключение `localhost:5434`, база `queue_demo`) и выполнять блоки по одному. Строки, начинающиеся с `\` (`\echo`, `\set`), понимает только `psql`: в графических клиентах их пропускайте.

Посмотреть демо-данные в приложении: запустите приложение с `DATABASE_URL` на `queue_demo` и `PAYMENT_ENABLED=true`, войдите как `demo_teacher` с паролем `demo-password-2026` (только для демо-базы), откройте `/orders`.

## Уборка

```bash
docker exec queue_db psql -U postgres -c "DROP DATABASE IF EXISTS queue_demo" -c "DROP DATABASE IF EXISTS queue_restore_test"
# роли общие для всего сервера, удаляются после баз, где у них есть права:
docker exec queue_db psql -U postgres -c "DROP ROLE IF EXISTS app_admin, app_manager, app_user"
```

Если `DROP ROLE` сообщает, что у роли остались права или объекты в другой базе, выполните в той базе `REASSIGN OWNED BY app_admin TO postgres; DROP OWNED BY app_admin, app_manager, app_user;`.
