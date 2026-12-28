#!/usr/bin/env python3
"""Dagster Postgres maintenance: prune old event logs / schedule ticks, and report DB size.

Why: on 2026-12 the shared vDB instance filled its 20 GB volume (Dagster `event_logs` alone was
~10 GB) and Postgres stopped. This keeps that table bounded and lets CI warn before it recurs.

Runs INSIDE the dagster pod (it already has DB_HOST/DB_PORT/DB_USER/DB_PASSWORD and psycopg2;
the DB is private, so CI reaches it via `kubectl exec -i deploy/dagster -- python3 - ...`):

  python3 dagster_db_maintenance.py size    --volume-gb 30 --warn-pct 70 --crit-pct 90
  python3 dagster_db_maintenance.py cleanup --retention-days 14            # dry-run (default)
  python3 dagster_db_maintenance.py cleanup --retention-days 14 --execute  # really delete
  python3 dagster_db_maintenance.py cleanup --retention-days 14 --execute --vacuum-full

`event_logs` and `job_ticks` are pruned after --retention-days. `runs` are pruned after
--run-retention-days (default 30), finished ones only (SUCCESS/FAILURE/CANCELED); `run_tags` go with
them (ON DELETE CASCADE). Plain VACUUM runs after each prune (no long lock, reuses space so the table
stops growing); VACUUM FULL (returns space to the OS, takes an exclusive lock) only on request.
"""
import argparse
import os
import sys

import psycopg2

DAGSTER_DB = os.environ.get("DAGSTER_PG_DB", "dagster")
# table -> timestamp column. Both have a monotonically increasing integer PK `id`.
PRUNE_TABLES = {"event_logs": "timestamp", "job_ticks": "timestamp"}
# Only these runs are ever deleted; anything unfinished or unknown is kept, however old.
FINISHED_STATUSES = ["SUCCESS", "FAILURE", "CANCELED"]


def connect(dbname, autocommit=False):
    conn = psycopg2.connect(
        host=os.environ["DB_HOST"],
        port=os.environ.get("DB_PORT", "5432"),
        dbname=dbname,
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=15,
    )
    conn.autocommit = autocommit
    return conn


def gb(n):
    return n / 1024**3


def cmd_size(args):
    """Print sizes and a LEVEL line (ok|warn|crit). Exit code is always 0 so CI decides via LEVEL."""
    conn = connect("postgres", autocommit=True)
    cur = conn.cursor()
    cur.execute("select datname, pg_database_size(datname) from pg_database order by 2 desc")
    dbs = cur.fetchall()
    conn.close()
    total = sum(s for _, s in dbs)
    pct = 100.0 * gb(total) / args.volume_gb
    level = "crit" if pct >= args.crit_pct else "warn" if pct >= args.warn_pct else "ok"

    conn = connect(DAGSTER_DB, autocommit=True)
    cur = conn.cursor()
    cur.execute(
        "select relname, pg_total_relation_size(relid) from pg_stat_user_tables "
        "order by 2 desc limit 3"
    )
    top = cur.fetchall()
    conn.close()

    print(f"LEVEL={level}")
    print(f"DB data: {gb(total):.1f} GB of {args.volume_gb:g} GB volume ({pct:.0f}%) "
          f"[warn>={args.warn_pct}%, crit>={args.crit_pct}%]")
    print("Databases: " + ", ".join(f"{n} {gb(s):.1f} GB" for n, s in dbs[:4]))
    print(f"Largest {DAGSTER_DB} tables: " + ", ".join(f"{n} {gb(s):.2f} GB" for n, s in top))
    # shortcut: sums database sizes, not the volume's true usage (WAL/temp excluded); upgrade by
    # reading volumeUsed from the vDB API if that gap ever matters.


