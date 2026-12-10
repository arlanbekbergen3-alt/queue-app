-- Демо-данные для защиты по PostgreSQL.
-- Заполняет НАСТОЯЩИЕ таблицы проекта (схема из миграций Alembic) данными,
-- на которых осмысленны JOIN, агрегаты, оконные функции и EXPLAIN.
--
-- Как запустить (база создаётся отдельно, рабочую queue_db не трогаем):
--   docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_demo"
--   DATABASE_URL=postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_demo alembic upgrade head
--   docker exec -i queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 < db/demo/seed.sql
--
-- Скрипт можно запускать повторно: сначала он удаляет свои строки (id начинаются с 'demo-').
-- Детерминирован: одинаковые данные при каждом запуске (без random()).
-- Вход в приложение под демо-преподавателем: demo_teacher / demo-password-2026.

SET client_encoding = 'UTF8';
\set ON_ERROR_STOP on

-- Зачем: защита от случайного запуска на рабочей базе.
DO $$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'seed.sql не запускается на рабочей базе queue_db: создайте queue_demo';
    END IF;
END $$;

BEGIN;

-- 1. Удаляем прежние демо-строки. Порядок важен: платежи и заказы защищены ON DELETE RESTRICT,
--    поэтому сначала журнал вебхуков, потом платежи, потом заказы. Сессии удаляют записи
--    очереди и сдачи каскадно (ON DELETE CASCADE).
DELETE FROM payment_events WHERE payment_id LIKE 'demo-%';
DELETE FROM payments WHERE id LIKE 'demo-%';
DELETE FROM retake_orders WHERE id LIKE 'demo-%';
DELETE FROM student_notes WHERE id LIKE 'demo-%';
DELETE FROM queue_sessions WHERE id LIKE 'demo-%';
DELETE FROM students WHERE id LIKE 'demo-%';
DELETE FROM assignments WHERE id LIKE 'demo-%';
DELETE FROM users WHERE id LIKE 'demo-%';

-- 2. Преподаватели. Пароль второго не годится для входа (это не bcrypt), он нужен только для GROUP BY.
INSERT INTO users (id, username, password_hash) VALUES
    ('demo-t1', 'demo_teacher', '$2b$12$0rKnn1v2K.Du7Lw5AHnW6eKS.F4ylGxlo9dKIZWPQhrH97zHo1FcO'),
    ('demo-t2', 'demo_teacher2', 'demo-no-login');

-- 3. Работы: по 3 у каждого преподавателя.
INSERT INTO assignments (id, teacher_id, title, description, questions_per_submission,
                         practice_enabled, created_at)
SELECT 'demo-a' || t || '-' || a,
       'demo-t' || t,
       (ARRAY['Лабораторная 1: SELECT и WHERE', 'Лабораторная 2: JOIN', 'Лабораторная 3: индексы'])[a],
       'Демо-работа для защиты',
       2,
       false,
       now() - interval '200 days'
FROM generate_series(1, 2) AS t, generate_series(1, 3) AS a;

-- 4. Критерии: 3 на работу (5 + 5 + 10 = 20 баллов).
INSERT INTO assignment_criteria (id, assignment_id, name, max_points, position)
SELECT 'demo-c' || t || '-' || a || '-' || c,
       'demo-a' || t || '-' || a,
       (ARRAY['Код', 'Отчёт', 'Защита'])[c],
       (ARRAY[5, 5, 10])[c],
       c - 1
FROM generate_series(1, 2) AS t, generate_series(1, 3) AS a, generate_series(1, 3) AS c;

-- 5. Банк вопросов: 8 на работу.
INSERT INTO assignment_questions (id, assignment_id, text, difficulty, topic, position, created_at)
SELECT 'demo-q' || t || '-' || a || '-' || q,
       'demo-a' || t || '-' || a,
       'Вопрос ' || q || ' к работе ' || a,
       1 + q % 3,
       (ARRAY['SQL', 'Теория', 'Практика'])[1 + q % 3],
       q - 1,
       now() - interval '200 days'
FROM generate_series(1, 2) AS t, generate_series(1, 3) AS a, generate_series(1, 8) AS q;

-- 6. Студенты: 4 группы по 50 у каждого преподавателя (400 человек).
INSERT INTO students (id, teacher_id, group_key, name_key, display_name, group_name, created_at)
SELECT 'demo-st' || t || '-' || s,
       'demo-t' || t,
       lower('ИС-2' || (1 + s % 4)),
       lower('Студент ' || lpad(s::text, 3, '0')),
       'Студент ' || lpad(s::text, 3, '0'),
       'ИС-2' || (1 + s % 4),
       now() - interval '200 days'
FROM generate_series(1, 2) AS t, generate_series(1, 200) AS s;

-- 7. Занятия: по 12 закрытых сессий у преподавателя, каждая для одной работы и группы.
INSERT INTO queue_sessions (id, teacher_id, title, code, status, next_ticket, avg_service_seconds,
                            created_at, closed_at, group_name, assignment_id)
