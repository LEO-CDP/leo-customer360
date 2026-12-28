import io
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from dagster import DagsterInstance

from maintenance import checks
from maintenance.checks import GB, MB

NOW = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "gigabytes,level", [(20.9, None), (21, "warning"), (26.9, "warning"), (27, "critical")]
)
def test_database_limits(gigabytes, level):
    problems = checks.database_problems(int(gigabytes * GB), 30)
    assert [p[0] for p in problems] == ([level] if level else [])


def snap(db, **buckets):
    return {
        "database_bytes": db,
        "buckets": {k: {"bytes": v, "objects": 1} for k, v in buckets.items()},
        "unreadable": [],
    }


def test_growth_is_scaled_to_a_day():
    two_days = timedelta(days=2)
    assert checks.mb_per_day(0, 400 * MB, two_days) == 200
    assert checks.growth_problems(snap(0, a=0), snap(400 * MB, a=400 * MB), two_days, 200) == []
    assert len(checks.growth_problems(snap(0, a=0), snap(402 * MB, a=402 * MB), two_days, 200)) == 2
    assert checks.growth_problems(snap(GB, a=GB), snap(0, a=0), two_days, 200) == []


def test_bucket_unreadable_last_time_is_not_growth():
    old = {**snap(0), "unreadable": ["a"]}
    assert checks.growth_problems(old, snap(0, a=GB), timedelta(days=1), 200) == []


def test_ignored_bucket_is_not_growth():
    day = timedelta(days=1)
    assert checks.growth_problems(snap(0, a=0), snap(0, a=0, b=GB), day, 200, {"b"}) == []


@pytest.mark.parametrize("age,stale", [(None, True), (27, True), (1, False)])
def test_backup_freshness_uses_the_manifest_not_the_run(age, stale):
    class On:
        name = "s3_db_backup_schedule"

        def all_instigator_state(self, instigator_type):
            state = SimpleNamespace(
                instigator_name=self.name,
                status=checks.InstigatorStatus.RUNNING,
                instigator_data=SimpleNamespace(start_timestamp=NOW.timestamp() - 48 * 3600),
            )
            return [state]

        def get_runs(self, *args, **kwargs):
            raise AssertionError("run status must not be used for the backup")

    last = None if age is None else NOW - timedelta(hours=age)
    jobs = checks._job_states(On(), NOW, lambda: last)
    assert bool(checks.freshness_problems(NOW.timestamp(), jobs)) is stale


def test_freshness():
    now = NOW.timestamp()
    old, new = now - 27 * 3600, now - 3600
    jobs = [("off", None, False), ("new", new, False), ("fresh", old, True), ("stale", old, False)]
    assert [m.split(":")[0] for _, m in checks.freshness_problems(now, jobs)] == ["stale"]


class S3:
    def __init__(self, objects, broken=()):
        self.objects, self.broken = objects, broken  # {bucket: {key: bytes}}

    def list_buckets(self):
        return {"Buckets": [{"Name": n} for n in self.objects]}

    def get_paginator(self, name):
        s3 = self

        class Pages:
            def paginate(self, Bucket, Prefix=""):
                if Bucket in s3.broken:
                    raise OSError("denied")
                items = s3.objects[Bucket].items()
                return [{"Contents": [{"Key": k, "Size": len(v)} for k, v in items if k.startswith(Prefix)]}]

        return Pages()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Bucket][Key])}

    def put_object(self, Bucket, Key, Body):
        self.objects[Bucket][Key] = Body


class NoSchedules:
    def all_instigator_state(self, instigator_type):
        return []


def check(s3, monkeypatch, db_bytes=GB, instance=None):
    monkeypatch.setenv("MINIO_BUCKET", "main")
    sent = []
    result = checks.run_storage_check(
        instance or NoSchedules(),
        s3=s3,
        database_bytes=lambda: db_bytes,
        now=NOW,
        send=lambda *a: sent.append(a),
    )
    return result, sent


def test_first_run_writes_snapshot_and_stays_quiet(monkeypatch):
    s3 = S3({"main": {"a": b"12345"}})
    result, sent = check(s3, monkeypatch)
    assert not sent and result["notes"]
    stored = json.loads(s3.objects["main"]["metrics/storage/20261227T120000Z.json"])
    assert stored["buckets"] == {"main": {"bytes": 5, "objects": 1}}


def test_compares_with_newest_snapshot_old_enough(monkeypatch):
    s3 = S3(
        {
            "main": {
                "metrics/storage/20261220T000000Z.json": json.dumps(snap(10 * GB)).encode(),
                "metrics/storage/20261226T120000Z.json": json.dumps(snap(0)).encode(),
                "metrics/storage/20261227T060000Z.json": json.dumps(snap(10 * GB)).encode(),
            }
        }
    )
    _, sent = check(s3, monkeypatch)
    assert len(sent) == 1 and "database grew 1024 MB/day" in sent[0][2]


def test_unreadable_bucket_and_full_disk_make_one_critical_alert(monkeypatch):
    result, sent = check(S3({"main": {}, "bad": {}}, broken={"bad"}), monkeypatch, db_bytes=28 * GB)
    assert len(sent) == 1 and sent[0][0] == "critical"
    assert "bad cannot be read" in sent[0][2]
    assert result["snapshot"]["unreadable"] == ["bad"] and "main" in result["snapshot"]["buckets"]


def test_job_states_reads_the_real_instance_api(monkeypatch, tmp_path):
    """A schedule switched on 27 h ago, stored the way Dagster stores it, with no success."""
    from dagster._core.definitions.run_request import InstigatorType
    from dagster._core.remote_origin import (
        InProcessCodeLocationOrigin,
        RemoteInstigatorOrigin,
        RemoteRepositoryOrigin,
    )
    from dagster._core.scheduler.instigation import (
        InstigatorState,
        InstigatorStatus,
        ScheduleInstigatorData,
    )
    from dagster._core.types.loadable_target_origin import LoadableTargetOrigin

    origin = RemoteRepositoryOrigin(
        InProcessCodeLocationOrigin(LoadableTargetOrigin(python_file="x.py")), "repo"
    )
    with DagsterInstance.local_temp(str(tmp_path)) as instance:
        instance.add_instigator_state(
            InstigatorState(
                RemoteInstigatorOrigin(repository_origin=origin, instigator_name="persona_archive_schedule"),
                InstigatorType.SCHEDULE,
                InstigatorStatus.RUNNING,
                ScheduleInstigatorData("0 5 * * *", NOW.timestamp() - 27 * 3600),
            )
        )
        _, sent = check(S3({"main": {}}), monkeypatch, instance=instance)
    assert "persona_archive_job: no successful run" in sent[0][2]
    assert "dagster_cleanup_job" not in sent[0][2]
