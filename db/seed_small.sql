-- Небольшой набор тестовых данных для быстрого показа приложения (ПР_2).
-- Схема: db/create_db.sql или `alembic upgrade head`. Большой набор для
-- SQL-демо (JOIN, агрегаты, EXPLAIN на 20 000 заказов) остаётся в db/demo/seed.sql.
--
-- Что внутри: 2 преподавателя, 2 работы с критериями и вопросами,
-- 10 студентов, 2 занятия с очередью (закрытое и открытое), 5 сдач с баллами,
-- 5 заказов с платежами в статусах pending, paid, failed, refunded.
--
-- Запуск (Git Bash):
--   docker exec -i queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 < db/seed_small.sql
-- PowerShell:
--   docker cp db/seed_small.sql queue_db:/tmp/seed_small.sql
--   docker exec queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 -f /tmp/seed_small.sql
--
-- Вход: smoke_teacher / smoke-password-2026 (и smoke_teacher2 с тем же паролем).
-- Пароль только для проверочной базы. Код открытого занятия для входа студента: SMOKE2.
--
-- Повторный запуск: сначала удаляются строки преподавателей smoke-t1 и smoke-t2,
-- в том числе созданные ими через приложение (занятия, заказы, платежи),
-- потом данные вставляются заново. Строки session_events и audit_log удалить
-- нельзя (журналы только дополняются, их защищает триггер); внешних ключей
-- у них нет, поэтому повторной вставке они не мешают.

SET client_encoding = 'UTF8';
\set ON_ERROR_STOP on

DO $guard$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'seed_small.sql не запускается на рабочей базе queue_db';
    END IF;
END
$guard$;

BEGIN;

-- 1. Уборка прежних данных. Платежи и заказы защищены ON DELETE RESTRICT,
--    поэтому порядок: события -> платежи -> заказы. Занятия удаляются раньше
--    работ: сдачи ссылаются на работу с RESTRICT, а удаляются каскадом от занятия.
DELETE FROM payment_events
WHERE payment_id IN (SELECT p.id FROM payments p
                     JOIN retake_orders o ON o.id = p.order_id
                     WHERE o.teacher_id LIKE 'smoke-%');
DELETE FROM payments
WHERE order_id IN (SELECT id FROM retake_orders WHERE teacher_id LIKE 'smoke-%');
DELETE FROM retake_orders WHERE teacher_id LIKE 'smoke-%';
DELETE FROM queue_sessions WHERE teacher_id LIKE 'smoke-%';
DELETE FROM users WHERE id LIKE 'smoke-%';

-- 2. Преподаватели (пароль smoke-password-2026, хеш bcrypt).
INSERT INTO users (id, username, password_hash) VALUES
    ('smoke-t1', 'smoke_teacher',  '$2b$12$eTYyOxDy4Wqw1zBjgw5BEu4I1qR1LD9EmRlVhTk1sRGTscSI6vMoe'),
    ('smoke-t2', 'smoke_teacher2', '$2b$12$eTYyOxDy4Wqw1zBjgw5BEu4I1qR1LD9EmRlVhTk1sRGTscSI6vMoe');

-- 3. Работы: по одной у каждого преподавателя.
INSERT INTO assignments (id, teacher_id, title, description, questions_per_submission,
                         practice_enabled, created_at) VALUES
    ('smoke-a1', 'smoke-t1', 'Лабораторная: SELECT и JOIN', 'Запросы к учебной базе', 2, false,
     now() - interval '30 days'),
    ('smoke-a2', 'smoke-t2', 'Лабораторная: транзакции', 'BEGIN, COMMIT, ROLLBACK', 2, false,
     now() - interval '30 days');

-- 4. Критерии: 5 + 5 + 10 = 20 баллов на работу.
INSERT INTO assignment_criteria (id, assignment_id, name, max_points, position)
SELECT 'smoke-c' || a || '-' || c,
       'smoke-a' || a,
       (ARRAY['Код', 'Отчёт', 'Защита'])[c],
       (ARRAY[5, 5, 10])[c],
       c - 1
FROM generate_series(1, 2) AS a, generate_series(1, 3) AS c;

-- 5. Вопросы: по 4 на работу.
INSERT INTO assignment_questions (id, assignment_id, text, difficulty, topic, position, created_at)
SELECT 'smoke-q' || a || '-' || q,
       'smoke-a' || a,
       (ARRAY[ARRAY['Чем INNER JOIN отличается от LEFT JOIN?',
                    'Зачем нужен GROUP BY?',
                    'Что делает HAVING?',
                    'Когда индекс не используется?'],
              ARRAY['Что такое атомарность?',
                    'Что произойдёт при ROLLBACK?',
                    'Зачем нужен SAVEPOINT?',
                    'Что такое грязное чтение?']])[a][q],
       1 + (q - 1) % 3,
       (ARRAY['SQL', 'Транзакции'])[a],
       q - 1,
       now() - interval '30 days'
