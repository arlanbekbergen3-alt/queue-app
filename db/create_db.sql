-- =====================================================================
-- Скрипт создания базы приложения «Очередь на сдачу» без Alembic (ПР_2)
-- =====================================================================
-- Схема совпадает с базой после `alembic upgrade head` (ревизия a6b7c8d9e0f1).
-- Получена командой pg_dump --schema-only --no-owner --no-privileges из
-- временной базы на последней миграции и разложена по разделам вручную.
-- Учебных таблиц demo_*, ролей app_* и данных здесь нет.
-- Тестовые данные: db/seed_small.sql (быстрый показ приложения),
-- db/demo/seed.sql (большой набор для SQL-демо).
--
-- Запуск в контейнере queue_db (PostgreSQL 15). Сначала пустая база
-- отдельной командой: CREATE DATABASE нельзя выполнить внутри транзакции,
-- а этот скрипт целиком идёт одной транзакцией.
--
--   CREATE DATABASE queue_app_new;
--
-- Git Bash:
--   docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_app_new"
--   docker exec -i queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 < db/create_db.sql
--   docker exec -i queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 < db/seed_small.sql
--
-- PowerShell (конвейер Windows PowerShell 5.1 портит кириллицу, поэтому
-- файл копируется в контейнер):
--   docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_app_new"
--   docker cp db/create_db.sql queue_db:/tmp/create_db.sql
--   docker exec queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 -f /tmp/create_db.sql
--
-- Приложение на этой базе: DATABASE_URL=postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_app_new
-- После этого `alembic current` покажет a6b7c8d9e0f1 (head), а `alembic check`
-- не найдёт расхождений с моделями; новые миграции ставятся обычным
-- `alembic upgrade head`.
--
-- Порядок: функция для триггеров -> таблицы по разделам (столбцы, CHECK,
-- первичные ключи, UNIQUE, индексы) -> внешние ключи -> триггеры -> версия
-- Alembic. Внешние ключи вынесены в конец, потому что таблицы разных
-- разделов ссылаются друг на друга (users <-> assignments и т. п.).
-- =====================================================================

\set ON_ERROR_STOP on
\set QUIET on

SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SET check_function_bodies = false;
SET client_min_messages = warning;

DO $guard$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'create_db.sql: это рабочая база queue_db, запустите скрипт в новой пустой базе';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public') THEN
        RAISE EXCEPTION 'create_db.sql: в схеме public уже есть таблицы, нужна пустая база';
    END IF;
END
$guard$;

BEGIN;

-- ---------------------------------------------------------------------
-- 0. Функция для триггеров: журналы audit_log и session_events только
--    дополняются, UPDATE и DELETE запрещены
-- ---------------------------------------------------------------------

CREATE FUNCTION audit_log_immutable() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only';
END;
$$;

-- ---------------------------------------------------------------------
-- 1. Пользователи и очередь
--    преподаватели и студенты (users), занятия, места в очереди, push-подписки, журнал событий занятия
-- ---------------------------------------------------------------------

-- users
CREATE TABLE users (
    username character varying(50) NOT NULL,
    password_hash character varying(255) NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);

ALTER TABLE users
    ADD CONSTRAINT users_username_key UNIQUE (username);

