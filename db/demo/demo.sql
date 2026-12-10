-- SQL-демонстрация для защиты по PostgreSQL на НАСТОЯЩИХ таблицах проекта.
-- Перед запуском: база queue_demo на последней миграции и db/demo/seed.sql (см. db/demo/README.md).
--   docker exec -i queue_db psql -U postgres -d queue_demo -v ON_ERROR_STOP=1 < db/demo/demo.sql
-- Скрипт можно запускать повторно: учебные таблицы пересоздаются, а изменения настоящих
-- таблиц выполняются внутри BEGIN ... ROLLBACK и не сохраняются.

SET client_encoding = 'UTF8';
\set ON_ERROR_STOP on
\pset pager off

DO $$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'demo.sql не запускается на рабочей базе queue_db: используйте queue_demo';
    END IF;
END $$;

-- =====================================================================================
-- 0. Создание базы данных (выполняется отдельно, потому что CREATE DATABASE нельзя
--    выполнить внутри транзакции и из той же базы, в которой работаем):
--
--    CREATE DATABASE queue_demo WITH ENCODING 'UTF8' TEMPLATE template0;
--
-- Зачем отдельная база: демонстрация меняет схему и данные, рабочая queue_db не должна
-- это видеть. Структуру настоящих таблиц создаёт Alembic (alembic upgrade head).
-- =====================================================================================

\echo '=== 1. DDL: учебные таблицы рядом с настоящими ==='

-- Зачем: показать CREATE TABLE с PRIMARY KEY, UNIQUE, NOT NULL, DEFAULT, CHECK и FOREIGN KEY,
-- не трогая структуру настоящих таблиц приложения.
DROP VIEW IF EXISTS demo_payment_journal;
DROP TABLE IF EXISTS demo_reason_aliases;
DROP TABLE IF EXISTS demo_order_reasons;
DROP TABLE IF EXISTS demo_retake_reasons;

CREATE TABLE demo_retake_reasons (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code        varchar(20)  NOT NULL UNIQUE,
    title       varchar(100) NOT NULL,
    created_at  timestamptz  NOT NULL DEFAULT now()
);

-- Связь многие-ко-многим: у заказа может быть несколько причин, у причины много заказов.
-- ON DELETE CASCADE: удалили заказ, его связи с причинами не нужны.
-- ON DELETE RESTRICT: причину, на которую ссылаются заказы, удалить нельзя.
CREATE TABLE demo_order_reasons (
    order_id   varchar NOT NULL REFERENCES retake_orders (id) ON DELETE CASCADE,
    reason_id  integer NOT NULL REFERENCES demo_retake_reasons (id) ON DELETE RESTRICT,
    PRIMARY KEY (order_id, reason_id)
);

-- Внешний ключ на НЕ числовой столбец (code), чтобы показать поведение при UPDATE:
-- ON UPDATE CASCADE: переименовали код причины, ссылки поменялись сами.
-- (в настоящих таблицах ключи — неизменяемые uuid, поэтому там ON UPDATE не нужен)
CREATE TABLE demo_reason_aliases (
    alias        varchar(30) PRIMARY KEY,
    reason_code  varchar(20) NOT NULL
                 REFERENCES demo_retake_reasons (code) ON UPDATE CASCADE ON DELETE RESTRICT
);

\echo '=== 2. INSERT / SELECT / UPDATE / DELETE ==='

INSERT INTO demo_retake_reasons (code, title) VALUES
    ('missed', 'Пропустил занятие'),
    ('failed', 'Не сдал с первого раза'),
    ('improve', 'Хочет повысить оценку'),
    ('unused', 'Причина без заказов');

INSERT INTO demo_reason_aliases (alias, reason_code) VALUES
    ('прогул', 'missed'), ('болезнь', 'missed'), ('незачёт', 'failed');

-- INSERT ... SELECT: связываем первые 300 заказов с причинами по правилу.
INSERT INTO demo_order_reasons (order_id, reason_id)
SELECT o.id, r.id
FROM retake_orders o
JOIN demo_retake_reasons r
  ON r.code = (ARRAY['missed', 'failed', 'improve'])[1 + o.number % 3]
