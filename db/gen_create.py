import re
import sys
from pathlib import Path

Item = tuple[str, str, str]

GROUPS: list[tuple[str, str, list[str]]] = [
    (
        "1. Пользователи и очередь",
        "преподаватели и студенты (users), занятия, места в очереди, push-подписки, "
        "журнал событий занятия",
        ["users", "queue_sessions", "entries", "push_subscriptions", "session_events"],
    ),
    (
        "2. Протокол: работы, сдачи, баллы",
        "работы с критериями и вопросами, сдачи, баллы, журнал исправлений, задания ИИ",
        [
            "assignments",
            "assignment_criteria",
            "assignment_questions",
            "submissions",
            "submission_questions",
            "submission_scores",
            "audit_log",
            "ai_jobs",
        ],
    ),
    (
        "3. История студентов",
        "карточки студентов, заметки преподавателя, список группы",
        ["students", "student_notes", "roster_entries"],
    ),
    (
        "4. Группы (пространства предметов)",
        "пространства, участники, опубликованные шаблоны работ",
        [
            "subject_spaces",
            "space_members",
            "space_publications",
            "space_publication_criteria",
            "space_publication_questions",
        ],
    ),
    (
        "5. Оплата пересдач",
        "заказы, платежи, проверенные события провайдера (вебхуки)",
        ["retake_orders", "payments", "payment_events"],
    ),
    ("6. Служебная таблица Alembic", "номер текущей миграции", ["alembic_version"]),
]

KINDS = {"FUNCTION", "TABLE", "SEQUENCE", "CONSTRAINT", "INDEX", "FK CONSTRAINT", "TRIGGER"}

RULE = "-- ---------------------------------------------------------------------"

HEADER = """-- =====================================================================
-- Скрипт создания базы приложения «Очередь на сдачу» без Alembic (ПР_2)
-- =====================================================================
-- Схема совпадает с базой после `alembic upgrade head` (ревизия {revision}).
-- Получена командой pg_dump --schema-only --no-owner --no-privileges из
-- временной базы на последней миграции и разложена по разделам вручную.
-- Учебных таблиц demo_*, ролей app_* и данных здесь нет.
-- Тестовые данные: db/seed_small.sql (быстрый показ приложения),
-- db/demo/seed.sql (большой набор для SQL-демо).
--
-- Запуск в контейнере queue_db (PostgreSQL 15). Сначала пустая база
-- отдельной командой: CREATE DATABASE нельзя выполнить внутри транзакции,
-- а этот скрипт целиком идёт одной транзакцией.
--
--   CREATE DATABASE queue_app_new;
--
-- Git Bash:
--   docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_app_new"
--   docker exec -i queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 < db/create_db.sql
--   docker exec -i queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 < db/seed_small.sql
--
-- PowerShell (конвейер Windows PowerShell 5.1 портит кириллицу, поэтому
-- файл копируется в контейнер):
--   docker exec queue_db psql -U postgres -c "CREATE DATABASE queue_app_new"
--   docker cp db/create_db.sql queue_db:/tmp/create_db.sql
--   docker exec queue_db psql -U postgres -d queue_app_new -v ON_ERROR_STOP=1 -f /tmp/create_db.sql
--
-- Приложение на этой базе: DATABASE_URL=postgresql+asyncpg://postgres:ПАРОЛЬ@localhost:5434/queue_app_new
-- После этого `alembic current` покажет {revision} (head), а `alembic check`
-- не найдёт расхождений с моделями; новые миграции ставятся обычным
-- `alembic upgrade head`.
--
-- Порядок: функция для триггеров -> таблицы по разделам (столбцы, CHECK,
-- первичные ключи, UNIQUE, индексы) -> внешние ключи -> триггеры -> версия
-- Alembic. Внешние ключи вынесены в конец, потому что таблицы разных
-- разделов ссылаются друг на друга (users <-> assignments и т. п.).
-- =====================================================================

\\set ON_ERROR_STOP on
\\set QUIET on

SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SET check_function_bodies = false;
SET client_min_messages = warning;

DO $guard$
BEGIN
    IF current_database() = 'queue_db' THEN
        RAISE EXCEPTION 'create_db.sql: это рабочая база queue_db, запустите скрипт в новой пустой базе';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'public') THEN
        RAISE EXCEPTION 'create_db.sql: в схеме public уже есть таблицы, нужна пустая база';
    END IF;
END
$guard$;

BEGIN;

-- ---------------------------------------------------------------------
-- 0. Функция для триггеров: журналы audit_log и session_events только
--    дополняются, UPDATE и DELETE запрещены
-- ---------------------------------------------------------------------
"""