FROM generate_series(1, 2) AS a, generate_series(1, 4) AS q;

-- 6. Студенты группы ИС-21 у первого преподавателя. Ключи считаются так же,
--    как в services/identity.py: нижний регистр, без пробелов, ё -> е.
INSERT INTO students (id, teacher_id, group_key, name_key, display_name, group_name, created_at)
SELECT 'smoke-st' || n,
       'smoke-t1',
       'ис-21',
       replace(lower(regexp_replace(name, '\s', '', 'g')), 'ё', 'е'),
       name,
       'ИС-21',
       now() - interval '30 days'
FROM unnest(ARRAY['Абенов Нурлан', 'Ахметова Дана', 'Бекова Айгерим', 'Ким Артём',
                  'Ли Виктория', 'Морозов Илья', 'Нурланова Алия', 'Петров Олег',
                  'Сапаров Ерлан', 'Фёдорова Анна']) WITH ORDINALITY AS s(name, n);

-- 7. Занятия: вчерашнее закрытое (5 человек сдали) и открытое сейчас (3 ждут).
INSERT INTO queue_sessions (id, teacher_id, title, code, status, next_ticket, avg_service_seconds,
                            created_at, closed_at, group_name, assignment_id) VALUES
    ('smoke-s1', 'smoke-t1', 'ИС-21, сдача SELECT и JOIN', 'SMOKE1', 'closed', 6, 300,
     now() - interval '1 day', now() - interval '1 day' + interval '40 minutes', 'ИС-21', 'smoke-a1'),
    ('smoke-s2', 'smoke-t1', 'ИС-21, пересдача', 'SMOKE2', 'open', 4, 300,
     now() - interval '10 minutes', NULL, 'ИС-21', 'smoke-a1');

-- 8. Очередь. Токен студента в базе хранится только хешем (sha256), как в приложении.
INSERT INTO entries (id, session_id, name, token_hash, ticket, status, joined_at, called_at,
                     finished_at, sort_order, student_id)
SELECT 'smoke-e1-' || n, 'smoke-s1', st.display_name,
       encode(sha256(convert_to('smoke-token-1-' || n, 'UTF8')), 'hex'),
       n, 'done',
       s.created_at + n * interval '1 minute',
       s.created_at + n * interval '6 minutes',
       s.created_at + n * interval '6 minutes' + interval '5 minutes',
       n, st.id
FROM generate_series(1, 5) AS n
JOIN students st ON st.id = 'smoke-st' || n
JOIN queue_sessions s ON s.id = 'smoke-s1';

INSERT INTO entries (id, session_id, name, token_hash, ticket, status, joined_at, sort_order,
                     student_id)
SELECT 'smoke-e2-' || n, 'smoke-s2', st.display_name,
       encode(sha256(convert_to('smoke-token-2-' || n, 'UTF8')), 'hex'),
       n, 'waiting',
       s.created_at + n * interval '1 minute',
       n, st.id
FROM generate_series(1, 3) AS n
JOIN students st ON st.id = 'smoke-st' || (5 + n)
JOIN queue_sessions s ON s.id = 'smoke-s2';

-- 9. Сдачи на закрытом занятии, баллы по критериям и показанные вопросы.
INSERT INTO submissions (id, entry_id, session_id, assignment_id, status, started_at, ended_at,
                         duration_seconds, total_points, max_points, comment, selection_seed,
                         pool_question_ids, created_at)
SELECT 'smoke-sub' || substr(e.id, 10), e.id, e.session_id, 'smoke-a1', 'completed',
       e.called_at, e.finished_at, 300, 0, 20, '', md5(e.id), '[]'::jsonb, e.called_at
FROM entries e
WHERE e.session_id = 'smoke-s1';

INSERT INTO submission_scores (id, submission_id, criterion_id, points, comment)
SELECT 'smoke-sc' || n || '-' || c.position,
       'smoke-sub' || n,
       c.id,
       greatest(c.max_points - (n + c.position) % 4, 0),
       ''
FROM generate_series(1, 5) AS n
JOIN assignment_criteria c ON c.assignment_id = 'smoke-a1';

UPDATE submissions sub
SET total_points = sc.total
FROM (SELECT submission_id, sum(points) AS total
      FROM submission_scores WHERE submission_id LIKE 'smoke-sub%'
      GROUP BY submission_id) AS sc
WHERE sc.submission_id = sub.id;

