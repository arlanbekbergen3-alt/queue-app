import asyncio
import json
import os
import secrets
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import httpx
from sqlalchemy.engine import make_url

from services.payment_signature import sign

PREFIX = "demo-eng-"
FORBIDDEN_DATABASES = {"queue_db"}
STUDENTS = 30
NEXT_CLICKS = 10
SAME_WEBHOOKS = 5
OTHER_WEBHOOKS = 5

COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
if not sys.stdout.isatty():
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


@dataclass
class Report:
    passed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def check(self, ok: bool, text: str) -> bool:
        if ok:
            self.passed.append(text)
            print(f"  {paint('✓', '32')} {text}")
        else:
            self.failed.append(text)
            print(f"  {paint('✗', '31')} {text}")
        return ok

    def skip(self, text: str) -> None:
        self.skipped.append(text)
        print(f"  {paint('–', '33')} пропущено: {text}")


@dataclass
class Context:
    headers: dict[str, str]
    code: str
    session_id: str
    criteria: list[dict[str, Any]]
    run: str
    submission_id: str | None = None


def step(number: int, title: str, what: str) -> float:
    print()
    print(paint(f"=== {number}. {title} ===", "1;36"))
    print(f"  Что делаем: {what}")
    return time.perf_counter()


def got(text: str) -> None:
    print(f"  Получили: {text}")


def took(started: float) -> None:
    print(paint(f"  ({time.perf_counter() - started:.1f} с)", "2"))


