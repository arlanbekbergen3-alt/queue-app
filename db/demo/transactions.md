# Транзакции и ACID: как показать

Скрипт [transactions.sql](transactions.sql) показывает BEGIN, COMMIT, ROLLBACK, SAVEPOINT, ROLLBACK TO SAVEPOINT, RELEASE SAVEPOINT и три свойства ACID из четырёх (A, C, D) в одном окне. Изоляцию (I) нужно показывать в двух окнах, шаги ниже.

```bash
docker exec -i queue_db psql -U postgres -d queue_demo < db/demo/transactions.sql
```

PowerShell: `docker cp db/demo/transactions.sql queue_db:/tmp/tx.sql`, затем `docker exec queue_db psql -U postgres -d queue_demo -f /tmp/tx.sql`.

В выводе будут **4 ошибки, и они ожидаемы**. Перед каждой стоит строка «ожидаем…».

| Раздел | Что видно | Что сказать |
|---|---|---|
| 1. COMMIT | заказ и платёж созданы одной транзакцией; затем вебхук «оплачено»: событие, платёж `paid`, заказ `paid` одним COMMIT | так же делает `PaymentsService.handle_webhook` в `services/payments.py` |
| 2. Atomicity | внутри транзакции заказ и платёж видны (1 и 1), после ROLLBACK их нет (0 и 0) | всё или ничего |
| 3. Consistency | платёж с суммой 0 отклонён CHECK; дальше транзакция прервана, COMMIT превращается в ROLLBACK; заказ из этой транзакции тоже не сохранился (`orders_left = 0`); платёж к несуществующему заказу отклонён FK | ограничения не дают сохранить заказ без корректного платежа |
| 4. SAVEPOINT | платёж со способом `cash` отклонён, `ROLLBACK TO SAVEPOINT` вернул транзакцию к точке после создания заказа, второй платёж `qr` прошёл, `RELEASE SAVEPOINT` убрал точку; заказ, платёж и событие сохранены | неудачная часть отменяется без потери уже сделанной работы |
| 6. Durability | `fsync = on`, `synchronous_commit = on`; позиция WAL после COMMIT выросла | COMMIT вернулся, значит запись уже на диске |

## Isolation: два окна

Уровень по умолчанию `read committed`. Откройте два окна терминала (или два Query Tool в pgAdmin с выключенным Auto commit) и подключитесь к `queue_demo`:

```bash
docker exec -it queue_db psql -U postgres -d queue_demo
```

Сначала выполните `transactions.sql`, чтобы был заказ `demo-tx-o1`.

| Шаг | Окно 1 | Окно 2 | Что получится |
|---|---|---|---|
| 1 | `BEGIN;` | | |
| 2 | `UPDATE retake_orders SET description = 'изменено в окне 1' WHERE id = 'demo-tx-o1';` | | `UPDATE 1`, COMMIT ещё не было |
| 3 | `SELECT description FROM retake_orders WHERE id = 'demo-tx-o1';` | | окно 1 видит своё изменение |
| 4 | | `SELECT description FROM retake_orders WHERE id = 'demo-tx-o1';` | окно 2 видит **старое** значение: незафиксированное чужое изменение не видно (нет «грязного чтения») |
| 5 | | `UPDATE retake_orders SET description = description \|\| ' + окно 2' WHERE id = 'demo-tx-o1';` | окно 2 **ждёт**: строка заблокирована транзакцией окна 1 |
| 6 | `COMMIT;` | | окно 2 сразу продолжает: `UPDATE 1` |
| 7 | | `SELECT description FROM retake_orders WHERE id = 'demo-tx-o1';` | `изменено в окне 1 + окно 2`: второе изменение применено поверх зафиксированного |

Вариант с ROLLBACK: на шаге 6 выполните `ROLLBACK;`, тогда окно 2 допишет ` + окно 2` к старому значению.

Так же приложение защищает оплату: вебхук блокирует заказ и платёж (`SELECT … FOR UPDATE`), поэтому два одновременных вебхука на один платёж выполняются по очереди (тест `tests/test_payments.py`, пять параллельных вебхуков).

**Проверено 07.12.2026** двумя одновременными сессиями psql: окно 2 до COMMIT прочитало старое значение, его UPDATE начался в 05:53:59 и закончился в 05:54:02, то есть сразу после COMMIT окна 1. Итоговое значение «изменено в окне 1 + окно 2».

## Durability: перезапуск сервера

Раздел 6 показывает только настройки и рост WAL. Полная проверка: после `transactions.sql` перезапустите контейнер и прочитайте строку.

```bash
docker restart queue_db
docker exec queue_db psql -U postgres -d queue_demo -c "SELECT number, description FROM retake_orders WHERE id = 'demo-tx-o1'"
```

Перезапуск останавливает и рабочую базу `queue_db` (это один сервер), поэтому делайте его, когда приложение не нужно. **Перезапуск я не выполнял:** по правилам рабочую базу не трогаю.