INSERT INTO submission_questions (id, submission_id, question_id, text, difficulty, topic, position)
SELECT 'smoke-sq' || n || '-' || p, 'smoke-sub' || n, q.id, q.text, q.difficulty, q.topic, p
FROM generate_series(1, 5) AS n
CROSS JOIN generate_series(0, 1) AS p
JOIN assignment_questions q
  ON q.assignment_id = 'smoke-a1' AND q.position = (n + p * 2) % 4;

-- 10. Заметка преподавателя о студенте (страница истории студента).
INSERT INTO student_notes (id, student_id, teacher_id, text, context, created_at)
VALUES ('smoke-n1', 'smoke-st2', 'smoke-t1', 'Обещала доделать отчёт к пересдаче', 'ИС-21',
        now() - interval '1 day');

-- 11. Заказы пересдач. Номер заказа выдаёт последовательность (с 1000).
--     o1 оплачен; o2 ждёт оплаты; o3 ждёт, первая попытка отклонена;
--     o4 возвращён; o5 оплачен со второй попытки.
INSERT INTO retake_orders (id, teacher_id, assignment_id, student_id, student_name, description,
                           amount, currency, status, created_at, updated_at, paid_at, refunded_at)
SELECT 'smoke-o' || n, 'smoke-t1', 'smoke-a1', st.id, st.display_name,
       'Пересдача: SELECT и JOIN',
       1500.00, 'KZT',
       (ARRAY['paid', 'pending', 'pending', 'refunded', 'paid'])[n],
       now() - (6 - n) * interval '1 hour',
       now() - (6 - n) * interval '1 hour' + interval '10 minutes',
       CASE WHEN n IN (1, 4, 5) THEN now() - (6 - n) * interval '1 hour' + interval '5 minutes' END,
       CASE WHEN n = 4 THEN now() - (6 - n) * interval '1 hour' + interval '10 minutes' END
FROM generate_series(1, 5) AS n
JOIN students st ON st.id = 'smoke-st' || n;

INSERT INTO payments (id, order_id, amount, currency, method, status, provider, provider_tx_id,
                      pay_url, created_at, updated_at, paid_at)
SELECT 'smoke-p' || v.suffix, 'smoke-o' || v.n, 1500.00, 'KZT', v.method, v.status, 'testpay',
       'tp_smoke_' || v.suffix,
       'http://127.0.0.1:8000/mock-provider/pay/tp_smoke_' || v.suffix,
       o.created_at + v.shift, o.created_at + v.shift + interval '1 minute',
       CASE WHEN v.status IN ('paid', 'refunded') THEN o.paid_at END
FROM (VALUES (1, '1',  'qr',   'paid',     interval '1 minute'),
             (2, '2',  'qr',   'pending',  interval '1 minute'),
             (3, '3',  'card', 'failed',   interval '1 minute'),
             (4, '4',  'qr',   'refunded', interval '1 minute'),
             (5, '5a', 'card', 'failed',   interval '1 minute'),
             (5, '5b', 'qr',   'paid',     interval '3 minutes'))
     AS v(n, suffix, method, status, shift)
JOIN retake_orders o ON o.id = 'smoke-o' || v.n;

-- 12. Проверенные вебхуки: по событию на итоговый статус, у возврата ещё и paid.
INSERT INTO payment_events (id, provider, provider_event_id, payment_id, event_type, outcome,
                            amount, currency, payload, received_at)
SELECT 'smoke-ev-' || p.id || '-' || kind, p.provider, 'ev_' || p.id || '_' || kind, p.id,
       kind, 'applied', p.amount, p.currency,
       jsonb_build_object('tx_id', p.provider_tx_id, 'status', kind,
                          'amount', p.amount::text, 'currency', p.currency),
       p.updated_at
FROM payments p
CROSS JOIN LATERAL unnest(
    CASE p.status WHEN 'refunded' THEN ARRAY['paid', 'refunded']
                  WHEN 'pending' THEN ARRAY[]::text[]
                  ELSE ARRAY[p.status::text] END) AS kind
WHERE p.id LIKE 'smoke-%';

COMMIT;

SELECT * FROM (
          SELECT 'users' AS table_name, count(*) FROM users WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'assignments', count(*) FROM assignments WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'assignment_criteria', count(*) FROM assignment_criteria WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'assignment_questions', count(*) FROM assignment_questions WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'students', count(*) FROM students WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'queue_sessions', count(*) FROM queue_sessions WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'entries', count(*) FROM entries WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'submissions', count(*) FROM submissions WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'submission_scores', count(*) FROM submission_scores WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'retake_orders', count(*) FROM retake_orders WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'payments', count(*) FROM payments WHERE id LIKE 'smoke-%'
UNION ALL SELECT 'payment_events', count(*) FROM payment_events WHERE id LIKE 'smoke-%'
) AS counts ORDER BY table_name;

SELECT p.status, count(*) FROM payments p WHERE p.id LIKE 'smoke-%' GROUP BY p.status ORDER BY 1;