IN_LIST = re.compile(r"\(\((\w+)\)::text = ANY \(\(ARRAY\[(.*?)\]\)::text\[\]\)\)")


def as_in_list(match: re.Match[str]) -> str:
    values = match.group(2).replace("::character varying", "")
    return f"({match.group(1)} IN ({values}))"


def owner_table(kind: str, name: str, sql: str) -> str:
    patterns = {
        "SEQUENCE": r"ALTER TABLE (\w+)",
        "INDEX": r" ON (\w+) USING",
        "TRIGGER": r" ON (\w+) FOR",
    }
    if kind not in patterns:
        return name.split(" ")[0]
    found = re.search(patterns[kind], sql)
    if found is None:
        raise ValueError(f"no table in {kind} {name}")
    return found.group(1)


def parse(dump: str) -> list[Item]:
    items: list[Item] = []
    for block in re.split(r"\n--\n-- Name: ", dump)[1:]:
        header, _, body = block.partition("\n--\n")
        found = re.match(r"(.+?); Type: (.+?); Schema", header)
        if found is None:
            raise ValueError(f"unexpected header: {header}")
        name, kind = found.group(1), found.group(2)
        body = re.sub(r"\n\\unrestrict.*", "", body)
        body = body.split("\n--\n-- PostgreSQL database dump complete")[0]
        lines = [ln for ln in body.strip().splitlines() if not ln.startswith("SET default_")]
        sql = "\n".join(lines).strip()
        sql = sql.replace("public.", "").replace("ALTER TABLE ONLY ", "ALTER TABLE ")
        sql = IN_LIST.sub(as_in_list, sql)
        items.append((kind, owner_table(kind, name, sql), sql))
    return items


def check(items: list[Item]) -> None:
    unknown = {kind for kind, _, _ in items} - KINDS
    if unknown:
        raise ValueError(f"unexpected object types: {sorted(unknown)}")
    grouped = {table for _, _, tables in GROUPS for table in tables}
    dumped = {table for kind, table, _ in items if kind == "TABLE"}
    if dumped != grouped:
        raise ValueError(f"tables without a section or missing: {sorted(dumped ^ grouped)}")


def render(items: list[Item], revision: str) -> str:
    def pick(kind: str, table: str) -> list[str]:
        return [sql for k, t, sql in items if k == kind and t == table]

    out: list[str] = [HEADER.format(revision=revision)]
    out += [sql + "\n" for sql in pick("FUNCTION", "audit_log_immutable()")]

    for title, description, tables in GROUPS:
        out += ["\n" + RULE, f"-- {title}", f"--    {description}", RULE + "\n"]
        for table in tables:
            out.append(f"-- {table}")
            for kind in ("TABLE", "SEQUENCE", "CONSTRAINT"):
                out += [sql + "\n" for sql in pick(kind, table)]
            indexes = pick("INDEX", table)
            out += indexes
            if indexes:
                out.append("")
            out.append("")

    out += ["\n" + RULE, "-- 7. Внешние ключи (связи между таблицами) по разделам", RULE + "\n"]
    for title, _, tables in GROUPS:
        foreign_keys = [sql for table in tables for sql in pick("FK CONSTRAINT", table)]
        if foreign_keys:
            out.append(f"-- {title}")
            out += [sql + "\n" for sql in foreign_keys]

    out += ["\n" + RULE, "-- 8. Триггеры", RULE + "\n"]
    out += [sql + "\n" for kind, _, sql in items if kind == "TRIGGER"]

    out += [
        "\n" + RULE,
        "-- 9. Версия схемы для Alembic: без этой строки `alembic upgrade head`",
        "--    попытался бы создать таблицы заново",
        RULE + "\n",
        f"INSERT INTO alembic_version (version_num) VALUES ('{revision}');\n",
        "COMMIT;\n",
        f"\\echo 'create_db.sql: схема создана, версия Alembic {revision}'",
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def main(argv: list[str]) -> None:
    if len(argv) != 3:
        sys.exit("usage: python -m db.gen_create SCHEMA_DUMP.sql OUTPUT.sql REVISION")
    dump_path, out_path, revision = argv
    items = parse(Path(dump_path).read_text(encoding="utf-8"))
    check(items)
    text = render(items, revision)
    Path(out_path).write_text(text, encoding="utf-8", newline="\n")
    print(len(text.splitlines()), "lines")


if __name__ == "__main__":
    main(sys.argv[1:])
