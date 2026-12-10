-- Транзакции и ACID на сценарии заказа и оплаты (критерий 9, часть A).
-- Перед запуском: база queue_demo на последней миграции и db/demo/seed.sql (см. db/demo/README.md).
--   docker exec -i queue_db psql -U postgres -d queue_demo < db/demo/transactions.sql
-- Ошибки в разделах 3 и 4 ОЖИДАЕМЫ: они показывают, что транзакция не оставляет половину данных.
-- Скрипт можно запускать повторно: в начале он удаляет свои строки (id начинаются с 'demo-tx-').
--
-- То же самое делает приложение: services/payments.py, PaymentsService.handle_webhook. Заказ и
-- платёж блокируются (SELECT ... FOR UPDATE) в порядке «заказ, затем платёж», событие вебхука
-- записывается, статусы меняются, и всё фиксируется одним COMMIT; при любой ошибке rollback.

SET client_encoding = 'UTF8';
\set ON_ERROR_STOP on
\pset pager off

DO $$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'transactions.sql не запускается на рабочей базе queue_db: используйте queue_demo';
    END IF;
END $$;

DELETE FROM payment_events WHERE id LIKE 'demo-tx-%';
DELETE FROM payments WHERE id LIKE 'demo-tx-%';
DELETE FROM retake_orders WHERE id LIKE 'demo-tx-%';

-- Уровень изоляции по умолчанию в PostgreSQL: read committed.
SHOW transaction_isolation;

\echo '=== 1. BEGIN ... COMMIT: связанные операции одной транзакцией ==='

-- Шаг 1 приложения: заказ и первый платёж (ссылка выдана, ждём оплату).
BEGIN;
INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                           created_at, updated_at)
VALUES ('demo-tx-o1', 'demo-t1', 'Студент 001', 'Пересдача (транзакции)', 2000, 'KZT', now(), now())
RETURNING number, status;
INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id, pay_url,
                      created_at, updated_at)
VALUES ('demo-tx-p1', 'demo-tx-o1', 2000, 'KZT', 'qr', 'testpay', 'tp_demo_tx1',
        'http://127.0.0.1:8000/mock-provider/pay/tp_demo_tx1', now(), now())
RETURNING provider_tx_id, status;
COMMIT;

-- Шаг 2 приложения: пришёл проверенный вебхук «оплачено». Три изменения в трёх таблицах
-- либо применяются все вместе, либо ни одно.
BEGIN;
SELECT number, status FROM retake_orders WHERE id = 'demo-tx-o1' FOR UPDATE;
SELECT provider_tx_id, status FROM payments WHERE id = 'demo-tx-p1' FOR UPDATE;
INSERT INTO payment_events (id, provider, provider_event_id, payment_id, event_type, outcome,
                            amount, currency, payload, received_at)
VALUES ('demo-tx-e1', 'testpay', 'evt_demo_tx1', 'demo-tx-p1', 'paid', 'applied', 2000, 'KZT',
        '{"tx_id": "tp_demo_tx1", "status": "paid"}', now());
UPDATE payments SET status = 'paid', paid_at = now(), updated_at = now() WHERE id = 'demo-tx-p1';
UPDATE retake_orders SET status = 'paid', paid_at = now(), updated_at = now() WHERE id = 'demo-tx-o1';
COMMIT;

SELECT o.number, o.status AS order_status, p.status AS payment_status, p.method,
       p.provider_tx_id, count(e.id) AS events
FROM retake_orders o
JOIN payments p ON p.order_id = o.id
LEFT JOIN payment_events e ON e.payment_id = p.id
WHERE o.id = 'demo-tx-o1'
GROUP BY o.number, o.status, p.status, p.method, p.provider_tx_id;

\echo '=== 2. Atomicity (атомарность): ROLLBACK отменяет всё, что сделано в транзакции ==='

BEGIN;
INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                           created_at, updated_at)
VALUES ('demo-tx-o2', 'demo-t1', 'Студент 002', 'Заказ, который отменят', 1500, 'KZT', now(), now());
INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id, pay_url,
                      created_at, updated_at)
VALUES ('demo-tx-p2', 'demo-tx-o2', 1500, 'KZT', 'card', 'testpay', 'tp_demo_tx2', 'http://x', now(), now());
-- Внутри транзакции обе строки видны.
SELECT (SELECT count(*) FROM retake_orders WHERE id = 'demo-tx-o2') AS orders_inside,
       (SELECT count(*) FROM payments WHERE id = 'demo-tx-p2') AS payments_inside;
ROLLBACK;
-- После ROLLBACK нет ни заказа, ни платежа: «всё или ничего».
SELECT (SELECT count(*) FROM retake_orders WHERE id = 'demo-tx-o2') AS orders_after_rollback,
       (SELECT count(*) FROM payments WHERE id = 'demo-tx-p2') AS payments_after_rollback;

\echo '=== 3. Consistency (согласованность): ошибка в середине не оставляет половину данных ==='
\echo 'ожидаем две ошибки: CHECK ck_payments_amount_positive и «current transaction is aborted»'

