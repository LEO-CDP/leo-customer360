"""Fake-connection tests for dagster_db_maintenance: assert the SQL and parameters, no database."""
import argparse
from datetime import datetime, timedelta

import pytest

import dagster_db_maintenance as m

CUTOFF = datetime(2026, 1, 1)
OLD, NEW = CUTOFF - timedelta(days=1), CUTOFF + timedelta(days=1)


class Cursor:
    def __init__(self, ts, rowcounts=()):
        self.ts, self.rowcounts, self.sql = ts, list(rowcounts), []  # ts: {id: timestamp}
        self.rowcount, self.row = 0, None

    def execute(self, sql, params=()):
        self.sql.append((sql, params))
        if sql.startswith("select (now()"):
            self.row = (CUTOFF,)
        elif sql.startswith("select min(id)"):
            self.row = (min(self.ts), max(self.ts))
        elif sql.startswith("select count"):
            self.row = (7,)
        elif sql.startswith("delete"):
            self.rowcount = self.rowcounts.pop(0) if self.rowcounts else 0
        elif "where id >=" in sql:
            self.row = next(((t,) for i, t in sorted(self.ts.items()) if i >= params[0]), None)
        else:
            self.row = ("1 MB",)

    def fetchone(self):
        return self.row


class Conn:
    def __init__(self, cur):
        self.cur = cur

    def cursor(self):
        return self.cur

    def commit(self):
        pass

    def close(self):
        pass


def deletes(cur):
    return [(s, p) for s, p in cur.sql if s.startswith("delete")]


ROWS = {i: OLD if i <= 6 else NEW for i in range(1, 9)}


def test_runs_delete_only_finished_and_walk_past_skipped_rows():
    cur = Cursor(ROWS, rowcounts=[0, 2, 1])  # first batch is all unfinished
    n = m.prune(Conn(cur), "runs", "create_timestamp", 30, 2, True, statuses=m.FINISHED_STATUSES)
    assert n == 3
    sql = "delete from runs where id between %s and %s and status = any(%s) and create_timestamp < %s"
    finished = ["SUCCESS", "FAILURE", "CANCELED"]
    assert deletes(cur) == [(sql, (a, a + 1, finished, CUTOFF)) for a in (1, 3, 5)]


@pytest.mark.parametrize("table", ["event_logs", "job_ticks"])
def test_log_table_delete_sql_unchanged(table):
    cur = Cursor(ROWS)
    m.prune(Conn(cur), table, "timestamp", 14, 10, True)
    assert deletes(cur) == [(f"delete from {table} where id between %s and %s", (1, 6))]


def args(**kw):
    base = dict(retention_days=14, run_retention_days=30, batch=10, execute=False, vacuum_full=False)
    return argparse.Namespace(**{**base, **kw})


def test_dry_run_deletes_nothing_and_reports_runs(monkeypatch, capsys):
    cur = Cursor(ROWS)
    monkeypatch.setattr(m, "connect", lambda *a, **k: Conn(cur))
    m.cmd_cleanup(args())
    assert not deletes(cur)
    assert not [s for s, _ in cur.sql if s.startswith("VACUUM")]
    assert "runs: DRY-RUN would delete 7 finished rows" in capsys.readouterr().out


@pytest.mark.parametrize("full, opts", [(False, "ANALYZE"), (True, "FULL, ANALYZE")])
def test_vacuum_includes_run_tables(monkeypatch, full, opts):
    cur = Cursor(ROWS)
    monkeypatch.setattr(m, "connect", lambda *a, **k: Conn(cur))
    m.cmd_cleanup(args(execute=True, vacuum_full=full))
    assert [s for s, _ in cur.sql if s.startswith("VACUUM")] == [
        f"VACUUM ({opts}) {t}" for t in ("event_logs", "job_ticks", "runs", "run_tags")
    ]


@pytest.mark.parametrize("kw", [
    {"retention_days": 0},
    {"run_retention_days": 0},
    {"run_retention_days": 13},
])
def test_invalid_retention_refused_before_connecting(monkeypatch, kw):
    monkeypatch.setattr(m, "connect", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(SystemExit):
        m.cmd_cleanup(args(execute=True, **kw))