WHERE o.id LIKE 'demo-o%'
ORDER BY o.number
LIMIT 300;

SELECT id, code, title FROM demo_retake_reasons ORDER BY id;

UPDATE demo_retake_reasons SET title = title || ' (уважительная)' WHERE code = 'missed'
RETURNING id, code, title;

DELETE FROM demo_retake_reasons WHERE code = 'unused' RETURNING id, code;

\echo '=== 3. ALTER TABLE ==='

-- Зачем: структура меняется со временем; здесь те же операции, что делают миграции Alembic.
ALTER TABLE demo_retake_reasons ADD COLUMN fee numeric(10, 2) DEFAULT 1000;      -- добавить столбец
ALTER TABLE demo_retake_reasons RENAME COLUMN fee TO base_fee;                    -- переименовать
ALTER TABLE demo_retake_reasons ALTER COLUMN base_fee TYPE numeric(12, 2);        -- сменить тип
ALTER TABLE demo_retake_reasons ADD CONSTRAINT ck_demo_fee_positive CHECK (base_fee > 0);  -- ограничение
ALTER TABLE demo_retake_reasons ADD COLUMN note text;
ALTER TABLE demo_retake_reasons DROP COLUMN note;                                 -- удалить столбец

-- Ограничение работает: такая строка не вставится (ловим ошибку, чтобы скрипт шёл дальше).
DO $$
BEGIN
    INSERT INTO demo_retake_reasons (code, title, base_fee) VALUES ('bad', 'Отрицательная цена', -5);
EXCEPTION WHEN check_violation THEN
    RAISE NOTICE 'CHECK сработал: %', SQLERRM;
END $$;

ALTER TABLE demo_retake_reasons DROP CONSTRAINT ck_demo_fee_positive;            -- удалить ограничение

-- Изменение других ограничений столбца: NOT NULL и DEFAULT.
ALTER TABLE demo_retake_reasons ALTER COLUMN base_fee SET NOT NULL;               -- запретить NULL
ALTER TABLE demo_retake_reasons ALTER COLUMN base_fee SET DEFAULT 1500;           -- новое значение по умолчанию
INSERT INTO demo_retake_reasons (code, title) VALUES ('late', 'Опоздал на сдачу')
RETURNING code, base_fee;                                                         -- base_fee = 1500 по DEFAULT
ALTER TABLE demo_retake_reasons ALTER COLUMN base_fee DROP DEFAULT;
ALTER TABLE demo_retake_reasons ALTER COLUMN base_fee DROP NOT NULL;
-- UNIQUE как отдельное именованное ограничение: добавить и удалить.
ALTER TABLE demo_retake_reasons ADD CONSTRAINT uq_demo_reason_title UNIQUE (title);
ALTER TABLE demo_retake_reasons DROP CONSTRAINT uq_demo_reason_title;

SELECT column_name, data_type, numeric_precision, numeric_scale
FROM information_schema.columns
WHERE table_name = 'demo_retake_reasons'
ORDER BY ordinal_position;

\echo '=== 4. Ограничения целостности на настоящих таблицах ==='