def prune(conn, table, ts_col, retention_days, batch, execute, statuses=None):
    """Delete rows older than the cutoff in id-range batches. Returns rows deleted (or counted).

    With `statuses`, only rows in one of them (and themselves older than the cutoff) are touched.
    """
    cur = conn.cursor()
    # Dagster stores naive UTC timestamps. There is no index on the timestamp column, and a seq
    # scan of a 10 GB table on a 200-IOPS volume takes many minutes, so find the cutoff id by
    # binary search over the primary key (ids grow with time): ~25 index probes.
    cur.execute("select (now() at time zone 'utc') - make_interval(days => %s)", (retention_days,))
    cutoff = cur.fetchone()[0]
    cur.execute(f"select min(id), max(id) from {table}")
    low, high = cur.fetchone()
    if low is None:
        conn.commit()
        print(f"{table}: empty")
        return 0

    def ts_at(i):  # timestamp of the first row with id >= i
        cur.execute(f"select {ts_col} from {table} where id >= %s order by id limit 1", (i,))
        r = cur.fetchone()
        return r[0] if r else None

    if ts_at(low) >= cutoff:
        conn.commit()
        print(f"{table}: nothing older than {retention_days}d")
        return 0
    lo, hi = low, high  # invariant: ts_at(lo) < cutoff
    while lo < hi:
        mid = (lo + hi + 1) // 2
        t = ts_at(mid)
        if t is not None and t < cutoff:
            lo = mid
        else:
            hi = mid - 1
    cutoff_id = lo
    conn.commit()
    extra, params = "", ()
    if statuses:
        # The timestamp is re-checked per row: historical runs can have ids out of time order.
        extra, params = f" and status = any(%s) and {ts_col} < %s", (statuses, cutoff)
    if not execute:
        if statuses:  # the id range includes kept rows, so count; `runs` is small enough for that
            cur.execute(f"select count(*) from {table} where id between %s and %s{extra}",
                        (low, cutoff_id, *params))
            n = cur.fetchone()[0]
            conn.commit()
            print(f"{table}: DRY-RUN would delete {n} finished rows (older than {cutoff:%Y-%m-%d})")
            return n
        # shortcut: id-range estimate (<= actual rows if ids have gaps), because an exact count(*)
        # over millions of rows takes minutes on this 200-IOPS volume; fine for a dry-run.
        n = cutoff_id - low + 1
        print(f"{table}: DRY-RUN would delete up to ~{n} rows (id {low}..{cutoff_id}, "
              f"older than {cutoff:%Y-%m-%d})")
        return n
    deleted = 0
    start = low
    while start <= cutoff_id:
        end = min(start + batch - 1, cutoff_id)
        cur.execute(f"delete from {table} where id between %s and %s{extra}", (start, end, *params))
        deleted += cur.rowcount
        conn.commit()  # short transactions: no long locks, WAL stays bounded
        start = end + 1
    print(f"{table}: deleted {deleted} rows (id <= {cutoff_id})")
    return deleted


def cmd_cleanup(args):
    if args.retention_days < 1:
        sys.exit("refusing retention-days < 1")
    if args.run_retention_days < args.retention_days:  # also covers < 1
        sys.exit("refusing run-retention-days shorter than retention-days")
    conn = connect(DAGSTER_DB)
    total = 0
    for table, ts_col in PRUNE_TABLES.items():
        total += prune(conn, table, ts_col, args.retention_days, args.batch, args.execute)
    # create_timestamp looks like local time (UTC+7), not UTC; 7h does not matter at this retention.
    total += prune(conn, "runs", "create_timestamp", args.run_retention_days, args.batch,
                   args.execute, statuses=FINISHED_STATUSES)
    conn.close()
    if not args.execute:
        print("dry-run only; pass --execute to delete")
        return
    vac = connect(DAGSTER_DB, autocommit=True)  # VACUUM cannot run inside a transaction
    cur = vac.cursor()
    for table in (*PRUNE_TABLES, "runs", "run_tags"):
        stmt = f"VACUUM ({'FULL, ' if args.vacuum_full else ''}ANALYZE) {table}"
        print(stmt)
        cur.execute(stmt)
    cur.execute("select pg_size_pretty(pg_database_size(current_database()))")
    print(f"{DAGSTER_DB} database size now: {cur.fetchone()[0]} (deleted {total} rows)")
    vac.close()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("size", help="report DB size vs volume and a LEVEL line")
    s.add_argument("--volume-gb", type=float, required=True)
    s.add_argument("--warn-pct", type=float, default=70)
    s.add_argument("--crit-pct", type=float, default=90)
    s.set_defaults(fn=cmd_size)
    c = sub.add_parser("cleanup", help="prune old event_logs / job_ticks / finished runs, then VACUUM")
    c.add_argument("--retention-days", type=int, default=14)
    c.add_argument("--run-retention-days", type=int, default=30, help="finished runs; >= retention-days")
    c.add_argument("--batch", type=int, default=20000, help="ids deleted per transaction")
    c.add_argument("--execute", action="store_true", help="really delete (default is dry-run)")
    c.add_argument("--vacuum-full", action="store_true", help="VACUUM FULL: reclaim disk, exclusive lock")
    c.set_defaults(fn=cmd_cleanup)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