-- queue_sessions
CREATE TABLE queue_sessions (
    teacher_id character varying NOT NULL,
    title character varying(120) NOT NULL,
    code character varying(8) NOT NULL,
    status character varying(16) NOT NULL,
    next_ticket integer NOT NULL,
    avg_service_seconds integer NOT NULL,
    created_at timestamp with time zone NOT NULL,
    closed_at timestamp with time zone,
    id character varying NOT NULL,
    group_name character varying(60),
    assignment_id character varying,
    join_open boolean DEFAULT true NOT NULL,
    order_mode character varying(16) DEFAULT 'join'::character varying NOT NULL,
    ready_priority boolean DEFAULT false NOT NULL,
    ready_bonus_points integer DEFAULT 0 NOT NULL,
    ready_skip_questions integer DEFAULT 0 NOT NULL,
    lottery_at timestamp with time zone,
    deadline_at timestamp with time zone,
    questions_override integer,
    budget_declined integer,
    session_mode character varying(12) DEFAULT 'protocol'::character varying NOT NULL,
    quick_max_points integer DEFAULT 10 NOT NULL,
    presence_check character varying(16) DEFAULT 'off'::character varying NOT NULL,
    presence_interval integer DEFAULT 30 NOT NULL,
    roster_only boolean DEFAULT false NOT NULL,
    show_student_names boolean DEFAULT false NOT NULL,
    lottery_seed character varying(64),
    CONSTRAINT ck_queue_sessions_avg_positive CHECK ((avg_service_seconds > 0)),
    CONSTRAINT ck_queue_sessions_order_mode CHECK ((order_mode IN ('join', 'lottery'))),
    CONSTRAINT ck_queue_sessions_presence CHECK ((presence_check IN ('off', 'rotating_code'))),
    CONSTRAINT ck_queue_sessions_presence_interval CHECK (((presence_interval >= 30) AND (presence_interval <= 60))),
    CONSTRAINT ck_queue_sessions_questions_override CHECK (((questions_override IS NULL) OR ((questions_override >= 1) AND (questions_override <= 10)))),
    CONSTRAINT ck_queue_sessions_quick_max CHECK (((quick_max_points >= 1) AND (quick_max_points <= 100))),
    CONSTRAINT ck_queue_sessions_ready_bonus CHECK (((ready_bonus_points >= 0) AND (ready_bonus_points <= 5))),
    CONSTRAINT ck_queue_sessions_ready_skip CHECK (((ready_skip_questions >= 0) AND (ready_skip_questions <= 1))),
    CONSTRAINT ck_queue_sessions_session_mode CHECK ((session_mode IN ('queue_only', 'quick', 'protocol'))),
    CONSTRAINT ck_queue_sessions_status CHECK ((status IN ('open', 'closed')))
);

ALTER TABLE queue_sessions
    ADD CONSTRAINT queue_sessions_code_key UNIQUE (code);

ALTER TABLE queue_sessions
    ADD CONSTRAINT queue_sessions_pkey PRIMARY KEY (id);

CREATE INDEX ix_queue_sessions_assignment_id ON queue_sessions USING btree (assignment_id);
CREATE INDEX ix_queue_sessions_teacher_id ON queue_sessions USING btree (teacher_id);

-- entries
CREATE TABLE entries (
    session_id character varying NOT NULL,
    name character varying(60) NOT NULL,
    token_hash character varying(64) NOT NULL,
    ticket integer NOT NULL,
    status character varying(16) NOT NULL,
    joined_at timestamp with time zone NOT NULL,
    called_at timestamp with time zone,
    finished_at timestamp with time zone,
    id character varying NOT NULL,
    sort_order integer NOT NULL,
    not_ready boolean DEFAULT false NOT NULL,
    not_ready_count integer DEFAULT 0 NOT NULL,
    student_id character varying,
    device_hash character varying(64),
    ready_now boolean DEFAULT false NOT NULL,
    not_ready_until timestamp with time zone,
    CONSTRAINT ck_entries_status CHECK ((status IN ('waiting', 'called', 'done', 'skipped', 'left')))
);

ALTER TABLE entries
    ADD CONSTRAINT entries_pkey PRIMARY KEY (id);

ALTER TABLE entries
    ADD CONSTRAINT uq_entries_session_ticket UNIQUE (session_id, ticket);

ALTER TABLE entries
    ADD CONSTRAINT uq_entries_session_token UNIQUE (session_id, token_hash);

CREATE INDEX ix_entries_not_ready_until ON entries USING btree (not_ready_until) WHERE (not_ready_until IS NOT NULL);
CREATE INDEX ix_entries_session_status_sort ON entries USING btree (session_id, status, sort_order);
CREATE INDEX ix_entries_student_id ON entries USING btree (student_id);
CREATE UNIQUE INDEX uq_entries_one_called_per_session ON entries USING btree (session_id) WHERE ((status)::text = 'called'::text);
CREATE UNIQUE INDEX uq_entries_waiting_sort_order ON entries USING btree (session_id, sort_order) WHERE ((status)::text = 'waiting'::text);