-- Каждое ограничение отклоняет неправильные данные. Ошибки ловятся в DO-блоке, чтобы
-- скрипт шёл дальше; в обычном psql вы увидите тот же текст как ERROR.
DO $$
BEGIN
    BEGIN  -- PRIMARY KEY: два заказа с одним id
        INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                                   created_at, updated_at)
        VALUES ('demo-o1', 'demo-t1', 'X', 'дубль', 100, 'KZT', now(), now());
    EXCEPTION WHEN unique_violation THEN RAISE NOTICE 'PRIMARY KEY: %', SQLERRM;
    END;
    BEGIN  -- NOT NULL: заказ без суммы
        INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                                   created_at, updated_at)
        VALUES ('demo-x1', 'demo-t1', 'X', 'без суммы', NULL, 'KZT', now(), now());
    EXCEPTION WHEN not_null_violation THEN RAISE NOTICE 'NOT NULL: %', SQLERRM;
    END;
    BEGIN  -- UNIQUE: второй пользователь с тем же логином
        INSERT INTO users (id, username, password_hash) VALUES ('demo-x2', 'demo_teacher', 'x');
    EXCEPTION WHEN unique_violation THEN RAISE NOTICE 'UNIQUE: %', SQLERRM;
    END;
    BEGIN  -- CHECK: неизвестный статус платежа
        UPDATE payments SET status = 'maybe' WHERE id = 'demo-p1';
    EXCEPTION WHEN check_violation THEN RAISE NOTICE 'CHECK: %', SQLERRM;
    END;
    BEGIN  -- CHECK: сумма заказа 0
        UPDATE retake_orders SET amount = 0 WHERE id = 'demo-o1';
    EXCEPTION WHEN check_violation THEN RAISE NOTICE 'CHECK: %', SQLERRM;
    END;
    BEGIN  -- FOREIGN KEY: платёж к несуществующему заказу
        INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id,
                              pay_url, created_at, updated_at)
        VALUES ('demo-x3', 'no-such-order', 100, 'KZT', 'qr', 'testpay', 'tx-x3', 'http://x',
                now(), now());
    EXCEPTION WHEN foreign_key_violation THEN RAISE NOTICE 'FOREIGN KEY: %', SQLERRM;
    END;
    BEGIN  -- частичный UNIQUE: второй pending-платёж к заказу, у которого уже есть pending
        INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id,
                              pay_url, created_at, updated_at)
        SELECT 'demo-x4', order_id, amount, currency, 'card', 'testpay', 'tx-x4', 'http://x',
               now(), now()
        FROM payments WHERE status = 'pending' LIMIT 1;
    EXCEPTION WHEN unique_violation THEN RAISE NOTICE 'UNIQUE WHERE status=pending: %', SQLERRM;
    END;
END $$;

-- DEFAULT: статус нового заказа не передаётся, база ставит 'pending' сама.
SELECT column_name, column_default
FROM information_schema.columns
WHERE table_name = 'retake_orders' AND column_default IS NOT NULL
ORDER BY column_name;

-- ON UPDATE CASCADE на учебной таблице: меняем код причины, ссылки следуют за ним.
BEGIN;
SELECT alias, reason_code FROM demo_reason_aliases ORDER BY alias;
UPDATE demo_retake_reasons SET code = 'absent' WHERE code = 'missed';
SELECT alias, reason_code FROM demo_reason_aliases ORDER BY alias;
ROLLBACK;

-- ON UPDATE NO ACTION (по умолчанию, так у настоящих таблиц): id заказа с платежами поменять нельзя.
DO $$
BEGIN
    UPDATE retake_orders SET id = 'demo-o1-renamed' WHERE id = 'demo-o1';
EXCEPTION WHEN foreign_key_violation THEN
    RAISE NOTICE 'ON UPDATE NO ACTION сработал: %', SQLERRM;
END $$;

\echo '=== 4b. ON DELETE на настоящих таблицах (в транзакции с откатом) ==='

BEGIN;
-- Сколько всего связано со студентом demo-st1-8 до удаления.
SELECT (SELECT count(*) FROM student_notes WHERE student_id = 'demo-st1-8') AS notes,
       (SELECT count(*) FROM retake_orders WHERE student_id = 'demo-st1-8') AS orders,
       (SELECT count(*) FROM entries WHERE student_id = 'demo-st1-8') AS entries;

DELETE FROM students WHERE id = 'demo-st1-8';

-- CASCADE удалил заметки; SET NULL оставил заказы и записи очереди, но без ссылки на студента
-- (имя в заказе сохранено копией student_name, поэтому финансовая запись не теряет смысл).
SELECT (SELECT count(*) FROM student_notes WHERE student_id = 'demo-st1-8') AS notes_left,
       (SELECT count(*) FROM retake_orders
         WHERE student_id IS NULL AND student_name = 'Студент 008' AND teacher_id = 'demo-t1')
           AS orders_kept_without_student;

-- RESTRICT: заказ с платежами удалить нельзя, деньги не должны исчезать вместе с заказом.
DO $$
BEGIN
    DELETE FROM retake_orders WHERE id = 'demo-o1';
