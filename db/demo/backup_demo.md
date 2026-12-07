# Резервное копирование и восстановление (демонстрация)

Всё ниже выполняется на демо-базе `queue_demo` (см. [README.md](README.md)), рабочая `queue_db` не трогается. PostgreSQL работает в контейнере `queue_db` (образ `postgres:15-alpine`), поэтому `pg_dump`, `pg_restore` и `psql` запускаются внутри него через `docker exec`, а файлы копий пишутся на компьютер через перенаправление `>` и `<`.

Команды проверены 07.12.2026 (Windows, Git Bash, PostgreSQL 15.20); числа в разделе «Что получилось» из этого прогона.

## Два формата pg_dump

| | plain (`-Fp`, по умолчанию) | custom (`-Fc`) |
|---|---|---|
| Что внутри | обычный SQL-скрипт: `CREATE TABLE`, `COPY ... FROM stdin`, `ALTER TABLE ... ADD CONSTRAINT`, `CREATE INDEX` | архив PostgreSQL со сжатием и оглавлением |
| Чем восстанавливать | `psql -f файл.sql` (или `psql < файл.sql`) | только `pg_restore` |
| Читается глазами | да, можно открыть и поправить | нет, но `pg_restore --list` показывает оглавление, а `pg_restore -f -` превращает в SQL |
| Размер | больше (без сжатия) | меньше (сжат по умолчанию) |
| Выборочное восстановление | только вручную резать текст | `-t таблица`, `--schema-only`, `--data-only`, список `-L` |
| Параллельное восстановление | нет | `pg_restore -j N` |
| Когда брать | перенос небольшой базы, чтение и ревью схемы, перенос на другую версию с правками | ежедневные копии (так делает `deploy/backup.sh`) |

Общее у обоих: копия **согласованная** (снимок на момент начала, `pg_dump` работает в одной транзакции и не останавливает приложение), содержит одну базу (роли и настройки сервера туда не входят: для них `pg_dumpall --globals-only`).

## Команды

```bash
mkdir -p backups

# 1. plain: SQL-скрипт
docker exec queue_db pg_dump -U postgres -d queue_demo --format=plain > backups/queue_demo_plain.sql
grep -c "^CREATE TABLE" backups/queue_demo_plain.sql      # сколько таблиц в скрипте

# 2. custom: через существующий скрипт проекта (проверяет, что архив читается, и хранит
#    BACKUP_KEEP последних копий). Для локального docker-compose.yml:
COMPOSE_PROJECT_NAME=queue-app COMPOSE_FILE=docker-compose.yml \
BACKUP_DB=queue_demo BACKUP_DIR=backups BACKUP_KEEP=3 bash deploy/backup.sh
#    то же вручную: docker exec queue_db pg_dump -U postgres -d queue_demo -Fc > backups/queue_demo.dump

# 3. оглавление custom-архива
docker exec -i queue_db pg_restore --list < backups/queue_demo_*.dump | head -40

# 4. восстановление custom-архива в ОТДЕЛЬНУЮ базу через скрипт проекта
#    (он создаёт базу, восстанавливает с --no-owner и откажется трогать queue_db)
docker exec queue_db psql -U postgres -c "DROP DATABASE IF EXISTS queue_restore_test"
COMPOSE_PROJECT_NAME=queue-app COMPOSE_FILE=docker-compose.yml \
bash deploy/restore.sh backups/queue_demo_XXXXXXXX-XXXXXX.dump queue_restore_test
#    то же вручную:
#    docker exec queue_db createdb -U postgres queue_restore_test
#    docker exec -i queue_db pg_restore -U postgres -d queue_restore_test --no-owner < backups/queue_demo.dump

# 5. проверка: одинаковые запросы к исходной и восстановленной базе, сравнение построчно
docker exec -i queue_db psql -U postgres -d queue_demo -At < db/demo/restore_check.sql > before.txt
docker exec -i queue_db psql -U postgres -d queue_restore_test -At < db/demo/restore_check.sql > after.txt
diff before.txt after.txt && echo "копия совпадает"

# 6. восстановление plain-скрипта (для сравнения форматов)
docker exec queue_db createdb -U postgres queue_restore_plain
docker exec -i queue_db psql -U postgres -d queue_restore_plain -v ON_ERROR_STOP=1 < backups/queue_demo_plain.sql

# 7. выборочно: только структура таблицы payments из custom-архива, как SQL
docker exec -i queue_db pg_restore -f - --schema-only -t payments < backups/queue_demo_*.dump
```