-- push_subscriptions
CREATE TABLE push_subscriptions (
    id character varying NOT NULL,
    entry_id character varying NOT NULL,
    endpoint character varying(1000) NOT NULL,
    p256dh character varying(100) NOT NULL,
    auth character varying(40) NOT NULL,
    last_kind character varying(8),
    created_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_push_last_kind CHECK (((last_kind IS NULL) OR (last_kind IN ('next', 'called'))))
);

ALTER TABLE push_subscriptions
    ADD CONSTRAINT push_subscriptions_pkey PRIMARY KEY (id);

ALTER TABLE push_subscriptions
    ADD CONSTRAINT uq_push_entry_endpoint UNIQUE (entry_id, endpoint);

CREATE INDEX ix_push_subscriptions_entry_id ON push_subscriptions USING btree (entry_id);

-- session_events
CREATE TABLE session_events (
    seq bigint NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    session_id character varying(36) NOT NULL,
    actor_id character varying(36) NOT NULL,
    kind character varying(24) NOT NULL,
    details jsonb NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE session_events ALTER COLUMN seq ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME session_events_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

ALTER TABLE session_events
    ADD CONSTRAINT session_events_pkey PRIMARY KEY (id);

CREATE INDEX ix_session_events_session_seq ON session_events USING btree (session_id, seq);

-- ---------------------------------------------------------------------
-- 2. Протокол: работы, сдачи, баллы
--    работы с критериями и вопросами, сдачи, баллы, журнал исправлений, задания ИИ
-- ---------------------------------------------------------------------

-- assignments
CREATE TABLE assignments (
    teacher_id character varying NOT NULL,
    title character varying(120) NOT NULL,
    description text NOT NULL,
    questions_per_submission integer NOT NULL,
    practice_enabled boolean NOT NULL,
    created_at timestamp with time zone NOT NULL,
    id character varying NOT NULL,
    is_template boolean DEFAULT false NOT NULL,
    origin_author character varying(50),
    origin_space character varying(80),
    origin_title character varying(120),
    is_system boolean DEFAULT false NOT NULL,
    require_extreme_reason boolean DEFAULT false NOT NULL,
    deviation_warning boolean DEFAULT false NOT NULL,
    deviation_sigma double precision DEFAULT 2.0 NOT NULL,
    fairness_sharing boolean DEFAULT false NOT NULL,
    origin_publication_id character varying(36),
    CONSTRAINT ck_assignments_deviation_sigma CHECK (((deviation_sigma >= (0.5)::double precision) AND (deviation_sigma <= (5)::double precision))),
    CONSTRAINT ck_assignments_questions_count CHECK (((questions_per_submission >= 1) AND (questions_per_submission <= 10)))
);

ALTER TABLE assignments
    ADD CONSTRAINT assignments_pkey PRIMARY KEY (id);

ALTER TABLE assignments
    ADD CONSTRAINT uq_assignments_teacher_title UNIQUE (teacher_id, title);

CREATE INDEX ix_assignments_origin_publication_id ON assignments USING btree (origin_publication_id);
CREATE INDEX ix_assignments_teacher_id ON assignments USING btree (teacher_id);

-- assignment_criteria
CREATE TABLE assignment_criteria (
    assignment_id character varying NOT NULL,
    name character varying(80) NOT NULL,
    max_points integer NOT NULL,
    "position" integer NOT NULL,
    id character varying NOT NULL,
    levels jsonb,
    CONSTRAINT ck_criteria_max_points CHECK (((max_points >= 1) AND (max_points <= 100)))
);

ALTER TABLE assignment_criteria
    ADD CONSTRAINT assignment_criteria_pkey PRIMARY KEY (id);

ALTER TABLE assignment_criteria
    ADD CONSTRAINT uq_criteria_assignment_name UNIQUE (assignment_id, name);

CREATE INDEX ix_assignment_criteria_assignment_id ON assignment_criteria USING btree (assignment_id);

-- assignment_questions
CREATE TABLE assignment_questions (
    assignment_id character varying NOT NULL,
    text character varying(1000) NOT NULL,
    difficulty integer NOT NULL,
    topic character varying(60) NOT NULL,
    "position" integer NOT NULL,
    created_at timestamp with time zone NOT NULL,
    id character varying NOT NULL,
    CONSTRAINT ck_questions_difficulty CHECK (((difficulty >= 1) AND (difficulty <= 3)))
);

ALTER TABLE assignment_questions
    ADD CONSTRAINT assignment_questions_pkey PRIMARY KEY (id);

ALTER TABLE assignment_questions
    ADD CONSTRAINT uq_questions_assignment_text UNIQUE (assignment_id, text);

CREATE INDEX ix_assignment_questions_assignment_id ON assignment_questions USING btree (assignment_id);

-- submissions
CREATE TABLE submissions (
    entry_id character varying NOT NULL,
    session_id character varying NOT NULL,
    assignment_id character varying NOT NULL,
    status character varying(16) NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone,
    duration_seconds integer,
    total_points integer,
    max_points integer,
    comment character varying(1000) NOT NULL,
    selection_seed character varying(32) NOT NULL,
    pool_question_ids jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL,
    id character varying NOT NULL,
    attempt_number integer DEFAULT 1 NOT NULL,
    selection_usage jsonb,
    bonus_points integer DEFAULT 0 NOT NULL,
    questions_target integer,
    cancel_reason character varying(16),
    selection_session_usage jsonb,
    CONSTRAINT ck_submissions_status CHECK ((status IN ('in_progress', 'completed', 'cancelled')))
);

ALTER TABLE submissions
    ADD CONSTRAINT submissions_pkey PRIMARY KEY (id);

ALTER TABLE submissions
    ADD CONSTRAINT uq_submissions_entry UNIQUE (entry_id);

CREATE INDEX ix_submissions_assignment_status ON submissions USING btree (assignment_id, status);
CREATE INDEX ix_submissions_session_status ON submissions USING btree (session_id, status);

-- submission_questions
CREATE TABLE submission_questions (
    submission_id character varying NOT NULL,
    question_id character varying,
    text character varying(1000) NOT NULL,
    difficulty integer NOT NULL,
    topic character varying(60) NOT NULL,
    "position" integer NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE submission_questions
    ADD CONSTRAINT submission_questions_pkey PRIMARY KEY (id);

ALTER TABLE submission_questions
    ADD CONSTRAINT uq_submission_questions_position UNIQUE (submission_id, "position");

CREATE UNIQUE INDEX uq_submission_questions_question ON submission_questions USING btree (submission_id, question_id) WHERE (question_id IS NOT NULL);

-- submission_scores
CREATE TABLE submission_scores (
    submission_id character varying NOT NULL,
    criterion_id character varying NOT NULL,
    points integer NOT NULL,
    comment character varying(300) NOT NULL,
    id character varying NOT NULL,
    CONSTRAINT ck_scores_points CHECK ((points >= 0))
);

ALTER TABLE submission_scores
    ADD CONSTRAINT submission_scores_pkey PRIMARY KEY (id);

ALTER TABLE submission_scores
    ADD CONSTRAINT uq_scores_submission_criterion UNIQUE (submission_id, criterion_id);

-- audit_log
CREATE TABLE audit_log (
    seq bigint NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    submission_id character varying(36) NOT NULL,
    actor_id character varying(36) NOT NULL,
    action character varying(16) NOT NULL,
    field character varying(80) NOT NULL,
    old_value character varying(1000),
    new_value character varying(1000),
    reason character varying(300) NOT NULL,
    id character varying NOT NULL,
    request_key character varying(64),
    CONSTRAINT ck_audit_log_reason CHECK ((((action)::text <> 'correct'::text) OR (length(TRIM(BOTH FROM reason)) > 0)))
);

ALTER TABLE audit_log ALTER COLUMN seq ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME audit_log_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

ALTER TABLE audit_log
    ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);

CREATE INDEX ix_audit_log_submission_request_key ON audit_log USING btree (submission_id, request_key);
CREATE INDEX ix_audit_log_submission_seq ON audit_log USING btree (submission_id, seq);

-- ai_jobs
CREATE TABLE ai_jobs (
    teacher_id character varying NOT NULL,
    assignment_id character varying NOT NULL,
    status character varying(16) NOT NULL,
    result jsonb,
    error_code character varying(32),
    created_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone,
    approved_at timestamp with time zone,
    id character varying NOT NULL,
    CONSTRAINT ck_ai_jobs_status CHECK ((status IN ('queued', 'running', 'done', 'error')))
);

ALTER TABLE ai_jobs
    ADD CONSTRAINT ai_jobs_pkey PRIMARY KEY (id);

CREATE INDEX ix_ai_jobs_teacher_created ON ai_jobs USING btree (teacher_id, created_at);

-- ---------------------------------------------------------------------
-- 3. История студентов
--    карточки студентов, заметки преподавателя, список группы
-- ---------------------------------------------------------------------

-- students
CREATE TABLE students (
    teacher_id character varying NOT NULL,
    group_key character varying(60) NOT NULL,
    name_key character varying(60) NOT NULL,
    display_name character varying(60) NOT NULL,
    group_name character varying(60),
    auto_link boolean DEFAULT true NOT NULL,
    merged_into_id character varying,
    created_at timestamp with time zone NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE students
    ADD CONSTRAINT students_pkey PRIMARY KEY (id);

CREATE INDEX ix_students_teacher_id ON students USING btree (teacher_id);
CREATE UNIQUE INDEX uq_students_auto_key ON students USING btree (teacher_id, group_key, name_key) WHERE auto_link;

-- student_notes
CREATE TABLE student_notes (
    id character varying NOT NULL,
    student_id character varying NOT NULL,
    teacher_id character varying NOT NULL,
    text character varying(500) NOT NULL,
    context character varying(200),
    created_at timestamp with time zone NOT NULL,
    resolved_at timestamp with time zone
);

ALTER TABLE student_notes
    ADD CONSTRAINT student_notes_pkey PRIMARY KEY (id);

CREATE INDEX ix_student_notes_student_id ON student_notes USING btree (student_id);
CREATE INDEX ix_student_notes_teacher_id ON student_notes USING btree (teacher_id);

-- roster_entries
CREATE TABLE roster_entries (
    id character varying NOT NULL,
    teacher_id character varying NOT NULL,
    group_key character varying(60) NOT NULL,
    group_name character varying(60) NOT NULL,
    name_key character varying(60) NOT NULL,
    name character varying(60) NOT NULL
);

ALTER TABLE roster_entries
    ADD CONSTRAINT roster_entries_pkey PRIMARY KEY (id);

ALTER TABLE roster_entries
    ADD CONSTRAINT uq_roster_group_name UNIQUE (teacher_id, group_key, name_key);

CREATE INDEX ix_roster_teacher_group ON roster_entries USING btree (teacher_id, group_key);

-- ---------------------------------------------------------------------
-- 4. Группы (пространства предметов)
--    пространства, участники, опубликованные шаблоны работ
-- ---------------------------------------------------------------------

-- subject_spaces
CREATE TABLE subject_spaces (
    name character varying(80) NOT NULL,
    invite_code character varying(12) NOT NULL,
    owner_id character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE subject_spaces
    ADD CONSTRAINT subject_spaces_invite_code_key UNIQUE (invite_code);

ALTER TABLE subject_spaces
    ADD CONSTRAINT subject_spaces_pkey PRIMARY KEY (id);

CREATE INDEX ix_subject_spaces_owner_id ON subject_spaces USING btree (owner_id);

-- space_members
CREATE TABLE space_members (
    space_id character varying NOT NULL,
    user_id character varying NOT NULL,
    joined_at timestamp with time zone NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE space_members
    ADD CONSTRAINT space_members_pkey PRIMARY KEY (id);

ALTER TABLE space_members
    ADD CONSTRAINT uq_space_members UNIQUE (space_id, user_id);

CREATE INDEX ix_space_members_space_id ON space_members USING btree (space_id);
CREATE INDEX ix_space_members_user_id ON space_members USING btree (user_id);

-- space_publications
CREATE TABLE space_publications (
    space_id character varying NOT NULL,
    author_id character varying NOT NULL,
    title character varying(120) NOT NULL,
    published_at timestamp with time zone NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE space_publications
    ADD CONSTRAINT space_publications_pkey PRIMARY KEY (id);

CREATE INDEX ix_space_publications_author_id ON space_publications USING btree (author_id);
CREATE INDEX ix_space_publications_space_id ON space_publications USING btree (space_id);

-- space_publication_criteria
CREATE TABLE space_publication_criteria (
    publication_id character varying NOT NULL,
    name character varying(80) NOT NULL,
    max_points integer NOT NULL,
    "position" integer NOT NULL,
    id character varying NOT NULL,
    levels jsonb
);

ALTER TABLE space_publication_criteria
    ADD CONSTRAINT space_publication_criteria_pkey PRIMARY KEY (id);

CREATE INDEX ix_space_publication_criteria_publication_id ON space_publication_criteria USING btree (publication_id);

-- space_publication_questions
CREATE TABLE space_publication_questions (
    publication_id character varying NOT NULL,
    text character varying(1000) NOT NULL,
    difficulty integer NOT NULL,
    topic character varying(60) NOT NULL,
    "position" integer NOT NULL,
    id character varying NOT NULL
);

ALTER TABLE space_publication_questions
    ADD CONSTRAINT space_publication_questions_pkey PRIMARY KEY (id);

CREATE INDEX ix_space_publication_questions_publication_id ON space_publication_questions USING btree (publication_id);

-- ---------------------------------------------------------------------
-- 5. Оплата пересдач
--    заказы, платежи, проверенные события провайдера (вебхуки)
-- ---------------------------------------------------------------------

-- retake_orders
CREATE TABLE retake_orders (
    id character varying NOT NULL,
    number integer NOT NULL,
    teacher_id character varying NOT NULL,
    assignment_id character varying,
    student_id character varying,
    student_name character varying(60) NOT NULL,
    description character varying(200) NOT NULL,
    amount numeric(12,2) NOT NULL,
    currency character varying(3) NOT NULL,
    status character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    paid_at timestamp with time zone,
    refunded_at timestamp with time zone,
    CONSTRAINT ck_retake_orders_amount_positive CHECK ((amount > (0)::numeric)),
    CONSTRAINT ck_retake_orders_currency CHECK (((currency)::text ~ '^[A-Z]{3}$'::text)),
    CONSTRAINT ck_retake_orders_status CHECK ((status IN ('pending', 'paid', 'refunded')))
);

ALTER TABLE retake_orders ALTER COLUMN number ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME retake_orders_number_seq
    START WITH 1000
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);

ALTER TABLE retake_orders
    ADD CONSTRAINT retake_orders_number_key UNIQUE (number);

ALTER TABLE retake_orders
    ADD CONSTRAINT retake_orders_pkey PRIMARY KEY (id);

CREATE INDEX ix_retake_orders_assignment_id ON retake_orders USING btree (assignment_id);
CREATE INDEX ix_retake_orders_student_id ON retake_orders USING btree (student_id);
CREATE INDEX ix_retake_orders_teacher_created ON retake_orders USING btree (teacher_id, created_at);

-- payments
CREATE TABLE payments (
    id character varying NOT NULL,
    order_id character varying NOT NULL,
    amount numeric(12,2) NOT NULL,
    currency character varying(3) NOT NULL,
    method character varying(8) NOT NULL,
    status character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    provider character varying(32) NOT NULL,
    provider_tx_id character varying(64) NOT NULL,
    pay_url text NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    paid_at timestamp with time zone,
    CONSTRAINT ck_payments_amount_positive CHECK ((amount > (0)::numeric)),
    CONSTRAINT ck_payments_method CHECK ((method IN ('card', 'qr'))),
    CONSTRAINT ck_payments_status CHECK ((status IN ('pending', 'paid', 'failed', 'refunded')))
);

ALTER TABLE payments
    ADD CONSTRAINT payments_pkey PRIMARY KEY (id);

ALTER TABLE payments
    ADD CONSTRAINT uq_payments_provider_tx UNIQUE (provider, provider_tx_id);

CREATE INDEX ix_payments_order_id ON payments USING btree (order_id);
CREATE INDEX ix_payments_status_created ON payments USING btree (status, created_at);
CREATE UNIQUE INDEX uq_payments_one_pending_per_order ON payments USING btree (order_id) WHERE ((status)::text = 'pending'::text);

-- payment_events
CREATE TABLE payment_events (
    id character varying NOT NULL,
    provider character varying(32) NOT NULL,
    provider_event_id character varying(64) NOT NULL,
    payment_id character varying NOT NULL,
    event_type character varying(16) NOT NULL,
    outcome character varying(16) NOT NULL,
    amount numeric(12,2) NOT NULL,
    currency character varying(3) NOT NULL,
    payload jsonb NOT NULL,
    received_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_payment_events_outcome CHECK ((outcome IN ('applied', 'ignored')))
);

ALTER TABLE payment_events
    ADD CONSTRAINT payment_events_pkey PRIMARY KEY (id);

ALTER TABLE payment_events
    ADD CONSTRAINT payment_events_provider_event_id_key UNIQUE (provider_event_id);

CREATE INDEX ix_payment_events_payment_id ON payment_events USING btree (payment_id);

-- ---------------------------------------------------------------------
-- 6. Служебная таблица Alembic
--    номер текущей миграции
-- ---------------------------------------------------------------------

-- alembic_version
CREATE TABLE alembic_version (
    version_num character varying(32) NOT NULL
);

ALTER TABLE alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);

-- ---------------------------------------------------------------------
-- 7. Внешние ключи (связи между таблицами) по разделам
-- ---------------------------------------------------------------------

-- 1. Пользователи и очередь
ALTER TABLE queue_sessions
    ADD CONSTRAINT queue_sessions_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE SET NULL;

ALTER TABLE queue_sessions
    ADD CONSTRAINT queue_sessions_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE entries
    ADD CONSTRAINT entries_session_id_fkey FOREIGN KEY (session_id) REFERENCES queue_sessions(id) ON DELETE CASCADE;

ALTER TABLE entries
    ADD CONSTRAINT fk_entries_student_id FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE SET NULL;

ALTER TABLE push_subscriptions
    ADD CONSTRAINT push_subscriptions_entry_id_fkey FOREIGN KEY (entry_id) REFERENCES entries(id) ON DELETE CASCADE;

-- 2. Протокол: работы, сдачи, баллы
ALTER TABLE assignments
    ADD CONSTRAINT assignments_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE assignments
    ADD CONSTRAINT fk_assignments_origin_publication FOREIGN KEY (origin_publication_id) REFERENCES space_publications(id) ON DELETE SET NULL;

ALTER TABLE assignment_criteria
    ADD CONSTRAINT assignment_criteria_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE CASCADE;

ALTER TABLE assignment_questions
    ADD CONSTRAINT assignment_questions_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE CASCADE;

ALTER TABLE submissions
    ADD CONSTRAINT submissions_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE RESTRICT;

ALTER TABLE submissions
    ADD CONSTRAINT submissions_entry_id_fkey FOREIGN KEY (entry_id) REFERENCES entries(id) ON DELETE CASCADE;

ALTER TABLE submissions
    ADD CONSTRAINT submissions_session_id_fkey FOREIGN KEY (session_id) REFERENCES queue_sessions(id) ON DELETE CASCADE;

ALTER TABLE submission_questions
    ADD CONSTRAINT submission_questions_question_id_fkey FOREIGN KEY (question_id) REFERENCES assignment_questions(id) ON DELETE SET NULL;

ALTER TABLE submission_questions
    ADD CONSTRAINT submission_questions_submission_id_fkey FOREIGN KEY (submission_id) REFERENCES submissions(id) ON DELETE CASCADE;

ALTER TABLE submission_scores
    ADD CONSTRAINT submission_scores_criterion_id_fkey FOREIGN KEY (criterion_id) REFERENCES assignment_criteria(id) ON DELETE RESTRICT;

ALTER TABLE submission_scores
    ADD CONSTRAINT submission_scores_submission_id_fkey FOREIGN KEY (submission_id) REFERENCES submissions(id) ON DELETE CASCADE;

ALTER TABLE ai_jobs
    ADD CONSTRAINT ai_jobs_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE CASCADE;

ALTER TABLE ai_jobs
    ADD CONSTRAINT ai_jobs_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE CASCADE;

-- 3. История студентов
ALTER TABLE students
    ADD CONSTRAINT students_merged_into_id_fkey FOREIGN KEY (merged_into_id) REFERENCES students(id) ON DELETE SET NULL;

ALTER TABLE students
    ADD CONSTRAINT students_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE student_notes
    ADD CONSTRAINT student_notes_student_id_fkey FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE;

ALTER TABLE student_notes
    ADD CONSTRAINT student_notes_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE roster_entries
    ADD CONSTRAINT roster_entries_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE CASCADE;

-- 4. Группы (пространства предметов)
ALTER TABLE subject_spaces
    ADD CONSTRAINT subject_spaces_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE space_members
    ADD CONSTRAINT space_members_space_id_fkey FOREIGN KEY (space_id) REFERENCES subject_spaces(id) ON DELETE CASCADE;

ALTER TABLE space_members
    ADD CONSTRAINT space_members_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE space_publications
    ADD CONSTRAINT space_publications_author_id_fkey FOREIGN KEY (author_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE space_publications
    ADD CONSTRAINT space_publications_space_id_fkey FOREIGN KEY (space_id) REFERENCES subject_spaces(id) ON DELETE CASCADE;

ALTER TABLE space_publication_criteria
    ADD CONSTRAINT space_publication_criteria_publication_id_fkey FOREIGN KEY (publication_id) REFERENCES space_publications(id) ON DELETE CASCADE;

ALTER TABLE space_publication_questions
    ADD CONSTRAINT space_publication_questions_publication_id_fkey FOREIGN KEY (publication_id) REFERENCES space_publications(id) ON DELETE CASCADE;

-- 5. Оплата пересдач
ALTER TABLE retake_orders
    ADD CONSTRAINT retake_orders_assignment_id_fkey FOREIGN KEY (assignment_id) REFERENCES assignments(id) ON DELETE SET NULL;

ALTER TABLE retake_orders
    ADD CONSTRAINT retake_orders_student_id_fkey FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE SET NULL;

ALTER TABLE retake_orders
    ADD CONSTRAINT retake_orders_teacher_id_fkey FOREIGN KEY (teacher_id) REFERENCES users(id) ON DELETE RESTRICT;

ALTER TABLE payments
    ADD CONSTRAINT payments_order_id_fkey FOREIGN KEY (order_id) REFERENCES retake_orders(id) ON DELETE RESTRICT;

ALTER TABLE payment_events
    ADD CONSTRAINT payment_events_payment_id_fkey FOREIGN KEY (payment_id) REFERENCES payments(id) ON DELETE RESTRICT;

-- ---------------------------------------------------------------------
-- 8. Триггеры
-- ---------------------------------------------------------------------

CREATE TRIGGER audit_log_no_change BEFORE DELETE OR UPDATE ON audit_log FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();

CREATE TRIGGER session_events_no_change BEFORE DELETE OR UPDATE ON session_events FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();

-- ---------------------------------------------------------------------
-- 9. Версия схемы для Alembic: без этой строки `alembic upgrade head`
--    попытался бы создать таблицы заново
-- ---------------------------------------------------------------------

INSERT INTO alembic_version (version_num) VALUES ('a6b7c8d9e0f1');

COMMIT;

\echo 'create_db.sql: схема создана, версия Alembic a6b7c8d9e0f1'