SELECT 'demo-s' || t || '-' || n,
       'demo-t' || t,
       'Занятие ' || n,
       'D' || t || lpad(n::text, 4, '0'),
       'closed',
       51,
       240 + n * 10,
       now() - (n * 7) * interval '1 day',
       now() - (n * 7) * interval '1 day' + interval '90 minutes',
       'ИС-2' || (1 + n % 4),
       'demo-a' || t || '-' || (1 + n % 3)
FROM generate_series(1, 2) AS t, generate_series(1, 12) AS n;

-- 8. Записи в очереди: 50 студентов группы на каждом занятии; каждый десятый ушёл, не сдав.
INSERT INTO entries (id, session_id, name, token_hash, ticket, status, joined_at, called_at,
                     finished_at, sort_order, student_id)
SELECT 'demo-e' || t || '-' || n || '-' || k,
       'demo-s' || t || '-' || n,
       'Студент ' || lpad(st::text, 3, '0'),
       md5('demo' || t || '-' || n || '-' || k),
       k,
       CASE WHEN k % 10 = 0 THEN 'left' ELSE 'done' END,
       s.created_at + k * interval '1 minute',
       CASE WHEN k % 10 = 0 THEN NULL ELSE s.created_at + k * interval '2 minutes' END,
       CASE WHEN k % 10 = 0 THEN NULL ELSE s.created_at + k * interval '2 minutes' + interval '4 minutes' END,
       k,
       'demo-st' || t || '-' || st
FROM generate_series(1, 2) AS t
CROSS JOIN generate_series(1, 12) AS n
CROSS JOIN generate_series(1, 50) AS k
JOIN queue_sessions s ON s.id = 'demo-s' || t || '-' || n
CROSS JOIN LATERAL (SELECT ((k - 1) * 4 + (n % 4)) + 1 AS st) AS pick;

-- 9. Сдачи для записей со статусом done; баллы считаются формулой, чтобы были разные места.
INSERT INTO submissions (id, entry_id, session_id, assignment_id, status, started_at, ended_at,
                         duration_seconds, total_points, max_points, comment, selection_seed,
                         pool_question_ids, created_at)
SELECT 'demo-sub-' || substr(e.id, 7),
       e.id,
       e.session_id,
       s.assignment_id,
       'completed',
       e.called_at,
       e.finished_at,
       180 + (e.ticket * 37) % 240,
       0,
       20,
       '',
       md5(e.id),
       '[]'::jsonb,
       e.called_at
FROM entries e
JOIN queue_sessions s ON s.id = e.session_id
WHERE e.id LIKE 'demo-e%' AND e.status = 'done';

INSERT INTO submission_scores (id, submission_id, criterion_id, points, comment)
SELECT 'demo-sc-' || substr(sub.id, 10) || '-' || c.position,
       sub.id,
       c.id,
       ((hashtext(sub.id || c.id) & 2147483647) % (c.max_points + 1)),
       ''
FROM submissions sub
JOIN assignment_criteria c ON c.assignment_id = sub.assignment_id
WHERE sub.id LIKE 'demo-sub-%';

UPDATE submissions sub
SET total_points = sc.total
FROM (SELECT submission_id, sum(points) AS total
      FROM submission_scores WHERE submission_id LIKE 'demo-sub-%'
      GROUP BY submission_id) AS sc
WHERE sc.submission_id = sub.id;

-- Показанные вопросы: по два на сдачу.
INSERT INTO submission_questions (id, submission_id, question_id, text, difficulty, topic, position)
SELECT 'demo-sq-' || substr(sub.id, 10) || '-' || p,
       sub.id,
       q.id,
       q.text,
       q.difficulty,
       q.topic,
       p
FROM submissions sub
CROSS JOIN generate_series(0, 1) AS p
JOIN assignment_questions q
  ON q.assignment_id = sub.assignment_id
 AND q.position = ((hashtext(sub.id) & 2147483647) + p * 3) % 8
WHERE sub.id LIKE 'demo-sub-%';

-- 10. Заметки о студентах (для демонстрации ON DELETE CASCADE).
INSERT INTO student_notes (id, student_id, teacher_id, text, context, created_at)
SELECT 'demo-n' || s, 'demo-st1-' || s, 'demo-t1', 'Обещал доделать пункт ' || (s % 5 + 1),
       'Демо', now() - interval '3 days'
FROM generate_series(1, 20) AS s;

-- 11. Заказы платных пересдач: 20 000 штук, чтобы EXPLAIN показывал разницу с индексом.
--     Объём искусственный (в жизни заказов меньше), студенты с малыми номерами заказывают
--     чаще остальных, чтобы GROUP BY и HAVING давали разные числа.
--     Статус задаётся остатком от деления номера, чтобы распределение было предсказуемым:
--     0-10 оплачен, 11-14 ждёт оплаты (ссылка выдана), 15-16 отказ, 17 возврат, 18-19 без ссылки.
INSERT INTO retake_orders (id, teacher_id, assignment_id, student_id, student_name, description,
                           amount, currency, status, created_at, updated_at, paid_at, refunded_at)