def show(title: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    print(f"  SQL: {title}")
    cells = [[("" if v is None else str(v)) for v in row] for row in rows]
    widths = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(columns)]
    print("    " + " | ".join(c.ljust(w) for c, w in zip(columns, widths, strict=True)))
    print("    " + "-+-".join("-" * w for w in widths))
    for row in cells:
        print("    " + " | ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)))


def database_dsn() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit(
            "Задайте DATABASE_URL на базу queue_demo, например "
            "postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_demo"
        )
    parsed = make_url(url)
    if parsed.database in FORBIDDEN_DATABASES:
        sys.exit(f"engineering_demo.py не запускается на рабочей базе {parsed.database}")
    return parsed.set(drivername="postgresql").render_as_string(hide_password=False)


async def cleanup(db: asyncpg.Connection) -> dict[str, int]:
    like = PREFIX + "%"
    statements = {
        "payment_events": "DELETE FROM payment_events WHERE payment_id IN"
        " (SELECT p.id FROM payments p JOIN retake_orders o ON o.id = p.order_id"
        " WHERE o.student_name LIKE $1)",
        "payments": "DELETE FROM payments WHERE order_id IN"
        " (SELECT id FROM retake_orders WHERE student_name LIKE $1)",
        "retake_orders": "DELETE FROM retake_orders WHERE student_name LIKE $1",
        "queue_sessions": "DELETE FROM queue_sessions WHERE title LIKE $1",
        "assignments": "DELETE FROM assignments WHERE title LIKE $1",
        "students": "DELETE FROM students WHERE display_name LIKE $1",
    }
    removed = {}
    async with db.transaction():
        for table, sql in statements.items():
            status = await db.execute(sql, like)
            removed[table] = int(status.split()[-1])
    return removed


async def login(http: httpx.AsyncClient, db: asyncpg.Connection) -> dict[str, str]:
    username = os.environ.get("DEMO_TEACHER", "demo_teacher")
    password = os.environ.get("DEMO_PASSWORD", "demo-password-2026")
    r = await http.post("/auth/login", json={"username": username, "password": password})
    if r.status_code != 200:
        sys.exit(f"Не удалось войти как {username}: {r.status_code} {r.text[:200]}")
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    me = (await http.get("/auth/me", headers=headers)).json()
    same = await db.fetchval(
        "SELECT count(*) FROM users WHERE id = $1 AND username = $2", me["id"], me["username"]
    )
    if same != 1:
        sys.exit(
            "Приложение по API_BASE_URL работает не на базе из DATABASE_URL: преподавателя"
            f" {username} с id {me['id']} в ней нет. Ничего не создано."
        )
    return headers


async def prepare(http: httpx.AsyncClient, db: asyncpg.Connection, run: str) -> Context:
    headers = await login(http, db)
    r = await http.post(
        "/assignments",
        headers=headers,
        json={"title": f"{PREFIX}{run} работа", "questions_per_submission": 2},
    )
    r.raise_for_status()
    assignment_id = r.json()["id"]
    for i in range(3):
        q = await http.post(
            f"/assignments/{assignment_id}/questions",
            headers=headers,
            json={"text": f"Вопрос {i + 1}", "difficulty": 1 + i % 3, "topic": "demo"},
        )
        q.raise_for_status()
    criteria = []
    for name in ("Код", "Защита"):
        c = await http.post(
            f"/assignments/{assignment_id}/criteria",
            headers=headers,
            json={"name": name, "max_points": 5},
        )
        c.raise_for_status()
        criteria.append(c.json())
    s = await http.post(
        "/sessions", headers=headers, json={"title": f"{PREFIX}{run} занятие", "group": "ДЕМО"}
    )
    s.raise_for_status()
    code = s.json()["code"]
    a = await http.put(
        f"/sessions/{code}/assignment", headers=headers, json={"assignment_id": assignment_id}
    )
    a.raise_for_status()
    session_id = await db.fetchval("SELECT id FROM queue_sessions WHERE code = $1", code)
    if session_id is None:
        sys.exit(
            "Занятие создано через API, но в базе из DATABASE_URL его нет: приложение по "
            "API_BASE_URL работает на другой базе."
            " Запустите его на queue_demo (engineering_demo.md)."
        )
    print(f"  Подготовка: занятие {code}, работа с 3 вопросами и 2 критериями (по 5 баллов)")
    return Context(headers, code, session_id, criteria, run)


async def step_join(
    http: httpx.AsyncClient, db: asyncpg.Connection, ctx: Context, rep: Report
) -> None:
    started = step(
        1,
        f"{STUDENTS} студентов входят одновременно",
        f"{STUDENTS} запросов POST /sessions/{ctx.code}/join отправлены разом (asyncio.gather)",
    )
    responses = await asyncio.gather(
        *(
            http.post(
                f"/sessions/{ctx.code}/join",
                json={"name": f"{PREFIX}студент {i:02d}", "token": secrets.token_hex(16)},
            )
            for i in range(1, STUDENTS + 1)
        )
    )
    codes = Counter(r.status_code for r in responses)
    ok_bodies = [r.json() for r in responses if r.status_code == 200]
    tickets = [b["ticket"] for b in ok_bodies]
    positions = [b["position"] for b in ok_bodies]
    got(f"ответы {dict(codes)}; талоны {min(tickets, default=0)}..{max(tickets, default=0)}")
    rep.check(codes == {200: STUDENTS}, f"все {STUDENTS} запросов приняты (200)")
    rep.check(
        len(set(tickets)) == STUDENTS, f"номера талонов в ответах все разные ({len(set(tickets))})"
    )
    rep.check(
        len(set(positions)) == STUDENTS, f"позиции в ответах без дублей ({len(set(positions))})"
    )
    row = await db.fetchrow(
        "SELECT count(*) AS entries, count(DISTINCT ticket) AS tickets,"
        " count(DISTINCT sort_order) AS positions, min(ticket) AS first, max(ticket) AS last"
        " FROM entries WHERE session_id = $1",
        ctx.session_id,
    )
    assert row is not None
    show(
        "SELECT count(*), count(DISTINCT ticket), count(DISTINCT sort_order), min(ticket),"
        " max(ticket) FROM entries WHERE session_id = …",
        ["записей", "разных талонов", "разных позиций", "первый", "последний"],
        [tuple(row.values())],
    )
    rep.check(
        row["entries"] == row["tickets"] == row["positions"] == STUDENTS,
        "в базе 30 записей, 30 разных талонов и 30 разных позиций",
    )
    print(
        "  Почему так: вход блокирует строку занятия (SELECT … FOR UPDATE),"
        " плюс UNIQUE (session_id, ticket)."
    )
    took(started)


async def step_next(
    http: httpx.AsyncClient, db: asyncpg.Connection, ctx: Context, rep: Report
) -> None:
    started = step(
        2,
        f"{NEXT_CLICKS} одновременных «Вызвать следующего»",
        f"{NEXT_CLICKS} запросов POST /sessions/{ctx.code}/next разом",
    )
    responses = await asyncio.gather(
        *(http.post(f"/sessions/{ctx.code}/next", headers=ctx.headers) for _ in range(NEXT_CLICKS))
    )
    codes = Counter(r.status_code for r in responses)
    reasons = Counter(r.json().get("code") for r in responses if r.status_code != 200)
    got(f"ответы {dict(codes)}; причины отказов {dict(reasons)}")
    rep.check(codes.get(200) == 1, "ровно один запрос вызвал студента (200)")
    rows = await db.fetch(
        "SELECT ticket, name, status FROM entries WHERE session_id = $1 AND status = 'called'",
        ctx.session_id,
    )
    show(
        "SELECT ticket, name, status FROM entries WHERE session_id = … AND status = 'called'",
        ["ticket", "name", "status"],
        [tuple(r.values()) for r in rows],
    )
    rep.check(len(rows) == 1, "в базе ровно один студент в статусе called")
    print("  Почему так: блокировка занятия и частичный UNIQUE uq_entries_one_called_per_session.")
    took(started)


async def step_double_click(
    http: httpx.AsyncClient, db: asyncpg.Connection, ctx: Context, rep: Report
) -> str | None:
    started = step(
        3,
        "Двойной клик на оплату",
        "создаём заказ 1500 KZT и отправляем два POST /orders/{id}/payments одновременно",
    )
    r = await http.post(
        "/orders",
        headers=ctx.headers,
        json={
            "student_name": f"{PREFIX}{ctx.run}",
            "description": "пересдача ЛР (инженерное демо)",
            "amount": "1500.00",
        },
    )
    if r.status_code == 404:
        rep.skip("шаги 3 и 4: оплата в приложении выключена (PAYMENT_ENABLED=false)")
        took(started)
        return None
    r.raise_for_status()
    order = r.json()
    print(f"  Подготовка: заказ №{order['number']}, статус {order['status']}")
    pays = await asyncio.gather(
        *(
            http.post(f"/orders/{order['id']}/payments", headers=ctx.headers, json={"method": "qr"})
            for _ in range(2)
        )
    )
    if any(p.status_code == 503 for p in pays):
        rep.skip(
            "шаги 3 и 4: тестовый провайдер не отвечает"
            " (PAYMENT_MOCK_ENABLED, PAYMENT_PROVIDER_URL)"
        )
        took(started)
        return order["id"]
    ids = [p.json().get("id") for p in pays]
    got(f"коды {[p.status_code for p in pays]}, id платежей {ids}")
    rep.check(all(p.status_code in (200, 201) for p in pays), "оба запроса успешны (201 и 200)")
    rep.check(len(set(ids)) == 1, "оба ответа вернули один и тот же платёж")
    rows = await db.fetch(
        "SELECT id, method, status, amount FROM payments WHERE order_id = $1", order["id"]
    )
    show(
        "SELECT id, method, status, amount FROM payments WHERE order_id = …",
        ["id", "method", "status", "amount"],
        [tuple(r.values()) for r in rows],
    )
    rep.check(
        len(rows) == 1 and rows[0]["status"] == "pending", "в базе один платёж, статус pending"
    )
    print("  Почему так: частичный UNIQUE uq_payments_one_pending_per_order и блокировка заказа.")
    took(started)
    return order["id"]


def signed(secret: str, event: dict[str, Any], bad: bool = False) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(event).encode()
    timestamp = int(time.time())
    signature = "0" * 64 if bad else sign(secret, timestamp, body)
    return body, {
        "Content-Type": "application/json",
        "X-Timestamp": str(timestamp),
        "X-Signature": signature,
    }


async def step_webhooks(
    http: httpx.AsyncClient, db: asyncpg.Connection, order_id: str, run: str, rep: Report
) -> None:
    started = step(
        4,
        "Вебхуки провайдера: повторы и подделка",
        f"{SAME_WEBHOOKS} одинаковых и {OTHER_WEBHOOKS} разных подписанных вебхуков «paid» разом,"
        " затем один с неверной подписью",
    )
    secret = os.environ.get("PAYMENT_WEBHOOK_SECRET", "")
    if not secret:
        rep.skip("шаг 4: в окружении скрипта нет PAYMENT_WEBHOOK_SECRET (тот же, что у приложения)")
        took(started)
        return
    payment = await db.fetchrow(
        "SELECT id, provider_tx_id, amount, currency FROM payments WHERE order_id = $1", order_id
    )
    if payment is None:
        rep.skip("шаг 4: у заказа нет платежа (шаг 3 не прошёл)")
        took(started)
        return
    base = {
        "tx_id": payment["provider_tx_id"],
        "status": "paid",
        "amount": str(payment["amount"]),
        "currency": payment["currency"],
    }
    same = {"event_id": f"{PREFIX}{run}-same", **base}
    events = [same] * SAME_WEBHOOKS + [
        {"event_id": f"{PREFIX}{run}-other-{i}", **base} for i in range(1, OTHER_WEBHOOKS + 1)
    ]
    requests = [signed(secret, e) for e in events]
    responses = await asyncio.gather(
        *(http.post("/payments/webhook", content=b, headers=h) for b, h in requests)
    )
    codes = Counter(r.status_code for r in responses)
    results = Counter(r.json().get("result") for r in responses if r.status_code == 200)
    got(f"коды {dict(codes)}; результаты {dict(results)}")
    rep.check(codes == {200: len(events)}, f"все {len(events)} вебхуков приняты (200)")
    rep.check(
        results.get("applied") == 1 and set(results) <= {"applied", "duplicate", "ignored"},
        "ровно один applied, остальные duplicate или ignored",
    )
    rows = await db.fetch(
        "SELECT provider_event_id, event_type, outcome FROM payment_events"
        " WHERE payment_id = $1 ORDER BY received_at",
        payment["id"],
    )
    show(
        "SELECT provider_event_id, event_type, outcome FROM payment_events WHERE payment_id = …",
        ["provider_event_id", "event_type", "outcome"],
        [tuple(r.values()) for r in rows],
    )
    status = await db.fetchrow(
        "SELECT o.status AS order_status, p.status AS payment_status FROM retake_orders o"
        " JOIN payments p ON p.order_id = o.id WHERE o.id = $1",
        order_id,
    )
    assert status is not None
    rep.check(
        status["order_status"] == "paid" and status["payment_status"] == "paid",
        f"итог: заказ {status['order_status']}, платёж {status['payment_status']}",
    )
    forged = {"event_id": f"{PREFIX}{run}-forged", **base, "status": "refunded"}
    body, headers = signed(secret, forged, bad=True)
    r = await http.post("/payments/webhook", content=body, headers=headers)
    got(f"вебхук «refunded» с неверной подписью: {r.status_code} {r.json().get('code')}")
    rep.check(r.status_code == 401, "поддельный вебхук отклонён (401 signature_invalid)")
    after = await db.fetchrow(
        "SELECT o.status AS order_status,"
        " (SELECT count(*) FROM payment_events WHERE provider_event_id = $2) AS forged_events"
        " FROM retake_orders o WHERE o.id = $1",
        order_id,
        forged["event_id"],
    )
    assert after is not None
    rep.check(
        after["order_status"] == "paid" and after["forged_events"] == 0,
        "статус не изменился (paid), событие поддельного вебхука не записано",
    )
    print(
        "  Почему так: HMAC-SHA256 от тела и метки времени;"
        " UNIQUE provider_event_id; блокировка заказа."
    )
    took(started)


async def step_correction(
    http: httpx.AsyncClient, db: asyncpg.Connection, ctx: Context, rep: Report
) -> None:
    started = step(
        5,
        "Исправление оценки с одним Idempotency-Key дважды",
        "ставим оценку вызванному студенту,"
        " затем дважды POST /submissions/{id}/correct с одним ключом",
    )
    r = await http.get(f"/sessions/{ctx.code}/submissions/current", headers=ctx.headers)
    if r.status_code != 200:
        rep.skip(f"шаг 5: нет текущей сдачи ({r.status_code}), шаг 2 не прошёл")
        took(started)
        return
    submission_id = r.json()["id"]
    ctx.submission_id = submission_id
    scores = [{"criterion_id": c["id"], "points": 3} for c in ctx.criteria]
    done = await http.post(
        f"/submissions/{submission_id}/complete",
        headers=ctx.headers,
        json={"scores": scores, "comment": "демо"},
    )
    print(f"  Подготовка: сдача оценена, итог {done.json().get('total_points')} из 10")
    key = f"{PREFIX}{secrets.token_hex(8)}"
    body = {
        "scores": [{"criterion_id": ctx.criteria[0]["id"], "points": 4}],
        "reason": f"{PREFIX}пересмотр после защиты",
    }
    headers = {**ctx.headers, "Idempotency-Key": key}
    first = await http.post(f"/submissions/{submission_id}/correct", headers=headers, json=body)
    second = await http.post(f"/submissions/{submission_id}/correct", headers=headers, json=body)
    got(
        f"коды {first.status_code} и {second.status_code}, итог "
        f"{first.json().get('total_points')} и {second.json().get('total_points')}"
    )
    rep.check(
        first.status_code == second.status_code == 200
        and first.json().get("total_points") == second.json().get("total_points"),
        "оба ответа 200 с одинаковым результатом",
    )
    rows = await db.fetch(
        "SELECT seq, action, field, old_value, new_value, request_key FROM audit_log"
        " WHERE submission_id = $1 AND action = 'correct'",
        submission_id,
    )
    show(
        "SELECT seq, action, field, old_value, new_value, request_key FROM audit_log"
        " WHERE submission_id = … AND action = 'correct'",
        ["seq", "action", "field", "old", "new", "request_key"],
        [tuple(r.values()) for r in rows],
    )
    rep.check(len(rows) == 1, "в журнале одна запись об исправлении")
    print(
        "  Почему так: перед записью проверяется request_key в audit_log;"
        " повтор возвращает готовый результат."
    )
    took(started)


async def step_triggers(db: asyncpg.Connection, ctx: Context, rep: Report) -> None:
    started = step(
        6,
        "Журналы нельзя изменить",
        "пробуем UPDATE и DELETE в audit_log и session_events прямо в PostgreSQL",
    )
    targets = [
        (
            "audit_log",
            await db.fetchval(
                "SELECT seq FROM audit_log WHERE submission_id = $1 ORDER BY seq LIMIT 1",
                ctx.submission_id,
            )
            or await db.fetchval("SELECT seq FROM audit_log ORDER BY seq DESC LIMIT 1"),
        ),
        (
            "session_events",
            await db.fetchval(
                "SELECT seq FROM session_events WHERE session_id = $1 ORDER BY seq LIMIT 1",
                ctx.session_id,
            )
            or await db.fetchval("SELECT seq FROM session_events ORDER BY seq DESC LIMIT 1"),
        ),
    ]
    for table, seq in targets:
        if seq is None:
            rep.skip(f"в {table} нет ни одной строки")
            continue
        column = "reason" if table == "audit_log" else "kind"
        for sql in (
            f"UPDATE {table} SET {column} = {column} WHERE seq = $1",
            f"DELETE FROM {table} WHERE seq = $1",
        ):
            print(f"  SQL: {sql.replace('$1', str(seq))}")
            try:
                async with db.transaction():
                    await db.execute(sql, seq)
            except asyncpg.PostgresError as error:
                print(f"    PostgreSQL: ERROR [{error.sqlstate}] {error}")
                rep.check(True, f"{sql.split()[0]} в {table} отклонён триггером")
            else:
                rep.check(False, f"{sql.split()[0]} в {table} прошёл, хотя должен быть запрещён")
        still = await db.fetchval(f"SELECT count(*) FROM {table} WHERE seq = $1", seq)
        rep.check(still == 1, f"строка {table} seq={seq} на месте")
    print(
        "  Почему так: триггеры BEFORE UPDATE OR DELETE (audit_log_no_change,"
        " session_events_no_change) вызывают одну функцию audit_log_immutable,"
        " поэтому текст ошибки одинаковый."
    )
    took(started)


def summary(rep: Report, started: float) -> None:
    print()
    print(paint("=== 7. Итог ===", "1;36"))
    total = len(rep.passed) + len(rep.failed)
    line = f"  Проверок пройдено: {len(rep.passed)} из {total}"
    print(paint(line, "32" if not rep.failed else "31"))
    for text in rep.failed:
        print(f"  {paint('✗', '31')} {text}")
    for text in rep.skipped:
        print(f"  {paint('–', '33')} пропущено: {text}")
    print(f"  Время: {time.perf_counter() - started:.1f} с")


async def main() -> int:
    base_url = os.environ.get("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    pause = float(os.environ.get("DEMO_PAUSE", "1"))
    db = await asyncpg.connect(database_dsn())
    rep = Report()
    started = time.perf_counter()
    try:
        database = await db.fetchval("SELECT current_database()")
        print(paint("Инженерное демо: конкурентность, идемпотентность, журналы", "1"))
        print(f"  Приложение: {base_url}   База: {database}")
        async with httpx.AsyncClient(
            base_url=f"{base_url}/api/v1",
            timeout=30,
            limits=httpx.Limits(max_connections=STUDENTS + 5),
        ) as http:
            try:
                (await http.get(f"{base_url}/health")).raise_for_status()
            except httpx.HTTPError as error:
                sys.exit(f"Приложение по {base_url} не отвечает: {error}")
            leftovers = await cleanup(db)
            if any(leftovers.values()):
                print(f"  Убраны остатки прошлого запуска: {leftovers}")
            run = time.strftime("%H%M%S") + secrets.token_hex(2)
            ctx = await prepare(http, db, run)
            await step_join(http, db, ctx, rep)
            await asyncio.sleep(pause)
            await step_next(http, db, ctx, rep)
            await asyncio.sleep(pause)
            order_id = await step_double_click(http, db, ctx, rep)
            await asyncio.sleep(pause)
            if order_id is not None:
                await step_webhooks(http, db, order_id, run, rep)
                await asyncio.sleep(pause)
            await step_correction(http, db, ctx, rep)
            await asyncio.sleep(pause)
            await step_triggers(db, ctx, rep)
    finally:
        removed = await cleanup(db)
        print()
        print(f"  Уборка: удалено {removed}")
        print("  Журналы audit_log и session_events не удаляются: они только для добавления.")
        await db.close()
    summary(rep, started)
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
