# pgAgent: задания по расписанию (Windows)

pgAgent — планировщик заданий для PostgreSQL. Он хранит задания в таблицах схемы `pgagent` (обычно в базе `postgres`), а отдельная служба `pgAgent` раз в несколько секунд смотрит, какие задания пора выполнить, и выполняет их шаги: SQL-запросы в нужной базе или пакетные файлы (`.bat` на Windows).

## Важно: в Docker-образе проекта pgAgent нет

База проекта работает в контейнере `postgres:15-alpine` (`docker-compose.yml`). В этом образе нет ни расширения `pgagent`, ни программы `pgagent` (проверено: `/usr/local/share/postgresql/extension` не содержит `pgagent*`). Поэтому есть два пути:

1. **Локальный PostgreSQL 15 под Windows** (основной путь для защиты, описан ниже): ставится установщиком EDB вместе с pgAdmin, pgAgent доставляется через Stack Builder.
2. **Контейнер на Debian.** В образе `postgres:15` (не alpine) есть репозиторий PGDG, и пакет ставится командой `apt-get install postgresql-15-pgagent`; затем отдельно запускается демон `pgagent ... "hostaddr=... dbname=postgres user=postgres"`. Так я проверял SQL-задание (см. «Что проверено»), но в `docker-compose.yml` это не встроено: нужен свой Dockerfile или отдельный контейнер для демона. Batch-шаг из задания 1 на Linux не запустится, его надо переписать на `sh`.

Рабочее приложение pgAgent не нужен: оно само закрывает забытые занятия и чистит старые данные фоновыми задачами (`services/maintenance.py`, `services/retention.py`). Задания pgAgent здесь для демонстрации планировщика и на случай, когда приложение остановлено.

## Что нужно поставить на Windows

1. **PostgreSQL 15** установщиком EDB (postgresql.org → Download → Windows). В нём же pgAdmin 4 и Stack Builder. Запомните пароль пользователя `postgres` и порт (по умолчанию 5432; контейнер проекта слушает 5434, они не мешают друг другу).
2. **pgAgent**: запустите Stack Builder (меню «Пуск» → PostgreSQL 15 → Application Stack Builder) → выберите свой сервер → «Add-ons, tools and utilities» → **pgAgent (64 bit) for PostgreSQL 15**. Установщик спросит пароль `postgres` и учётную запись Windows, под которой будет работать служба `pgAgent`. Служба появится в `services.msc`.
3. **Расширение в базе `postgres`.** В pgAdmin: сервер → базы → `postgres` → Query Tool:
   ```sql
   CREATE EXTENSION pgagent;
   SELECT extversion FROM pg_extension WHERE extname = 'pgagent';
   ```
   После обновления дерева в pgAdmin у сервера появится узел **pgAgent Jobs**.
4. **Пароль для заданий без пароля в тексте.** Batch-шаг вызывает `pg_dump`, которому нужен пароль. Не пишите его в задание; создайте файл `pgpass.conf` у той учётной записи, под которой работает служба `pgAgent`:
   - своя учётная запись: `%APPDATA%\postgresql\pgpass.conf`;
   - служба под `LocalSystem`: `C:\Windows\System32\config\systemprofile\AppData\Roaming\postgresql\pgpass.conf`.

   Содержимое одной строкой: `localhost:5432:*:postgres:ВАШ_ПАРОЛЬ`. Надёжнее запустить службу под отдельной учётной записью (`services.msc` → pgAgent → Свойства → Вход в систему) и положить файл в её профиль.
5. **Демо-база** в локальном PostgreSQL. Возьмите custom-копию из [backup_demo.md](backup_demo.md) и восстановите (в «SQL Shell (psql)» или `cmd`, путь к `bin` свой):
   ```bat
   "C:\Program Files\PostgreSQL\15\bin\createdb.exe" -U postgres queue_demo
   "C:\Program Files\PostgreSQL\15\bin\pg_restore.exe" -U postgres -d queue_demo --no-owner --no-acl backups\queue_demo_XXXXXXXX-XXXXXX.dump
   ```

## Создать задания скриптом

Скрипт [pgagent_jobs.sql](pgagent_jobs.sql) создаёт оба задания (повторный запуск пересоздаёт их). В начале у него команды `psql` (`\set`), поэтому запускайте его через psql, а не через Query Tool pgAdmin:

```bat
"C:\Program Files\PostgreSQL\15\bin\psql.exe" -U postgres -d postgres -f db\demo\pgagent_jobs.sql
```

Перед запуском проверьте в скрипте путь `PGBIN` (папка `bin` вашего PostgreSQL), папку `BACKUP_DIR` (`C:\pg_backups`) и имя базы `queue_demo`.