EXCEPTION WHEN foreign_key_violation THEN
    RAISE NOTICE 'RESTRICT сработал: %', SQLERRM;
END $$;

-- CASCADE на учебной таблице: удаление заказа без платежей убирает его связи с причинами.
SELECT count(*) AS links_before FROM demo_order_reasons WHERE order_id = 'demo-o18';
DELETE FROM retake_orders WHERE id = 'demo-o18';
SELECT count(*) AS links_after FROM demo_order_reasons WHERE order_id = 'demo-o18';
ROLLBACK;

\echo '=== 5. Фильтрация ==='

-- WHERE + BETWEEN + ORDER BY + LIMIT/OFFSET: вторая страница оплаченных заказов от 1500 до 2500.
SELECT number, student_name, amount, status
FROM retake_orders
WHERE status = 'paid' AND amount BETWEEN 1500 AND 2500
ORDER BY number
LIMIT 5 OFFSET 5;

-- IN и NOT IN: платежи в незавершённых статусах и всё, кроме оплаченных.
SELECT status, count(*) FROM payments WHERE status IN ('pending', 'failed') GROUP BY status;
SELECT status, count(*) FROM retake_orders WHERE status NOT IN ('paid') GROUP BY status;

-- LIKE (с учётом регистра) и ILIKE (без учёта): поиск по имени и описанию.
SELECT count(*) AS like_count FROM students WHERE display_name LIKE 'Студент 00%';
SELECT count(*) AS ilike_count FROM retake_orders WHERE description ILIKE '%ПЕРЕСДАЧА работы 2%';

-- DISTINCT: какие суммы вообще встречаются в заказах.
SELECT DISTINCT amount FROM retake_orders ORDER BY amount;

-- CASE WHEN: перевод статуса в понятный текст и категория суммы.
SELECT number,
       CASE status WHEN 'paid' THEN 'оплачен' WHEN 'refunded' THEN 'возвращён' ELSE 'ждёт' END AS status_ru,
       CASE WHEN amount >= 2500 THEN 'дорогая' WHEN amount >= 1500 THEN 'средняя' ELSE 'дешёвая' END AS price_band
FROM retake_orders
ORDER BY number
LIMIT 5;

-- EXISTS: заказы, у которых был отказ, но потом оплата прошла.
SELECT count(*) AS paid_after_decline
FROM retake_orders o
WHERE o.status = 'paid'
  AND EXISTS (SELECT 1 FROM payments p WHERE p.order_id = o.id AND p.status = 'failed');

-- NOT EXISTS: заказы, по которым ссылку на оплату ещё ни разу не выдали.
SELECT count(*) AS never_sent_to_pay
FROM retake_orders o
WHERE NOT EXISTS (SELECT 1 FROM payments p WHERE p.order_id = o.id);

\echo '=== 6. JOIN ==='

-- INNER JOIN: только заказы, у которых есть платежи.
SELECT o.number, o.student_name, p.method, p.status AS payment_status
FROM retake_orders o
INNER JOIN payments p ON p.order_id = o.id
ORDER BY o.number, p.created_at
LIMIT 5;

-- LEFT JOIN: все студенты первого преподавателя и число заметок (у большинства 0).
SELECT s.display_name, count(n.id) AS notes
FROM students s
LEFT JOIN student_notes n ON n.student_id = s.id
WHERE s.teacher_id = 'demo-t1'
GROUP BY s.id, s.display_name
ORDER BY notes DESC, s.display_name
LIMIT 5;

-- RIGHT JOIN: все заказы, включая те, у которых платежа нет (payment_status = NULL).
SELECT o.number, o.status, p.status AS payment_status
FROM payments p
RIGHT JOIN retake_orders o ON o.id = p.order_id
WHERE p.id IS NULL
ORDER BY o.number
LIMIT 5;

