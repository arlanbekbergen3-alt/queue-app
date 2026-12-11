# pgAgent на вашем компьютере: чек-лист (критерий 12)

Общее описание заданий: [pgagent.md](pgagent.md). Здесь — что сделать руками именно на вашем Windows.

## Что уже установлено (проверено 07.12.2026, только чтение, ничего не менялось)

| Что | Найдено |
|---|---|
| PostgreSQL | служба `postgresql-x64-18`, **версия 18.4**, порт **5432**, запускается автоматически, работает. Папка `D:\Program Files\PostgreSQL\17\` (называется «17», но версия сервера 18: `data\PG_VERSION` = 18) |
| pgAgent | служба `pgagent-pg18`, **pgAgent 4.2.3**, автозапуск, работает от учётной записи Windows `.\postgres`, подключается к `host=localhost port=5432 user=postgres dbname=postgres` |
| расширение pgagent | файл `share\extension\pgagent.control` есть; **создано ли расширение в базе `postgres`, не проверено** (для этого нужен пароль `postgres`, которого у меня нет) |
| pgAdmin | 9.15, `D:\Program Files\PostgreSQL\17\pgAdmin 4` |
| утилиты | `D:\Program Files\PostgreSQL\17\bin\pg_dump.exe`, `pg_restore.exe`, `psql.exe` (версия 18.4) |
| `pgpass.conf` службы | `C:\Users\postgres\AppData\Roaming\postgresql\pgpass.conf` **не найден** (или нет прав его увидеть; профиль `C:\Users\postgres` есть) |
| папка копий `C:\pg_backups` | нет |

Ставить через Stack Builder ничего не нужно: pgAgent уже установлен.

## Быстрый путь: шаги 1–4 одним скриптом

PowerShell **от имени администратора**, в папке проекта (Docker и `queue_db` должны быть запущены):

```powershell
powershell -ExecutionPolicy Bypass -File db\demo\pgagent_setup.ps1 -BackupEveryHalfHour
```

Скрипт спросит пароль `postgres` локального сервера скрытым вводом и выполнит по порядку:
1. создаст расширение `pgagent`;
2. перенесёт `queue_demo` из Docker на локальный сервер. Если база там уже есть, не тронет её;
3. запишет `pgpass.conf` в профиль службы. Если строка для `localhost:5432` уже есть, оставит её;
4. создаст `C:\pg_backups`;
5. создаст оба задания из `pgagent_jobs.sql` с путём `D:\Program Files\PostgreSQL\17\bin`;
6. перезапустит службу, запустит оба задания один раз и покажет результат каждого шага: `s` — успех, `f` — ошибка.

Пароль хранится только в `pgpass.conf` службы, в проект и задания он не попадает.

`-BackupEveryHalfHour` временно ставит копию каждые 30 минут, чтобы к защите набралась история запусков. После защиты запустите скрипт без этого ключа: задания пересоздадутся с расписанием 03:10, а прежняя история удалится.

Пути другие — передайте их параметрами `-PgBin`, `-Port`, `-Service`, `-BackupDir`. Вручную те же действия описаны в шагах 1–5 ниже.

## Шаг 1. Расширение pgagent

pgAdmin → ПКМ **Servers → Register → Server…**: Host `localhost`, Port `5432`, Username `postgres`, пароль от локального PostgreSQL (его задавали при установке). Если сервер уже зарегистрирован, просто откройте его.

- Если у сервера уже есть узел **pgAgent Jobs**, расширение создано, переходите к шагу 2.
- Если узла нет: ПКМ по базе `postgres` → **Query Tool** → выполнить:
  ```sql
  CREATE EXTENSION IF NOT EXISTS pgagent;
  SELECT extversion FROM pg_extension WHERE extname = 'pgagent';
  ```
  Затем ПКМ по серверу → Refresh. Узел **pgAgent Jobs** должен появиться. Если служба pgAgent запускалась раньше, чем появилось расширение, перезапустите её: `services.msc` → «PostgreSQL Scheduling Agent - pgagent-pg18» → Перезапустить.

## Шаг 2. База проекта в локальном PostgreSQL

Задания работают с базой `queue_demo` на локальном сервере (порт 5432), а не в Docker. Перенесите её custom-копией.

Git Bash, в папке проекта:
```bash
docker exec queue_db pg_dump -U postgres -d queue_demo -Fc -f /tmp/queue_demo.dump
MSYS_NO_PATHCONV=1 docker cp queue_db:/tmp/queue_demo.dump backups/queue_demo.dump
```
Затем `cmd` или PowerShell (спросит пароль локального `postgres`):
```bat
"D:\Program Files\PostgreSQL\17\bin\createdb.exe" -h localhost -p 5432 -U postgres queue_demo
"D:\Program Files\PostgreSQL\17\bin\pg_restore.exe" -h localhost -p 5432 -U postgres -d queue_demo --no-owner --no-acl backups\queue_demo.dump
```
`pg_restore` 18 читает копии, снятые `pg_dump` 15. Флаги `--no-owner --no-acl` нужны, потому что ролей `app_*` на локальном сервере нет.

## Шаг 3. Пароль для Batch-шага без пароля в задании

Batch-шаг выполняется от имени Windows-пользователя **postgres** (под ним работает служба), поэтому `pg_dump` ищет пароль в его профиле. Откройте PowerShell **от имени администратора**:

```powershell
New-Item -ItemType Directory -Force 'C:\Users\postgres\AppData\Roaming\postgresql'
Set-Content -Encoding ascii 'C:\Users\postgres\AppData\Roaming\postgresql\pgpass.conf' 'localhost:5432:*:postgres:ВАШ_ПАРОЛЬ'
icacls 'C:\Users\postgres\AppData\Roaming\postgresql\pgpass.conf' /inheritance:r /grant:r 'postgres:R' 'Administrators:F'
New-Item -ItemType Directory -Force 'C:\pg_backups'
icacls 'C:\pg_backups' /grant 'postgres:(OI)(CI)M'
```

Если файл уже существует (его мог создать установщик pgAgent, а я просто не увидел его из-за прав), откройте его и проверьте строку для `localhost:5432`, а не перезаписывайте вслепую. Пароль хранится только в этом файле: в задании и в базе его нет.

## Шаг 4. Что поменять в `pgagent_jobs.sql` под этот компьютер

| Строка | Сейчас | Нужно |
|---|---|---|
| 52 (`set "PGBIN=…"`) | `C:\Program Files\PostgreSQL\15\bin` | `D:\Program Files\PostgreSQL\17\bin` |
| 53 (`BACKUP_DIR`) | `C:\pg_backups` | оставить (папка создана на шаге 3) |
| 54 (`DBNAME`) и 20 (`target_db`) | `queue_demo` | оставить, если база восстановлена под этим именем |
| 58 (`-p 5432`) | 5432 | оставить: локальный сервер на 5432 |

Создать оба задания скриптом (cmd, в папке проекта):
```bat
"D:\Program Files\PostgreSQL\17\bin\psql.exe" -h localhost -p 5432 -U postgres -d postgres -f db\demo\pgagent_jobs.sql
```
Или вручную в pgAdmin (шаг 5): для защиты это нагляднее, так как PDF требует показать создание Job.

## Шаг 5. Создание заданий в pgAdmin

Сервер (5432) → ПКМ **pgAgent Jobs → Create → pgAgent Job…**

**Задание 1 «queue: резервная копия»**
1. **General**:
   - Name `queue: резервная копия`;
   - Enabled ✔;
   - Job class `Routine Maintenance`.
2. **Steps** → «+» → раскрыть строку (карандаш):
   - Name `pg_dump`, Enabled ✔;
   - Kind **Batch**, Connection type **Local**, On error **Fail**;
   - вкладка **Code**: вставить текст `.bat` из `pgagent_jobs.sql`, строки 51–66 (от `@echo off` до `exit /b 0`), с исправленным `PGBIN`.
3. **Schedules** → «+»:
   - Name `каждый день 03:10`, Enabled ✔, Start — сейчас;
   - вкладка **Repeat**: Hours `03`, Minutes `10`;
   - дни недели, дни месяца и месяцы не выбирать: это значит «любые».
4. **Save**.

**Задание 2 «queue: закрыть забытые занятия»**
1. **General**: Name `queue: закрыть забытые занятия`, Enabled ✔.
2. **Steps** → «+»:
   - Name `close idle sessions`;
   - Kind **SQL**, Connection type **Local**, Database **queue_demo**, On error **Fail**;
   - Code: текст между `$sql$` и `$sql$` (строки 95–125, от `DO $job$` до `END $job$;`).
3. **Schedules** → «+»: Name `каждые 15 минут`; Repeat → Minutes `00`, `15`, `30`, `45`.
4. **Save**.

PDF требует, чтобы задания **реально запускались по расписанию**. Создайте их заранее, хотя бы за день: задание 2 наберёт десятки запусков, задание 1 сработает ночью в 03:10. Если времени мало, временно поставьте заданию 1 Minutes `00, 30` (каждые полчаса) и верните 03:10 после защиты.

## Шаг 6. Показ на защите

| Что | Как |
|---|---|
| Запустить сейчас | ПКМ по заданию → **Run now** |
| Выключить и включить | ПКМ по заданию → Properties → General → снять или поставить **Enabled** → Save (или SQL: `UPDATE pgagent.pga_job SET jobenabled = false WHERE jobname = 'queue: резервная копия';`) |
| История | выделить задание → вкладка **Statistics** справа: время запуска, статус, длительность; у шага — код результата и вывод `.bat` |
| История SQL-запросом | `SELECT j.jobname, l.jlgstatus, l.jlgstart, l.jlgduration FROM pgagent.pga_joblog l JOIN pgagent.pga_job j ON j.jobid = l.jlgjobid ORDER BY l.jlgstart DESC LIMIT 20;` (статус `s` — успех, `f` — ошибка) |
| Статистика | запрос «Статистика» в конце `pgagent_jobs.sql`: число запусков, успешных, ошибок, среднее и максимальное время |
| Файл копии создан | `dir C:\pg_backups` — файл `queue_demo_ГГГГММДД-ЧЧММСС.dump`; проверка архива: `"D:\Program Files\PostgreSQL\17\bin\pg_restore.exe" --list C:\pg_backups\queue_demo_….dump`. В выводе шага в Statistics строка `backup ok: …` |
| Работа задания 2 | до запуска создайте «забытое» занятие (SQL ниже), Run now, затем `SELECT status, closed_at FROM queue_sessions WHERE id = 'demo-agent-s1';` → `closed` |

Забытое занятие для задания 2 (в `queue_demo` локального сервера):
```sql
INSERT INTO queue_sessions (id, code, title, teacher_id, status, next_ticket,
                            avg_service_seconds, created_at)
