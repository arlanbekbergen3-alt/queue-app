# pgAdmin: структура базы и ER-диаграмма (пункты 2 и 3 защиты)

Справочник «куда нажимать». Скриншотов нет. На вашем компьютере стоит **pgAdmin 9.15** (`D:\Program Files\PostgreSQL\17\pgAdmin 4`), в нём есть ERD Tool. Названия пунктов меню взяты из документации pgAdmin 9; если у вас подпись отличается, ищите похожий пункт в том же контекстном меню.

## 1. Подключить контейнер проекта

pgAdmin → дерево слева → ПКМ по **Servers** → **Register → Server…**

| Вкладка | Поле | Значение |
|---|---|---|
| General | Name | `queue (docker)` |
| Connection | Host name/address | `localhost` |
| | Port | `5434` (контейнер `queue_db`; ваш локальный PostgreSQL 18 занимает 5432) |
| | Maintenance database | `postgres` |
| | Username | `postgres` |
| | Password | значение `POSTGRES_PASSWORD` из вашего `.env` (галочку Save password ставить по желанию) |

**Save** → раскройте `queue (docker)` → **Databases → queue_demo**. Если базы нет, сначала подготовьте её (`db/demo/README.md`).

## 2. Показать структуру

Путь: **queue_demo → Schemas → public → Tables** (25 таблиц приложения, `alembic_version` и учебные таблицы `demo_*` из `demo.sql`).

На примере таблицы `payments`:

| Что показать | Где |
|---|---|
| столбцы и типы | `payments → Columns`; или вкладка **Properties** у таблицы → Columns |
| первичный ключ | `payments → Constraints → payments_pkey` |
| внешний ключ и ON DELETE | `Constraints → payments_order_id_fkey` → Properties → вкладка Action: `On delete RESTRICT` |
| CHECK | `Constraints → ck_payments_status`, `ck_payments_method`, `ck_payments_amount_positive` |
| UNIQUE | `Constraints → uq_payments_provider_tx` |
| индексы | `payments → Indexes`, в том числе частичный `uq_payments_one_pending_per_order` (в Properties видно условие `WHERE status = 'pending'`) |
| весь DDL одной страницей | выделите таблицу → вкладка **SQL** справа |
| кто ссылается на таблицу | вкладка **Dependents** (`payment_events`) и **Dependencies** (`retake_orders`) |
| представление журнала платежей | `Schemas → public → Views → demo_payment_journal` |
| роли | у сервера **Login/Group Roles**: `app_admin`, `app_manager`, `app_user` → Properties → Privileges (нет Superuser, Can login = No) |

Посмотреть данные: ПКМ по таблице → **View/Edit Data → First 100 Rows**.
Выполнить SQL: ПКМ по `queue_demo` → **Query Tool**. Через **Open File** можно открыть `db/demo/demo.sql` и выполнять выделенный блок (F5). Строки, начинающиеся с `\` (`\echo`, `\set`, `\gset`), — команды psql, в Query Tool их пропускайте.

## 3. ER-диаграмма из реальной базы (pgAdmin ERD Tool)

1. ПКМ по базе **queue_demo** → **ERD For Database** (в некоторых версиях пункт называется Generate ERD). Откроется вкладка ERD со всеми таблицами и связями, прочитанными из базы.
2. Расстановка: кнопка **Auto align** на панели ERD.
3. Связи показаны линиями между таблицами; у линии со стороны «многих» вилка («воронья лапка»), со стороны «одного» черта.
4. Сохранить: **Save** (файл `.pgerd`) или **Download image** (PNG) для отчёта.
5. Только одна таблица и её соседи: ПКМ по таблице → **ERD For Table**.

Учебные таблицы `demo_*` тоже попадут на схему. Чтобы показать только таблицы приложения, удалите их со схемы (выделить → Delete на панели ERD: удаляется только с рисунка) или постройте ERD по базе `queue_restore_test`, если она восстановлена до запуска `demo.sql`.

## 4. ER-диаграмма в dbdiagram.io

1. Откройте https://dbdiagram.io/d (вход не обязателен).
2. Удалите пример слева и вставьте содержимое [er.dbml](er.dbml) целиком.
3. Справа появится диаграмма. Таблицы разбиты на группы (TableGroup): queue, protocol, history, spaces, payments. Связи подписаны так:
   - `>` — **1:N** (34 связи, например `payments.order_id > retake_orders.id`);
   - `-` — **1:1** (одна связь: `submissions.entry_id - entries.id`; на стороне `submissions.entry_id` стоит UNIQUE);
   - **M:N** — через таблицы-связки: `space_members` (группы и пользователи), `submission_scores` (сдачи и критерии), `submission_questions` (сдачи и вопросы). Это пояснено в комментарии в начале файла и в Note этих таблиц.
4. **Export → PNG/PDF** для отчёта.

Синтаксис `er.dbml` локально не проверен: парсера DBML на компьютере нет. Проверено только, что 25 таблиц, 35 внешних ключей и столбцы совпадают с базой и что скобки сбалансированы. Перед защитой откройте файл на dbdiagram.io один раз.

## 5. Если pgAdmin не открывается

Структуру можно показать в psql (`docker exec -it queue_db psql -U postgres -d queue_demo`):
- `\dt` — список таблиц;
- `\d payments` — столбцы, ключи, CHECK, индексы и кто ссылается на таблицу;
- `\di` — индексы;
- `\du` — роли.
