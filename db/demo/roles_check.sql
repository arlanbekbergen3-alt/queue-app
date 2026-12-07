-- Проверка ролей из roles.sql. Ошибки «permission denied» здесь ОЖИДАЕМЫ, поэтому скрипт
-- запускается без ON_ERROR_STOP:
--   docker exec -i queue_db psql -U postgres -d queue_demo < db/demo/roles_check.sql
-- Перед каждым запросом строка «ожидаем: …» говорит, что должно получиться.
-- Изменения данных выполняются в BEGIN ... ROLLBACK, база после проверки не меняется.

SET client_encoding = 'UTF8';
\pset pager off

\echo '===== app_user ====='
SET ROLE app_user;
SELECT current_user;

\echo 'ожидаем: разрешено, число записей очереди'
SELECT count(*) AS entries FROM entries;

\echo 'ожидаем: разрешено, имя преподавателя (право на столбцы id и username)'
SELECT id, username FROM users ORDER BY username LIMIT 1;

\echo 'ожидаем: permission denied for table users (хеш пароля закрыт)'
SELECT password_hash FROM users LIMIT 1;

\echo 'ожидаем: permission denied for table payments'
SELECT count(*) FROM payments;

\echo 'ожидаем: permission denied for table payment_events'
SELECT count(*) FROM payment_events;

\echo 'ожидаем: разрешено, чтение журнала'
SELECT count(*) AS audit_rows FROM audit_log;

\echo 'ожидаем: permission denied for table audit_log'
INSERT INTO audit_log (id, occurred_at, submission_id, actor_id, action, field, reason)
VALUES ('x', now(), 'x', 'x', 'x', 'x', 'x');

\echo 'ожидаем: permission denied for table session_events'
INSERT INTO session_events (id, occurred_at, session_id, actor_id, kind, details)
VALUES ('x', now(), 'x', 'x', 'x', '{}');

\echo 'ожидаем: разрешено, заметка добавлена и откатена'
BEGIN;
INSERT INTO student_notes (id, student_id, teacher_id, text, context, created_at)
VALUES ('check-note', 'demo-st1-2', 'demo-t1', 'проверка прав', NULL, now())
RETURNING id;
ROLLBACK;

\echo 'ожидаем: permission denied for table student_notes (удалять нельзя)'
DELETE FROM student_notes WHERE id = 'demo-n1';

RESET ROLE;

\echo '===== app_manager ====='
SET ROLE app_manager;
SELECT current_user;

\echo 'ожидаем: разрешено, платежи по статусам'
SELECT status, count(*) FROM payments GROUP BY status ORDER BY status;

\echo 'ожидаем: разрешено, новый заказ добавлен и откатен'
BEGIN;
INSERT INTO retake_orders (id, teacher_id, student_name, description, amount, currency,
                           created_at, updated_at)
VALUES ('check-order', 'demo-t1', 'Проверка', 'Проверка прав', 500, 'KZT', now(), now())
RETURNING number, status;
ROLLBACK;

\echo 'ожидаем: разрешено, описание заказа исправлено и откатено (право на столбец description)'
BEGIN;
UPDATE retake_orders SET description = description || ' (уточнено)' WHERE id = 'demo-o1'
RETURNING number, description;
ROLLBACK;

\echo 'ожидаем: permission denied for table retake_orders (сумму менять нельзя)'
UPDATE retake_orders SET amount = 1 WHERE id = 'demo-o1';

\echo 'ожидаем: permission denied for table payments (удалять нельзя)'
DELETE FROM payments WHERE id = 'demo-p1';

\echo 'ожидаем: permission denied for schema public (создавать таблицы нельзя)'
CREATE TABLE manager_table (id int);

\echo 'ожидаем: must be owner of table retake_orders (менять структуру нельзя)'
ALTER TABLE retake_orders ADD COLUMN manager_note text;

RESET ROLE;

\echo '===== app_admin ====='
SET ROLE app_admin;
SELECT current_user;

\echo 'ожидаем: разрешено, структура меняется (и откатывается)'
BEGIN;
ALTER TABLE retake_orders ADD COLUMN admin_note text;
CREATE INDEX admin_ix_orders_created ON retake_orders (created_at);
CREATE TABLE admin_table (id int PRIMARY KEY);
SELECT count(*) AS admin_note_columns
FROM information_schema.columns WHERE table_name = 'retake_orders' AND column_name = 'admin_note';
ROLLBACK;

\echo 'ожидаем: разрешено, чтение платежей'
SELECT count(*) AS payments FROM payments;

\echo 'ожидаем: разрешено, владелец таблицы выдаёт и забирает права (GRANT и REVOKE, с откатом)'
BEGIN;
SELECT has_table_privilege('app_user', 'payments', 'SELECT') AS user_reads_payments_before;
GRANT SELECT ON payments TO app_user;
SELECT has_table_privilege('app_user', 'payments', 'SELECT') AS user_reads_payments_after_grant;
REVOKE SELECT ON payments FROM app_user;
SELECT has_table_privilege('app_user', 'payments', 'SELECT') AS user_reads_payments_after_revoke;
ROLLBACK;

\echo 'ожидаем: permission denied to create role (роли создаёт только postgres, см. roles.sql)'
CREATE ROLE admin_made_role;

RESET ROLE;
\echo '===== проверка закончена ====='
