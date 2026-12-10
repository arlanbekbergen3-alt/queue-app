-- Задания pgAgent для защиты (критерий «планировщик заданий»).
-- Выполнять в базе postgres (там, где установлено расширение pgagent), а не в базе проекта:
--   psql -U postgres -d postgres -f db/demo/pgagent_jobs.sql
-- Перед запуском: CREATE EXTENSION pgagent; служба pgAgent запущена (см. db/demo/pgagent.md).
-- Пути и имя базы ниже рассчитаны на локальный PostgreSQL 15 под Windows; поменяйте при надобности.
-- Скрипт можно запускать повторно: прежние задания с теми же именами удаляются вместе с историей.

SET client_encoding = 'UTF8';
\set ON_ERROR_STOP on

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pgagent') THEN
        RAISE EXCEPTION 'Нет расширения pgagent в базе %: выполните CREATE EXTENSION pgagent', current_database();
    END IF;
END $$;

DO $setup$
DECLARE
    target_db   text := 'queue_demo';
    job_class   integer;
    job_id      integer;
    minutes     boolean[];
    hours       boolean[];
    weekdays    boolean[] := array_fill(false, ARRAY[7]);
    monthdays   boolean[] := array_fill(false, ARRAY[32]);
    months      boolean[] := array_fill(false, ARRAY[12]);
BEGIN
    DELETE FROM pgagent.pga_job
    WHERE jobname IN ('queue: резервная копия', 'queue: закрыть забытые занятия');

    SELECT jclid INTO job_class FROM pgagent.pga_jobclass WHERE jclname = 'Routine Maintenance';
    IF job_class IS NULL THEN
        SELECT min(jclid) INTO job_class FROM pgagent.pga_jobclass;
    END IF;

    -- =================================================================================
    -- Задание 1. Резервная копия: каждый день в 03:10.
    -- Шаг типа Batch ('b'): pgAgent сохраняет код во временный .bat и запускает его от имени
    -- пользователя, под которым работает служба pgAgent. Пароль pg_dump берёт из pgpass.conf
    -- этого пользователя (в задании пароля нет).
    -- =================================================================================
    INSERT INTO pgagent.pga_job (jobjclid, jobname, jobdesc, jobhostagent, jobenabled)
    VALUES (job_class, 'queue: резервная копия',
            'pg_dump -Fc базы ' || target_db || ' в C:\pg_backups, хранить 14 дней', '', true)
    RETURNING jobid INTO job_id;

    INSERT INTO pgagent.pga_jobstep (jstjobid, jstname, jstdesc, jstenabled, jstkind, jstonerror,
                                     jstcode, jstconnstr, jstdbname)
    VALUES (job_id, 'pg_dump', 'Копия, проверка архива, удаление старых копий', true, 'b', 'f',
$bat$@echo off
set "PGBIN=C:\Program Files\PostgreSQL\15\bin"
set "BACKUP_DIR=C:\pg_backups"
set "DBNAME=queue_demo"
if not exist "%BACKUP_DIR%" mkdir "%BACKUP_DIR%"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "STAMP=%%i"
set "TARGET=%BACKUP_DIR%\%DBNAME%_%STAMP%.dump"
"%PGBIN%\pg_dump.exe" -h localhost -p 5432 -U postgres -Fc -f "%TARGET%" %DBNAME%
if errorlevel 1 exit /b 1
if not exist "%TARGET%" exit /b 2
for %%F in ("%TARGET%") do if %%~zF LSS 1024 exit /b 3
"%PGBIN%\pg_restore.exe" --list "%TARGET%" > nul
if errorlevel 1 exit /b 4
echo backup ok: %TARGET%
forfiles /p "%BACKUP_DIR%" /m %DBNAME%_*.dump /d -14 /c "cmd /c del @path" 2> nul
exit /b 0
$bat$, '', '');

    minutes := array_fill(false, ARRAY[60]);
    hours := array_fill(false, ARRAY[24]);
    minutes[1 + 10] := true;   -- минута 10 (элементы массива с 1, минуты с 0)
    hours[1 + 3] := true;      -- час 3
    INSERT INTO pgagent.pga_schedule (jscjobid, jscname, jscdesc, jscenabled, jscstart, jscend,
                                      jscminutes, jschours, jscweekdays, jscmonthdays, jscmonths)
    VALUES (job_id, 'каждый день 03:10', '', true, now(), NULL,
            minutes, hours, weekdays, monthdays, months);

    -- =================================================================================
    -- Задание 2. Закрыть забытые занятия: каждые 15 минут.
    -- Шаг типа SQL ('s') в базе проекта. Логика та же, что у фоновой задачи приложения
    -- (services/maintenance.py, close_idle_sessions): открытое занятие старше 6 часов, в котором
    -- 6 часов никто не вставал в очередь, не вызывался и не сдавал, закрывается, а незавершённые
    -- сдачи в нём отменяются с причиной session_closed (их вернёт «Открыть снова»).
    -- pg_try_advisory_xact_lock(724001): тот же ключ, что берёт приложение; если приложение
    -- как раз закрывает сессии, задание пропускает этот запуск, а не делает работу дважды.
    -- =================================================================================
    INSERT INTO pgagent.pga_job (jobjclid, jobname, jobdesc, jobhostagent, jobenabled)
    VALUES (job_class, 'queue: закрыть забытые занятия',
            'Закрывает открытые сессии без активности 6 часов', '', true)
    RETURNING jobid INTO job_id;

    INSERT INTO pgagent.pga_jobstep (jstjobid, jstname, jstdesc, jstenabled, jstkind, jstonerror,
                                     jstcode, jstconnstr, jstdbname)
    VALUES (job_id, 'close idle sessions', 'Как SESSION_AUTO_CLOSE_HOURS=6', true, 's', 'f',
$sql$DO $job$
DECLARE
    closed integer;
    cancelled integer;
BEGIN
    IF NOT pg_try_advisory_xact_lock(724001) THEN
        RAISE NOTICE 'приложение само закрывает сессии в эту минуту, пропускаем';
        RETURN;
    END IF;
    WITH idle AS (
        UPDATE queue_sessions s
        SET status = 'closed', closed_at = now()
        WHERE s.status = 'open'
          AND s.created_at < now() - interval '6 hours'
          AND NOT EXISTS (
              SELECT 1 FROM entries e
              WHERE e.session_id = s.id
                AND (e.joined_at > now() - interval '6 hours'
                     OR e.called_at > now() - interval '6 hours'
                     OR e.finished_at > now() - interval '6 hours'))
        RETURNING s.id
    ), cancelled_rows AS (
        UPDATE submissions sub
        SET status = 'cancelled', cancel_reason = 'session_closed'
        WHERE sub.session_id IN (SELECT id FROM idle) AND sub.status = 'in_progress'
        RETURNING sub.id
    )
    SELECT (SELECT count(*) FROM idle), (SELECT count(*) FROM cancelled_rows)
    INTO closed, cancelled;
    RAISE NOTICE 'закрыто занятий: %, отменено сдач: %', closed, cancelled;
END $job$;$sql$, '', target_db);

    minutes := array_fill(false, ARRAY[60]);
    hours := array_fill(false, ARRAY[24]);  -- все часы false: «каждый час»
    minutes[1 + 0] := true;
    minutes[1 + 15] := true;
    minutes[1 + 30] := true;
    minutes[1 + 45] := true;
    INSERT INTO pgagent.pga_schedule (jscjobid, jscname, jscdesc, jscenabled, jscstart, jscend,
                                      jscminutes, jschours, jscweekdays, jscmonthdays, jscmonths)
    VALUES (job_id, 'каждые 15 минут', '', true, now(), NULL,
            minutes, hours, weekdays, monthdays, months);