В PowerShell нет перенаправления `<`, а `>` в Windows PowerShell 5.1 перекодирует вывод и портит двоичный архив. Поэтому там пишите копию внутри контейнера и забирайте файлом: `docker exec queue_db pg_dump -U postgres -d queue_demo -Fc -f /tmp/queue_demo.dump`, затем `docker cp queue_db:/tmp/queue_demo.dump backups/`; для восстановления наоборот: `docker cp` в контейнер и `pg_restore -d ... /tmp/queue_demo.dump`.

## Что проверяет `restore_check.sql`

- число таблиц (`information_schema.tables`), внешних ключей (`information_schema.table_constraints`), ограничений `CHECK` и индексов (`pg_constraint`, `pg_indexes`), триггеров;
- внешние ключи поимённо для `retake_orders`, `payments`, `payment_events`, `submissions`, `entries`: столбец, куда ссылается и правило удаления (`CASCADE`, `SET NULL`, `RESTRICT`), то есть восстановились не только данные, но и правила;
- `count(*)` в ключевых таблицах, сумма оплаченных платежей, сумма баллов, максимальный номер заказа и версия миграции в `alembic_version`.

## Что получилось (07.12.2026)

| | Значение |
|---|---|
| plain-скрипт | 12 308 492 байт, 27 `CREATE TABLE`, 27 блоков `COPY` |
| custom-архив (`backup.sh`) | 1 501 307 байт (примерно в 8 раз меньше), 27 элементов `TABLE DATA` в оглавлении |
| восстановление custom в `queue_restore_test` | `diff` исходной и восстановленной базы пустой |
| восстановление plain в отдельную базу | `diff` тоже пустой (база затем удалена) |
| выборочное восстановление `-t payments --schema-only` | выдало `CREATE TABLE public.payments` |

Содержимое проверки (одинаковое для исходной и восстановленной базы):

```
tables|27              foreign_keys|37        check_constraints|27
indexes|83             triggers|2
rows|users|2           rows|students|400      rows|queue_sessions|24
rows|entries|1200      rows|submissions|1080  rows|submission_scores|3240
rows|retake_orders|20000   rows|payments|19571   rows|payment_events|16571
sum_paid|21000000.00   alembic_version|a6b7c8d9e0f1
```

27 таблиц: 24 таблицы приложения, `alembic_version` и две учебные таблицы из `demo.sql`. После доработки `demo.sql` в тот же день учебных таблиц стало три (`demo_reason_aliases`) и появилось представление `demo_payment_journal`, поэтому новая копия покажет `tables|28`; `diff` исходной и восстановленной базы от этого не меняется. Копирование после этой доработки не повторялось.

## Оговорки

- plain-скрипт содержит `ALTER TABLE ... OWNER TO app_admin` (после `roles.sql` владелец таблиц демо-базы `app_admin`). Восстановить его в другом кластере, где этой роли нет, можно, только убрав эти строки или сняв копию с `--no-owner`. `restore.sh` восстанавливает custom-архив с `--no-owner`, поэтому таблицы получают владельца `postgres`.
- `pg_dump` не сохраняет роли и `GRANT CONNECT ON DATABASE`: права на таблицы (`GRANT ... ON TABLE`) в архиве есть, а сами роли нужно создать заранее (`roles.sql` или `pg_dumpall --globals-only`).
- Копии лежат на том же компьютере. Для настоящей защиты данных их нужно хранить в другом месте и регулярно проверять восстановлением (`docs/DEPLOY.md`, раздел 4).
- Время копирования и восстановления не замерялось.