-- FULL JOIN: по дням сопоставляем оплаты и возвраты; дни только с одним видом событий
-- тоже попадают в результат (с NULL с другой стороны).
WITH paid AS (
    SELECT paid_at::date AS day, sum(amount) AS paid_sum
    FROM retake_orders WHERE paid_at IS NOT NULL GROUP BY 1
), refunded AS (
    SELECT refunded_at::date AS day, sum(amount) AS refunded_sum
    FROM retake_orders WHERE refunded_at IS NOT NULL GROUP BY 1
)
SELECT coalesce(paid.day, refunded.day) AS day, paid.paid_sum, refunded.refunded_sum
FROM paid
FULL JOIN refunded ON refunded.day = paid.day
ORDER BY day DESC
LIMIT 5;

-- Соединение пяти таблиц: кто, у какого преподавателя, по какой работе и с каким баллом сдал.
SELECT u.username AS teacher, a.title AS assignment, st.display_name AS student,
       sub.total_points, sub.max_points
FROM submissions sub
JOIN entries e      ON e.id = sub.entry_id
JOIN students st    ON st.id = e.student_id
JOIN assignments a  ON a.id = sub.assignment_id
JOIN users u        ON u.id = a.teacher_id
ORDER BY sub.total_points DESC, st.display_name
LIMIT 5;

\echo '=== 7. Агрегаты, GROUP BY, HAVING ==='

-- Оплаты по преподавателям и статусам: сколько, на какую сумму, средний чек, мин и макс.
SELECT u.username, p.status, count(*) AS payments, sum(p.amount) AS total,
       round(avg(p.amount), 2) AS avg_amount, min(p.amount) AS min_amount, max(p.amount) AS max_amount
FROM payments p
JOIN retake_orders o ON o.id = p.order_id
JOIN users u ON u.id = o.teacher_id
GROUP BY u.username, p.status
ORDER BY u.username, p.status;

-- Сдачи по работам; HAVING оставляет только работы, где средний балл ниже 10 из 20.
SELECT u.username, a.title, count(*) AS submissions, round(avg(sub.total_points), 2) AS avg_points,
       min(sub.total_points) AS min_points, max(sub.total_points) AS max_points
FROM submissions sub
JOIN assignments a ON a.id = sub.assignment_id
JOIN users u ON u.id = a.teacher_id
GROUP BY u.username, a.id, a.title
HAVING avg(sub.total_points) < 10
ORDER BY avg_points;

-- Студенты, оплатившие больше 100 пересдач (объём демо-данных искусственный).
SELECT student_name, teacher_id, count(*) AS paid_orders, sum(amount) AS paid_total
FROM retake_orders
WHERE status = 'paid'
GROUP BY student_name, teacher_id
HAVING count(*) > 100
ORDER BY paid_total DESC
LIMIT 5;

\echo '=== 8. Оконные функции ==='

-- Рейтинг по работе: ROW_NUMBER (без одинаковых мест), RANK (с пропусками), DENSE_RANK
-- (без пропусков) и средний балл по работе рядом с каждой строкой (AVG() OVER).
SELECT *
FROM (
    SELECT u.username, a.title, st.display_name, sub.total_points,
           row_number() OVER w AS row_num,
           rank()       OVER w AS rank,
           dense_rank() OVER w AS dense_rank,
           round(avg(sub.total_points) OVER (PARTITION BY sub.assignment_id), 2) AS avg_for_assignment
    FROM submissions sub
    JOIN entries e ON e.id = sub.entry_id
    JOIN students st ON st.id = e.student_id
    JOIN assignments a ON a.id = sub.assignment_id
    JOIN users u ON u.id = a.teacher_id
    WINDOW w AS (PARTITION BY sub.assignment_id ORDER BY sub.total_points DESC)
) AS ranked
WHERE ranked.row_num <= 5 AND ranked.username = 'demo_teacher'
ORDER BY ranked.username, ranked.title, ranked.row_num;

-- Накопительная сумма оплат по каждому преподавателю (SUM() OVER с ORDER BY внутри окна).
SELECT teacher_id, paid_at::date AS day, amount,
       sum(amount) OVER (PARTITION BY teacher_id ORDER BY paid_at, number) AS running_total
FROM retake_orders
WHERE status = 'paid' AND paid_at >= now() - interval '3 days'
ORDER BY teacher_id, paid_at, number
LIMIT 8;