SELECT 'demo-agent-s1', 'AGENT1', 'Забытое занятие', 'demo-t1', 'open', 1, 300,
       now() - interval '8 hours'
WHERE NOT EXISTS (SELECT 1 FROM queue_sessions WHERE id = 'demo-agent-s1');
```
Повторить показ: `UPDATE queue_sessions SET status = 'open', closed_at = NULL WHERE id = 'demo-agent-s1';`

## Если не работает

- **Задание висит в статусе `r` или не запускается:** служба pgAgent не запущена или не видит расширение. Перезапустите службу и проверьте журнал Windows: Просмотр событий → Журналы Windows → Приложение, источник pgAgent.
- **Batch-шаг падает с кодом 1:** `pg_dump` не получил пароль. Проверьте `pgpass.conf` в профиле `postgres` (шаг 3).
- **Код 2–4:** нет файла, файл слишком маленький или архив не читается (подробно в `pgagent.md`).

## Что проверено на Windows

10.12.2026 `pgagent_setup.ps1 -BackupEveryHalfHour` запущен от администратора, пароль вводил владелец компьютера. Видно со стороны файлов (локальную базу без пароля я не опрашивал):
- в `C:\pg_backups` появилась копия `queue_demo_20261210-125646.dump`, 1,5 МБ. Значит, служба pgAgent выполнила Batch-шаг задания 1, а `pg_dump` 18 получил пароль из `pgpass.conf` службы;
- рядом лежат перенесённая из Docker копия `seed\queue_demo_from_docker.dump` и `seed\pgagent_jobs_local.sql` с исправленным `PGBIN`.

**Не проверено мной:**
- результат задания 2 (SQL-шаг): скрипт выводит его в окне администратора;
- запуски по расписанию после первого ручного запуска. История — во вкладке Statistics в pgAdmin или запросом из шага 6;
- создание заданий вручную через pgAdmin (скрипт создаёт их SQL-ом).

SQL-задание 2 и сам скрипт `pgagent_jobs.sql` проверены под pgAgent 4.2 во временном Linux-контейнере с PostgreSQL 15 (подробно в `pgagent.md`). Под PostgreSQL 18 скрипт не запускался.

Вставка «забытого занятия» и SQL задания 2 проверены 07.12.2026 на `queue_demo` в Docker (PostgreSQL 15) в транзакции с откатом: занятие стало `closed`, `closed_at` заполнен. На локальном PostgreSQL 18 не запускались.