### Задание 1 «queue: резервная копия»

| | |
|---|---|
| Шаг | `pg_dump`, тип **Batch**, при ошибке задание считается неудачным (`On error: Fail`) |
| Что делает | `pg_dump -Fc` базы `queue_demo` в `C:\pg_backups\queue_demo_ГГГГММДД-ЧЧММСС.dump`, затем проверяет, что файл есть, он не меньше 1 КБ и читается `pg_restore --list`; удаляет копии старше 14 дней (`forfiles /d -14`) |
| Код возврата | 0 успех; 1 ошибка `pg_dump`; 2 файла нет; 3 файл слишком маленький; 4 архив не читается |
| Расписание | каждый день в 03:10 |

### Задание 2 «queue: закрыть забытые занятия»

| | |
|---|---|
| Шаг | `close idle sessions`, тип **SQL**, база `queue_demo` |
| Что делает | то же, что фоновая задача приложения `close_idle_sessions`: закрывает открытые занятия старше 6 часов без активности за 6 часов (вход, вызов, сдача), незавершённые сдачи в них отменяет с причиной `session_closed` (их возвращает «Открыть снова») |
| Защита от двойной работы | `pg_try_advisory_xact_lock(724001)`: тот же ключ, что у приложения; если приложение как раз закрывает занятия, запуск пропускается |
| Расписание | каждые 15 минут (минуты 0, 15, 30, 45 каждого часа) |

## То же через pgAdmin (для показа на защите)

pgAgent Jobs → Create → pgAgent Job…:

1. **General**: Name `queue: резервная копия`, Job class `Routine Maintenance`, Enabled.
2. **Steps** → «+»: Name `pg_dump`, Kind **Batch**, Connection type Local, On error Fail; на вкладке **Code** вставьте текст `.bat` из `pgagent_jobs.sql` (между `$bat$` и `$bat$`).
3. **Schedules** → «+»: Name `каждый день 03:10`, Start сейчас; на вкладке **Repeat** выберите Hours `03`, Minutes `10` (не выбранные дни недели, дни месяца и месяцы означают «любые»).
4. Save. Для задания 2 то же, но Kind **SQL**, Database `queue_demo`, код из `$sql$ … $sql$`, Minutes `00, 15, 30, 45`.

## Проверить, включить, выключить, посмотреть историю

- **Запустить сейчас:** `UPDATE pgagent.pga_job SET jobnextrun = now() WHERE jobname = 'queue: резервная копия';` Служба подхватит задание в течение нескольких секунд.
- **Проверить копию:** в `C:\pg_backups` появился `queue_demo_*.dump`; в истории шага `jslresult = 0` и строка `backup ok: …` в выводе.
- **Выключить / включить:** `UPDATE pgagent.pga_job SET jobenabled = false|true WHERE jobname = '…';` (в pgAdmin: свойства задания → General → Enabled). Выключить только расписание: `pga_schedule.jscenabled = false`.
- **История:** `pgagent.pga_joblog` (статус `s` успех, `f` ошибка, `r` выполняется, `i` пропущено, `d` прервано; время начала и длительность), `pgagent.pga_jobsteplog` (код результата и вывод шага). Готовые запросы и статистика (число запусков, ошибок, среднее и максимальное время) в конце `pgagent_jobs.sql`. В pgAdmin то же на вкладке **Statistics** выбранного задания или шага.

## Что проверено

07.12.2026 во временном контейнере `postgres:15` (Debian) с пакетом `postgresql-15-pgagent` (pgAgent 4.2), контейнер затем удалён:

- `CREATE EXTENSION pgagent`, `pgagent_jobs.sql` выполнен дважды без ошибок, задания пересоздаются;
- pgAgent сам рассчитал следующий запуск: задание 1 на 03:10 следующего дня, задание 2 на ближайшие :00/:15/:30/:45;
- запущен настоящий демон `pgagent`, задание 2 выполнено по «Run now»: забытое занятие закрыто, идущее (вход час назад) осталось открытым, незавершённая сдача отменена с `session_closed`; статус запуска `s`, код 0;
- при занятом advisory lock 724001 запуск прошёл успешно, но занятие не закрыл (пропуск работает);
- запросы истории, статистики и выключения задания из скрипта работают;
- NOTICE из SQL-шагов pgAgent в `jsloutput` не сохраняет (поле пустое).

**Не проверено:** установка на Windows через Stack Builder, служба Windows и `pgpass.conf`, Batch-шаг задания 1 (это `.bat`, в Linux-контейнере он не запускается) и создание заданий через интерфейс pgAdmin.
