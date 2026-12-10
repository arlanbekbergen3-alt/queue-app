import asyncio
import os
import sys
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from models.payment import RetakeOrderORM

FORBIDDEN_DATABASES = {"queue_db"}
TEACHER_ID = "demo-t1"
ORDER_ID = "demo-py-o1"
TRICKY_NAME = "Д'Артаньян"
INJECTION = "x' OR '1'='1"


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit(
            "Задайте DATABASE_URL на базу queue_demo, например postgresql+asyncpg://...@localhost:5434/queue_demo"
        )
    name = make_url(url).database
    if name in FORBIDDEN_DATABASES:
        sys.exit(f"python_demo.py не запускается на рабочей базе {name}: укажите queue_demo")
    return url


def title(text_: str) -> None:
    print(f"\n=== {text_} ===")


async def cleanup(conn: AsyncConnection) -> None:
    await conn.execute(text("DELETE FROM payments WHERE id LIKE 'demo-py-%'"))
    await conn.execute(text("DELETE FROM retake_orders WHERE id LIKE 'demo-py-%'"))


async def connect_info(conn: AsyncConnection) -> None:
    title("1. Подключение")
    row = (
        await conn.execute(
            text("SELECT current_database(), current_user, current_setting('server_version')")
        )
    ).one()
    print(f"база {row[0]}, пользователь {row[1]}, PostgreSQL {row[2]}")


async def select_with_parameters(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await _select_with_parameters(conn)


async def _select_with_parameters(conn: AsyncConnection) -> None:
    title("2. SELECT с параметрами")
    query = text(
        "SELECT number, student_name, amount FROM retake_orders"
        " WHERE teacher_id = :teacher AND status = :status AND amount >= :min_amount"
        " ORDER BY number LIMIT :limit"
    )
    rows = await conn.execute(
        query, {"teacher": TEACHER_ID, "status": "paid", "min_amount": 2000, "limit": 3}
    )
    for number, name, amount in rows:
        print(f"заказ {number}: {name}, {amount} KZT")


async def injection_is_harmless(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        await _injection_is_harmless(conn)


async def _injection_is_harmless(conn: AsyncConnection) -> None:
    title("3. Ввод пользователя с кавычкой: параметры против склейки строк")
    print(f"ввод: {INJECTION!r}")
    unsafe_sql = f"SELECT count(*) FROM retake_orders WHERE student_name = '{INJECTION}'"
    print(f"склейка строк дала бы запрос: {unsafe_sql}")
    unsafe_count = (await conn.execute(text(unsafe_sql))).scalar_one()
    print(f"  и он вернул бы {unsafe_count} строк: условие OR '1'='1' истинно для всех")
    safe_count = (
        await conn.execute(
            text("SELECT count(*) FROM retake_orders WHERE student_name = :name"),
            {"name": INJECTION},
        )
    ).scalar_one()
    print(f"с параметром :name строка передана как значение, найдено строк: {safe_count}")


async def crud(engine: AsyncEngine) -> None:
    title("4. INSERT, UPDATE, DELETE через параметры")
    async with engine.begin() as conn:
        number = (
            await conn.execute(
                text(
                    "INSERT INTO retake_orders (id, teacher_id, student_name, description,"
                    " amount, currency, created_at, updated_at)"
                    " VALUES (:id, :teacher, :name, :description, :amount, 'KZT', now(), now())"
                    " RETURNING number"
                ),
                {
                    "id": ORDER_ID,
                    "teacher": TEACHER_ID,
                    "name": TRICKY_NAME,
                    "description": "Пересдача из Python",
                    "amount": Decimal("1750.00"),
                },
            )
        ).scalar_one()
    print(f"INSERT: заказ {number} для {TRICKY_NAME!r} (кавычка в имени не ломает запрос)")

    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE retake_orders SET amount = :amount, updated_at = now() WHERE id = :id"),
            {"amount": Decimal("1900.00"), "id": ORDER_ID},
        )
    async with engine.connect() as conn:
        order = (
            await conn.execute(
                select(
                    RetakeOrderORM.number, RetakeOrderORM.student_name, RetakeOrderORM.amount
                ).where(RetakeOrderORM.id == ORDER_ID)
            )
        ).one()
    print(
        f"UPDATE, затем SELECT через модель: {order.number}, {order.student_name}, {order.amount}"
    )

    async with engine.begin() as conn:
        deleted = await conn.execute(
            text("DELETE FROM retake_orders WHERE id = :id"), {"id": ORDER_ID}
        )
    print(f"DELETE: удалено строк {deleted.rowcount}")


async def transaction_rollback(engine: AsyncEngine) -> None:
    title("5. Транзакция: ошибка во второй операции откатывает первую")
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO retake_orders (id, teacher_id, student_name, description,"
                    " amount, currency, created_at, updated_at)"
                    " VALUES (:id, :teacher, 'Студент 010', 'Заказ с ошибкой', 1000, 'KZT',"
                    " now(), now())"
                ),
                {"id": "demo-py-o2", "teacher": TEACHER_ID},
            )
            print("заказ demo-py-o2 добавлен внутри транзакции")
            await conn.execute(
                text(
                    "INSERT INTO payments (id, order_id, amount, currency, method, provider,"
                    " provider_tx_id, pay_url, created_at, updated_at)"
                    " VALUES ('demo-py-p2', 'demo-py-o2', 0, 'KZT', 'qr', 'testpay',"
                    " 'tp_demo_py2', 'http://x', now(), now())"
                ),
            )
    except IntegrityError as error:
        reason = str(error.orig).splitlines()[0].split(">: ", 1)[-1]
        print(f"ошибка: {reason}")
    async with engine.connect() as conn:
        left = (
            await conn.execute(
                select(func.count())
                .select_from(RetakeOrderORM)
                .where(RetakeOrderORM.id == "demo-py-o2")
            )
        ).scalar_one()
    print(f"после отката заказов demo-py-o2 в базе: {left}")


async def main() -> None:
    engine = create_async_engine(database_url())
    try:
        async with engine.begin() as conn:
            await cleanup(conn)
            await connect_info(conn)
        await select_with_parameters(engine)
        await injection_is_harmless(engine)
        await crud(engine)
        await transaction_rollback(engine)
    finally:
        await engine.dispose()
    print("\nГотово: в базе не осталось строк demo-py-*")


if __name__ == "__main__":
    asyncio.run(main())
