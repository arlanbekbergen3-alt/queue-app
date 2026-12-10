-- Роли и права для защиты (критерий «пользователи и права»).
-- Запуск на демо-базе (не на рабочей queue_db):
--   docker exec -i queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 < db/demo/roles.sql
-- Проверка: db/demo/roles_check.sql.
--
-- Важно: роли в PostgreSQL общие для всего сервера (кластера), а права выдаются в конкретной базе.
-- Поэтому роли создаются без LOGIN (войти под ними нельзя, ими пользуются через SET ROLE или
-- через членство), и ни одна из них не SUPERUSER. Рабочее приложение по-прежнему подключается
-- своим пользователем из DATABASE_URL и этих ролей не касается.
--
-- Скрипт можно запускать повторно: роли создаются, если их нет, права сначала отзываются.

SET client_encoding = 'UTF8';
\set ON_ERROR_STOP on

DO $$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'roles.sql выполняется на демо-базе queue_demo, а не на рабочей queue_db';
    END IF;
END $$;

-- 1. Роли. NOSUPERUSER NOCREATEDB NOCREATEROLE записаны явно, чтобы это было видно на защите.
DO $$
DECLARE
    name text;
BEGIN
    FOREACH name IN ARRAY ARRAY['app_admin', 'app_manager', 'app_user'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = name) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE', name);
        END IF;
    END LOOP;
END $$;

-- 2. Начинаем с чистого листа: отзываем всё, что могло остаться от прошлого запуска.
--    Сначала возвращаем владение таблицами postgres, иначе app_admin нельзя «обнулить».
DO $$
DECLARE
    t record;
BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO postgres', t.tablename);
    END LOOP;
END $$;
ALTER DEFAULT PRIVILEGES FOR ROLE app_admin IN SCHEMA public REVOKE ALL ON TABLES FROM app_manager, app_user;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM app_admin, app_manager, app_user;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM app_admin, app_manager, app_user;
REVOKE ALL ON SCHEMA public FROM app_admin, app_manager, app_user;

-- Зачем: по умолчанию подключаться к любой базе может PUBLIC (все роли). Закрываем демо-базу
-- и открываем её только нашим ролям и владельцу.
REVOKE CONNECT ON DATABASE queue_demo FROM PUBLIC;
GRANT CONNECT ON DATABASE queue_demo TO app_admin, app_manager, app_user;
GRANT USAGE ON SCHEMA public TO app_admin, app_manager, app_user;

-- 3. app_admin управляет структурой: владеет таблицами демо-базы (ALTER, DROP, индексы
--    доступны только владельцу) и может создавать новые таблицы в схеме public.
GRANT CREATE ON SCHEMA public TO app_admin;
DO $$
DECLARE
    t record;
BEGIN
    FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
        EXECUTE format('ALTER TABLE public.%I OWNER TO app_admin', t.tablename);
    END LOOP;
END $$;

-- 4. app_manager читает и добавляет данные во всех таблицах, включая платежи; меняет только
--    определённые столбцы (права на столбцы), не удаляет строки и не трогает структуру
--    (нет CREATE на схеме и он не владелец таблиц).
GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO app_manager;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO app_manager;
--    Исправить описание заказа и написание имени студента можно; сумму, статус и даты оплаты
--    нельзя: их меняет только приложение после подтверждения провайдера.
GRANT UPDATE (description) ON retake_orders TO app_manager;
GRANT UPDATE (display_name) ON students TO app_manager;

-- 5. app_user: обычная работа с очередью и сдачами.
--    Видит рабочие таблицы, пишет в очередь, сдачи и заметки.
GRANT SELECT ON queue_sessions, entries, students, assignments, assignment_criteria,
    assignment_questions, submissions, submission_scores, submission_questions, student_notes,
    retake_orders, roster_entries
    TO app_user;
GRANT INSERT, UPDATE ON entries, submissions, submission_scores, submission_questions,
    student_notes
    TO app_user;
--    Журналы только читает: записывать в audit_log и session_events может приложение-владелец
--    (у журналов есть ещё и триггер, запрещающий UPDATE и DELETE всем).
GRANT SELECT ON audit_log, session_events TO app_user;
--    Права на столбцы: имя преподавателя видно, хеш пароля нет.
GRANT SELECT (id, username) ON users TO app_user;
--    payments и payment_events app_user не получает вовсе: денежные данные видят только
--    менеджер и администратор.

--    app_admin не получает CREATEROLE: роли общие для всего сервера, и в PostgreSQL 15 такой
--    атрибут позволил бы менять любые не-суперпользовательские роли, в том числе чужих баз.
--    Правами на свои таблицы владелец (app_admin) управляет сам: GRANT и REVOKE (см. roles_check.sql).

-- 6. Права по умолчанию: таблицы, которые app_admin создаст позже, менеджер сразу сможет читать.
ALTER DEFAULT PRIVILEGES FOR ROLE app_admin IN SCHEMA public GRANT SELECT ON TABLES TO app_manager;

-- 7. Что получилось: таблица прав по ролям (has_table_privilege проверяет и прямые права,
--    и права через членство в ролях).
SELECT r.role,
       t.tablename,
       has_table_privilege(r.role, 'public.' || t.tablename, 'SELECT') AS can_select,
       has_table_privilege(r.role, 'public.' || t.tablename, 'INSERT') AS can_insert,
       has_table_privilege(r.role, 'public.' || t.tablename, 'UPDATE') AS can_update,
       has_table_privilege(r.role, 'public.' || t.tablename, 'DELETE') AS can_delete
FROM (VALUES ('app_admin'), ('app_manager'), ('app_user')) AS r(role)
CROSS JOIN (VALUES ('entries'), ('audit_log'), ('session_events'), ('retake_orders'),
                   ('payments'), ('payment_events')) AS t(tablename)
ORDER BY r.role, t.tablename;

-- Права на отдельные столбцы (в таблице выше они не видны, там права на таблицу целиком).
SELECT r.role, c.tbl, c.col,
       has_column_privilege(r.role, 'public.' || c.tbl, c.col, 'UPDATE') AS can_update_column
FROM (VALUES ('app_manager'), ('app_user')) AS r(role)
CROSS JOIN (VALUES ('retake_orders', 'description'), ('retake_orders', 'amount'),
                   ('retake_orders', 'status'), ('students', 'display_name')) AS c(tbl, col)
ORDER BY r.role, c.tbl, c.col;

SELECT rolname, rolsuper, rolcanlogin, rolcreatedb, rolcreaterole
FROM pg_roles WHERE rolname LIKE 'app\_%' ORDER BY rolname;

-- Подключение под отдельным пользователем (документировано, скриптом НЕ выполняется):
-- пользователь с паролем получает права роли через членство. Пароль задавайте свой,
-- в репозиторий его не записывайте.
--
--   CREATE ROLE report_reader LOGIN PASSWORD '<свой пароль>' IN ROLE app_user;
--   psql "postgresql://report_reader:<пароль>@localhost:5434/queue_demo"
--
-- Удалить всё, что создал этот скрипт (сначала права и владение, потом роли):
--   ALTER TABLE ... OWNER TO postgres;           -- для каждой таблицы, см. шаг 2
--   REASSIGN OWNED BY app_admin TO postgres;      -- в каждой базе, где роль что-то владеет
--   DROP OWNED BY app_admin, app_manager, app_user;
--   DROP ROLE app_admin, app_manager, app_user;
