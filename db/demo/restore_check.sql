-- Проверка восстановленной копии. Запускается на исходной и на восстановленной базе,
-- результаты сравниваются (они должны совпасть построчно):
--   docker exec -i queue_db psql -U postgres -d queue_demo -At < db/demo/restore_check.sql > before.txt
--   docker exec -i queue_db psql -U postgres -d queue_restore_test -At < db/demo/restore_check.sql > after.txt
--   diff before.txt after.txt && echo "копия совпадает"

SET client_encoding = 'UTF8';

-- Структура: сколько таблиц, внешних ключей, ограничений CHECK и индексов.
SELECT 'tables', count(*) FROM information_schema.tables
 WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
SELECT 'foreign_keys', count(*) FROM information_schema.table_constraints
 WHERE table_schema = 'public' AND constraint_type = 'FOREIGN KEY';
SELECT 'check_constraints', count(*) FROM pg_constraint c
  JOIN pg_namespace n ON n.oid = c.connamespace
 WHERE n.nspname = 'public' AND c.contype = 'c';
SELECT 'indexes', count(*) FROM pg_indexes WHERE schemaname = 'public';
SELECT 'triggers', count(*) FROM pg_trigger WHERE NOT tgisinternal;

-- Внешние ключи поимённо: таблица, столбец, куда ссылается, правило удаления.
SELECT 'fk', tc.table_name, kcu.column_name, ccu.table_name, rc.delete_rule
FROM information_schema.table_constraints tc
JOIN information_schema.key_column_usage kcu
  ON kcu.constraint_name = tc.constraint_name AND kcu.table_schema = tc.table_schema
JOIN information_schema.constraint_column_usage ccu
  ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
JOIN information_schema.referential_constraints rc
  ON rc.constraint_name = tc.constraint_name AND rc.constraint_schema = tc.table_schema
WHERE tc.table_schema = 'public' AND tc.constraint_type = 'FOREIGN KEY'
  AND tc.table_name IN ('retake_orders', 'payments', 'payment_events', 'submissions', 'entries')
ORDER BY tc.table_name, kcu.column_name;

-- Данные: число строк в ключевых таблицах и контрольные суммы.
SELECT 'rows', 'users', count(*) FROM users
UNION ALL SELECT 'rows', 'students', count(*) FROM students
UNION ALL SELECT 'rows', 'queue_sessions', count(*) FROM queue_sessions
UNION ALL SELECT 'rows', 'entries', count(*) FROM entries
UNION ALL SELECT 'rows', 'submissions', count(*) FROM submissions
UNION ALL SELECT 'rows', 'submission_scores', count(*) FROM submission_scores
UNION ALL SELECT 'rows', 'retake_orders', count(*) FROM retake_orders
UNION ALL SELECT 'rows', 'payments', count(*) FROM payments
UNION ALL SELECT 'rows', 'payment_events', count(*) FROM payment_events
ORDER BY 2;

SELECT 'sum_paid', coalesce(sum(amount), 0) FROM payments WHERE status = 'paid';
SELECT 'sum_points', coalesce(sum(points), 0) FROM submission_scores;
SELECT 'max_order_number', coalesce(max(number), 0) FROM retake_orders;
SELECT 'alembic_version', version_num FROM alembic_version;