\set ON_ERROR_STOP off
BEGIN;
INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                           created_at, updated_at)
VALUES ('demo-tx-o3', 'demo-t1', 'Студент 003', 'Заказ с ошибкой в платеже', 1000, 'KZT', now(), now());
-- Сумма 0 нарушает CHECK: транзакция переходит в состояние «прервана».
INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id, pay_url,
                      created_at, updated_at)
VALUES ('demo-tx-p3', 'demo-tx-o3', 0, 'KZT', 'qr', 'testpay', 'tp_demo_tx3', 'http://x', now(), now());
-- Любая следующая команда отвергается, пока не будет ROLLBACK.
SELECT 1;
-- COMMIT прерванной транзакции PostgreSQL выполняет как ROLLBACK (в выводе будет «ROLLBACK»).
COMMIT;

\echo 'ожидаем ошибку FOREIGN KEY: платёж к несуществующему заказу'
BEGIN;
INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id, pay_url,
                      created_at, updated_at)
VALUES ('demo-tx-p5', 'demo-tx-no-order', 1000, 'KZT', 'qr', 'testpay', 'tp_demo_tx5', 'http://x', now(), now());
ROLLBACK;
\set ON_ERROR_STOP on

-- Заказ из прерванной транзакции не сохранился, платёж-сирота тоже.
SELECT (SELECT count(*) FROM retake_orders WHERE id = 'demo-tx-o3') AS orders_left,
       (SELECT count(*) FROM payments WHERE id IN ('demo-tx-p3', 'demo-tx-p5')) AS payments_left;

\echo '=== 4. SAVEPOINT: откатить только неудачную часть ==='
\echo 'ожидаем одну ошибку: CHECK ck_payments_method (способа оплаты cash нет)'

BEGIN;
INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                           created_at, updated_at)
VALUES ('demo-tx-o4', 'demo-t1', 'Студент 004', 'Заказ, спасённый точкой сохранения', 2500, 'KZT', now(), now())
RETURNING number;
SAVEPOINT before_payment;
\set ON_ERROR_STOP off
INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id, pay_url,
                      created_at, updated_at)
VALUES ('demo-tx-p4', 'demo-tx-o4', 2500, 'KZT', 'cash', 'testpay', 'tp_demo_tx4', 'http://x', now(), now());
\set ON_ERROR_STOP on
-- Возвращаемся к точке сохранения: заказ остаётся, неудачный платёж забыт, транзакция снова рабочая.
ROLLBACK TO SAVEPOINT before_payment;
INSERT INTO payments (id, order_id, amount, currency, method, provider, provider_tx_id, pay_url,
                      created_at, updated_at)
VALUES ('demo-tx-p4', 'demo-tx-o4', 2500, 'KZT', 'qr', 'testpay', 'tp_demo_tx4', 'http://x', now(), now());
SAVEPOINT after_payment;
INSERT INTO payment_events (id, provider, provider_event_id, payment_id, event_type, outcome,
                            amount, currency, payload, received_at)
VALUES ('demo-tx-e4', 'testpay', 'evt_demo_tx4', 'demo-tx-p4', 'failed', 'ignored', 2500, 'KZT',
        '{"note": "пример события, не меняющего статус"}', now());
-- Точка больше не нужна: RELEASE убирает её, сделанное после неё остаётся в транзакции.
RELEASE SAVEPOINT after_payment;
COMMIT;

SELECT o.number, o.status, p.method, p.status AS payment_status, count(e.id) AS events
FROM retake_orders o
JOIN payments p ON p.order_id = o.id
LEFT JOIN payment_events e ON e.payment_id = p.id
WHERE o.id = 'demo-tx-o4'
GROUP BY o.number, o.status, p.method, p.status;

\echo '=== 5. Isolation (изолированность): нужны два окна psql, шаги в db/demo/transactions.md ==='

-- Коротко: в read committed другая сессия НЕ видит незафиксированных изменений
-- (нет «грязного чтения»), а попытка изменить ту же строку ждёт COMMIT или ROLLBACK первой.

\echo '=== 6. Durability (долговечность): после COMMIT запись уже в журнале WAL на диске ==='

SHOW fsync;               -- on: PostgreSQL дожидается записи на диск
SHOW synchronous_commit;  -- on: COMMIT возвращается только после сброса WAL на диск
SELECT pg_current_wal_lsn() AS wal_before \gset
BEGIN;
UPDATE retake_orders SET description = 'Пересдача (транзакции), проверено после COMMIT', updated_at = now()
WHERE id = 'demo-tx-o1';
COMMIT;
SELECT :'wal_before' AS wal_before, pg_current_wal_lsn() AS wal_after,
       pg_wal_lsn_diff(pg_current_wal_lsn(), :'wal_before') AS wal_bytes_written;
-- Проверка: перезапустите сервер (docker restart queue_db) и выполните запрос ниже ещё раз:
-- строка на месте, потому что при старте PostgreSQL восстанавливает всё зафиксированное из WAL.
SELECT number, description FROM retake_orders WHERE id = 'demo-tx-o1';