-- OVER () без PARTITION BY: окно — вся выборка. Доля каждого преподавателя в общей выручке.
SELECT o.teacher_id, sum(o.amount) AS paid_total,
       round(100 * sum(o.amount) / sum(sum(o.amount)) OVER (), 1) AS share_percent,
       count(*) AS orders, sum(count(*)) OVER () AS orders_all
FROM retake_orders o
WHERE o.status = 'paid'
GROUP BY o.teacher_id
ORDER BY o.teacher_id;

\echo '=== 9. Индексы и EXPLAIN ANALYZE ==='

-- Удаляем учебные индексы, если остались от прошлого запуска.
DROP INDEX IF EXISTS demo_ix_orders_student_name;
DROP INDEX IF EXISTS demo_ix_orders_status_paid_at;

-- Одиночный индекс. Почему student_name: преподаватель ищет «все пересдачи этого студента»,
-- имя в заказе хранится копией (студента могут удалить), и по нему нет индекса.
-- Значений много (400 имён на 20 000 строк), запрос выбирает ~0,5% строк: индекс выгоден.
-- До: по student_name индекса нет, план Seq Scan по 20 000 строкам.
EXPLAIN ANALYZE
SELECT number, amount, status FROM retake_orders WHERE student_name = 'Студент 042';

CREATE INDEX demo_ix_orders_student_name ON retake_orders (student_name);
ANALYZE retake_orders;

-- После: Bitmap Index Scan или Index Scan по demo_ix_orders_student_name.
EXPLAIN ANALYZE
SELECT number, amount, status FROM retake_orders WHERE student_name = 'Студент 042';

-- Составной индекс. Почему (status, paid_at): отчёт «оплаты за последние 7 дней» фильтрует
-- по обоим столбцам. Порядок важен: сначала равенство (status), потом диапазон (paid_at);
-- индекс (paid_at, status) пришлось бы читать по всему диапазону дат для всех статусов.
EXPLAIN ANALYZE
SELECT count(*), sum(amount) FROM retake_orders
WHERE status = 'paid' AND paid_at >= now() - interval '7 days';

CREATE INDEX demo_ix_orders_status_paid_at ON retake_orders (status, paid_at);
ANALYZE retake_orders;

EXPLAIN ANALYZE
SELECT count(*), sum(amount) FROM retake_orders
WHERE status = 'paid' AND paid_at >= now() - interval '7 days';

-- Индексы, которые уже есть в проекте (создаёт миграция), включая частичный уникальный.
SELECT indexname, indexdef
FROM pg_indexes
WHERE tablename IN ('retake_orders', 'payments')
ORDER BY tablename, indexname;

-- Учебные индексы больше не нужны: каждый индекс замедляет INSERT и UPDATE.
DROP INDEX demo_ix_orders_student_name;
DROP INDEX demo_ix_orders_status_paid_at;
ANALYZE retake_orders;

\echo '=== 10. Журнал платежей: номер заказа рядом с платежом ==='

-- Представление собирает то, что требуется хранить по оплате: номер заказа, сумма, дата создания
-- платежа, способ, идентификатор транзакции провайдера, статус платежа и заказа.
-- Ключей и секретов провайдера, данных карт в базе нет (их нет ни в одной таблице).
CREATE VIEW demo_payment_journal AS
SELECT o.number        AS order_number,
       o.student_name,
       o.amount        AS order_amount,
       o.status        AS order_status,
       p.amount        AS payment_amount,
       p.currency,
       p.method,
       p.provider,
       p.provider_tx_id,
       p.status        AS payment_status,
       p.created_at    AS payment_created_at,
       p.paid_at,
       (SELECT count(*) FROM payment_events ev WHERE ev.payment_id = p.id) AS webhook_events
FROM payments p
JOIN retake_orders o ON o.id = p.order_id;

SELECT order_number, order_amount, method, provider_tx_id, payment_status, order_status,
       payment_created_at::timestamp(0) AS created
FROM demo_payment_journal
ORDER BY payment_created_at DESC
LIMIT 5;

\echo '=== Готово ==='