END $setup$;

-- Что создано.
SELECT j.jobid, j.jobname, j.jobenabled, s.jstname, s.jstkind, s.jstdbname, sc.jscname, j.jobnextrun
FROM pgagent.pga_job j
JOIN pgagent.pga_jobstep s ON s.jstjobid = j.jobid
JOIN pgagent.pga_schedule sc ON sc.jscjobid = j.jobid
WHERE j.jobname LIKE 'queue:%'
ORDER BY j.jobid;

-- ---------------------------------------------------------------------------------------
-- Управление (выполнять по одной команде, когда нужно):
--
-- Выключить и включить задание:
--   UPDATE pgagent.pga_job SET jobenabled = false WHERE jobname = 'queue: резервная копия';
--   UPDATE pgagent.pga_job SET jobenabled = true  WHERE jobname = 'queue: резервная копия';
-- Выключить только расписание (задание остаётся, его можно запускать вручную):
--   UPDATE pgagent.pga_schedule SET jscenabled = false
--   WHERE jscjobid = (SELECT jobid FROM pgagent.pga_job WHERE jobname = 'queue: резервная копия');
-- Запустить сейчас (так делает кнопка Run now в pgAdmin):
--   UPDATE pgagent.pga_job SET jobnextrun = now() WHERE jobname = 'queue: закрыть забытые занятия';
--
-- История запусков: статус r = выполняется, s = успешно, f = ошибка, i = пропущено, d = прервано.
--   SELECT j.jobname, l.jlgstatus, l.jlgstart, l.jlgduration
--   FROM pgagent.pga_joblog l JOIN pgagent.pga_job j ON j.jobid = l.jlgjobid
--   WHERE j.jobname LIKE 'queue:%' ORDER BY l.jlgstart DESC LIMIT 20;
--
-- Шаги: статус, код результата и вывод (для Batch-шагов вывод .bat; NOTICE из SQL-шагов
-- pgAgent не сохраняет, проверено: jsloutput пустой):
--   SELECT j.jobname, s.jstname, sl.jslstatus, sl.jslresult, sl.jslstart, sl.jslduration, sl.jsloutput
--   FROM pgagent.pga_jobsteplog sl
--   JOIN pgagent.pga_jobstep s ON s.jstid = sl.jsljstid
--   JOIN pgagent.pga_job j ON j.jobid = s.jstjobid
--   WHERE j.jobname LIKE 'queue:%' ORDER BY sl.jslstart DESC LIMIT 20;
--
-- Статистика: сколько запусков, сколько ошибок, среднее и максимальное время.
--   SELECT j.jobname, count(*) AS runs,
--          count(*) FILTER (WHERE l.jlgstatus = 's') AS ok,
--          count(*) FILTER (WHERE l.jlgstatus = 'f') AS failed,
--          avg(l.jlgduration) AS avg_duration, max(l.jlgduration) AS max_duration,
--          max(l.jlgstart) AS last_run
--   FROM pgagent.pga_job j LEFT JOIN pgagent.pga_joblog l ON l.jlgjobid = j.jobid
--   WHERE j.jobname LIKE 'queue:%' GROUP BY j.jobname;
--
-- Удалить задания (история удалится вместе с ними):
--   DELETE FROM pgagent.pga_job WHERE jobname LIKE 'queue:%';
