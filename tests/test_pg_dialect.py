"""PostgreSQL 适配层单测：SQL 方言翻译、DDL 转换、连接包装器事务/归还。"""

from __future__ import annotations

import unittest
from unittest import mock

from server import database


class PgSqlTranslationTest(unittest.TestCase):
    def test_placeholders_and_quotes(self):
        sql = "SELECT * FROM t WHERE a = ? AND b = 'x?y' AND c = ?"
        self.assertEqual(
            database.pg_translate_sql(sql),
            "SELECT * FROM t WHERE a = %s AND b = 'x?y' AND c = %s",
        )

    def test_insert_or_ignore(self):
        sql = "INSERT OR IGNORE INTO jobs (job_id, uploader) VALUES (?, ?)"
        out = database.pg_translate_sql(sql)
        self.assertTrue(out.startswith("INSERT INTO jobs"))
        self.assertTrue(out.endswith("ON CONFLICT DO NOTHING"))
        self.assertIn("VALUES (%s, %s)", out)

    def test_insert_or_replace_job_items(self):
        sql = (
            "INSERT OR REPLACE INTO job_items "
            "(job_id, filename, department, risk_level) VALUES (?, ?, ?, ?)"
        )
        out = database.pg_translate_sql(sql)
        self.assertIn("INSERT INTO job_items", out)
        self.assertIn("ON CONFLICT (job_id, filename) DO UPDATE SET", out)
        self.assertIn("department = EXCLUDED.department", out)
        self.assertIn("risk_level = EXCLUDED.risk_level", out)
        self.assertNotIn("job_id = EXCLUDED.job_id", out)
        self.assertNotIn("filename = EXCLUDED.filename", out)

    def test_scalar_max_to_greatest(self):
        sql = (
            "INSERT INTO job_display_sequence (day, last_no) VALUES (?, ?) "
            "ON CONFLICT(day) DO UPDATE SET last_no = MAX(last_no, excluded.last_no) "
            "RETURNING last_no"
        )
        out = database.pg_translate_sql(sql)
        self.assertIn("GREATEST(last_no, excluded.last_no)", out)
        self.assertNotIn("MAX(last_no", out)

    def test_aggregate_max_untouched(self):
        sql = "SELECT model, COUNT(*) AS n, MAX(dim) AS dim FROM assistant_embeddings GROUP BY model"
        self.assertEqual(database.pg_translate_sql(sql), sql)

    def test_begin_immediate(self):
        self.assertEqual(database.pg_translate_sql("BEGIN IMMEDIATE"), "BEGIN")

    def test_pragma_table_info(self):
        out = database.pg_translate_sql("PRAGMA table_info(users)")
        self.assertIn("information_schema.columns", out)
        self.assertIn("table_name = 'users'", out)
        self.assertIn("AS name", out)


class PgSchemaTest(unittest.TestCase):
    def test_schema_converted(self):
        statements = database.pg_prepare_schema(database._SCHEMA)
        joined = "\n".join(statements)
        self.assertIn("BIGSERIAL PRIMARY KEY", joined)
        self.assertNotIn("AUTOINCREMENT", joined)
        self.assertNotIn("BLOB", joined)
        self.assertIn("BYTEA", joined)
        self.assertIn("CREATE TABLE IF NOT EXISTS users", joined)
        self.assertTrue(all(stmt.strip() for stmt in statements))

    def test_split_respects_quotes_and_comments(self):
        script = (
            "-- comment; with semicolon\n"
            "CREATE TABLE t (v TEXT DEFAULT 'a;b');\n"
            "SELECT ';' AS x; -- tail\n"
        )
        stmts = database._split_sql_statements(script)
        self.assertEqual(len(stmts), 2)
        self.assertIn("'a;b'", stmts[0])
        self.assertIn("SELECT ';'", stmts[1])

    def test_backend_detection(self):
        with mock.patch.dict("os.environ", {"CITY_DATABASE_URL": "postgresql://u:p@db/x"}):
            self.assertEqual(database.db_backend(), "postgres")
        with mock.patch.dict("os.environ", {"CITY_DATABASE_URL": ""}):
            self.assertEqual(database.db_backend(), "sqlite")


class _FakeInfo:
    transaction_status = 0


class _FakePgCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))

    def fetchone(self):
        return {"id": 1}

    def fetchall(self):
        return [{"id": 1}]


class _FakePgConn:
    def __init__(self):
        self.autocommit = False
        self.info = _FakeInfo()
        self.executed = []
        self.committed = 0
        self.rolled_back = 0

    def cursor(self):
        return _FakePgCursor(self)

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        return _FakePgCursor(self)


class _FakePool:
    def __init__(self):
        self.returned = []

    def putconn(self, conn):
        self.returned.append(conn)


class PgConnWrapperTest(unittest.TestCase):
    def test_context_commits_translates_and_returns_to_pool(self):
        fake_conn = _FakePgConn()
        pool = _FakePool()
        with database._PgConn(pool, fake_conn) as conn:
            row = conn.execute("SELECT id FROM t WHERE a = ?", (7,)).fetchone()
            self.assertEqual(row["id"], 1)
        self.assertEqual(fake_conn.executed[0][0], "SELECT id FROM t WHERE a = %s")
        self.assertEqual(fake_conn.executed[0][1], (7,))
        self.assertEqual(fake_conn.committed, 1)
        self.assertEqual(pool.returned, [fake_conn])

    def test_context_rolls_back_on_error(self):
        fake_conn = _FakePgConn()
        pool = _FakePool()
        with self.assertRaises(RuntimeError):
            with database._PgConn(pool, fake_conn):
                raise RuntimeError("boom")
        self.assertEqual(fake_conn.rolled_back, 1)
        self.assertEqual(fake_conn.committed, 0)
        self.assertEqual(pool.returned, [fake_conn])

    def test_explicit_close_returns_once(self):
        fake_conn = _FakePgConn()
        pool = _FakePool()
        conn = database._PgConn(pool, fake_conn)
        conn.close()
        conn.close()
        self.assertEqual(len(pool.returned), 1)

    def test_isolation_level_none_enables_autocommit(self):
        fake_conn = _FakePgConn()
        conn = database._PgConn(_FakePool(), fake_conn)
        conn.isolation_level = None
        self.assertTrue(fake_conn.autocommit)
        conn.isolation_level = ""
        self.assertFalse(fake_conn.autocommit)


if __name__ == "__main__":
    unittest.main()