SELECT 'demo-o' || n,
       'demo-t' || t,
       'demo-a' || t || '-' || (1 + n % 3),
       'demo-st' || t || '-' || st,
       'Студент ' || lpad(st::text, 3, '0'),
       'Пересдача работы ' || (1 + n % 3),
       (1000 + (n % 5) * 500)::numeric(12, 2),
       'KZT',
       CASE WHEN n % 20 BETWEEN 0 AND 10 THEN 'paid'
            WHEN n % 20 = 17 THEN 'refunded'
            ELSE 'pending' END,
       created,
       created + interval '10 minutes',
       CASE WHEN n % 20 BETWEEN 0 AND 10 OR n % 20 = 17 THEN created + interval '5 minutes' END,
       CASE WHEN n % 20 = 17 THEN created + interval '2 days' END
FROM generate_series(1, 20000) AS n
CROSS JOIN LATERAL (
    SELECT CASE WHEN n % 4 = 0 THEN 2 ELSE 1 END AS t,
           1 + floor(200 * power(((n * 37) % 1000) / 1000.0, 2))::int AS st,
           now() - (n % 365) * interval '1 day' - (n % 600) * interval '1 minute' AS created
) AS x;

-- 12. Платежи. Каждый седьмой оплаченный заказ сначала получил отказ (два платежа на заказ).
INSERT INTO payments (id, order_id, amount, currency, method, status, provider, provider_tx_id,
                      pay_url, created_at, updated_at, paid_at)
SELECT 'demo-p' || substr(o.id, 7),
       o.id,
       o.amount,
       o.currency,
       CASE WHEN o.number % 3 = 0 THEN 'card' ELSE 'qr' END,
       CASE o.status WHEN 'paid' THEN 'paid'
                     WHEN 'refunded' THEN 'refunded'
                     ELSE CASE WHEN substr(o.id, 7)::int % 20 BETWEEN 15 AND 16 THEN 'failed'
                               ELSE 'pending' END END,
       'testpay',
       'tp_demo_' || substr(o.id, 7),
       'http://localhost:8000/mock-provider/pay/tp_demo_' || substr(o.id, 7),
       o.created_at + interval '1 minute',
       o.updated_at,
       o.paid_at
FROM retake_orders o
WHERE o.id LIKE 'demo-o%' AND substr(o.id, 7)::int % 20 NOT IN (18, 19);

INSERT INTO payments (id, order_id, amount, currency, method, status, provider, provider_tx_id,
                      pay_url, created_at, updated_at, paid_at)
SELECT 'demo-pf' || substr(o.id, 7),
       o.id, o.amount, o.currency, 'qr', 'failed', 'testpay',
       'tp_demo_f' || substr(o.id, 7),
       'http://localhost:8000/mock-provider/pay/tp_demo_f' || substr(o.id, 7),
       o.created_at + interval '30 seconds', o.created_at + interval '40 seconds', NULL
FROM retake_orders o
WHERE o.id LIKE 'demo-o%' AND o.status = 'paid' AND substr(o.id, 7)::int % 7 = 0;

-- 13. Журнал проверенных вебхуков: одно событие на итоговый статус, у возвратов ещё и paid.
INSERT INTO payment_events (id, provider, provider_event_id, payment_id, event_type, outcome,
                            amount, currency, payload, received_at)
SELECT 'demo-ev-' || p.id || '-' || kind,
       p.provider,
       'ev_' || p.id || '_' || kind,
       p.id,
       kind,
       'applied',
       p.amount,
       p.currency,
       jsonb_build_object('tx_id', p.provider_tx_id, 'status', kind, 'amount', p.amount::text,
                          'currency', p.currency),
       p.updated_at
FROM payments p
CROSS JOIN LATERAL unnest(
    CASE p.status WHEN 'refunded' THEN ARRAY['paid', 'refunded']
                  WHEN 'pending' THEN ARRAY[]::text[]
                  ELSE ARRAY[p.status] END) AS kind
WHERE p.id LIKE 'demo-%';

COMMIT;

-- Свежая статистика для планировщика, иначе EXPLAIN на новых данных врёт.
ANALYZE;

SELECT * FROM (
SELECT 'users' AS table_name, count(*) FROM users WHERE id LIKE 'demo-%'
UNION ALL SELECT 'assignments', count(*) FROM assignments WHERE id LIKE 'demo-%'
UNION ALL SELECT 'students', count(*) FROM students WHERE id LIKE 'demo-%'
UNION ALL SELECT 'queue_sessions', count(*) FROM queue_sessions WHERE id LIKE 'demo-%'
UNION ALL SELECT 'entries', count(*) FROM entries WHERE id LIKE 'demo-%'
UNION ALL SELECT 'submissions', count(*) FROM submissions WHERE id LIKE 'demo-%'
UNION ALL SELECT 'submission_scores', count(*) FROM submission_scores WHERE id LIKE 'demo-%'
UNION ALL SELECT 'retake_orders', count(*) FROM retake_orders WHERE id LIKE 'demo-%'
UNION ALL SELECT 'payments', count(*) FROM payments WHERE id LIKE 'demo-%'
UNION ALL SELECT 'payment_events', count(*) FROM payment_events WHERE id LIKE 'demo-%'
) AS counts ORDER BY table_name;
