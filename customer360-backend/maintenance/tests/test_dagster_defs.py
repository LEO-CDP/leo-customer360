import sys
from datetime import datetime, timedelta, timezone

import pytest
from dagster import DefaultScheduleStatus, DefaultSensorStatus, Failure, build_op_context, build_schedule_context

from maintenance import checks, dagster_defs as d


def test_jobs_schedules_and_sensor():
    repo = d.defs.get_repository_def()
    assert {j.name for j in repo.get_all_jobs()} >= {
        "dagster_cleanup_job",
        "persona_archive_job",
        "storage_check_job",
        "alert_test_job",
        "s3_lifecycle_job",
        "s3_db_backup_job",
    }
    assert {(s.job_name, s.cron_schedule) for s in d.schedules} == {
        ("dagster_cleanup_job", "30 1 * * *"),
        ("s3_db_backup_job", "30 0 * * *"),
        ("persona_archive_job", "0 5 * * *"),
        ("storage_check_job", "0 */6 * * *"),
    }
    for s in d.schedules:
        assert s.execution_timezone == "Asia/Ho_Chi_Minh"
        assert s.default_status == DefaultScheduleStatus.STOPPED
    assert d.maintenance_failure_sensor.default_status == DefaultSensorStatus.STOPPED
    assert checks.SCHEDULED_JOBS.items() <= {s.name: s.job_name for s in d.schedules}.items()
    heavy = {d.dagster_cleanup_job.tags["backend_job"], d.persona_archive_job.tags["backend_job"]}
    for light in (d.storage_check_job, d.alert_test_job, d.s3_lifecycle_job):
        assert light.tags["backend_job"] not in heavy


class Popen:
    calls, code = [], 0
    output = ['{"execute": true, "vacuum_warnings": ["WARNING: skipping"]}\n']

    def __init__(self, args, **kwargs):
        Popen.calls.append(args)
        self.stdout, self.returncode = iter(Popen.output), Popen.code

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def popen(monkeypatch):
    monkeypatch.setattr(d.subprocess, "Popen", Popen)
    monkeypatch.setattr(d.backup, "last_success", lambda: datetime.now(timezone.utc))
    Popen.calls, Popen.code = [], 0


def test_cleanup_command(monkeypatch):
    monkeypatch.setenv("DB_LOG_RETENTION_DAYS", "7")
    monkeypatch.delenv("DB_RUN_RETENTION_DAYS", raising=False)
    d.dagster_cleanup_op(build_op_context())
    args = Popen.calls[0]
    assert args[0] == sys.executable and args[2].endswith("dagster_db_maintenance.py")
    assert args[3:] == ["cleanup", "--retention-days", "7", "--run-retention-days", "30", "--execute"]


def test_archive_command():
    d.persona_archive_op(build_op_context(), d.PersonaArchiveConfig(execute=True))
    args = Popen.calls[0]
    assert args[2:4] == ["-m", "maintenance.persona_archive"]
    assert args[4:] == ["--retention-days", "30", "--max-minutes", "120", "--batch-size", "5000", "--execute"]
    d.persona_archive_op(build_op_context(), d.PersonaArchiveConfig())
    assert "--execute" not in Popen.calls[1]


def test_only_the_schedule_really_archives():
    context = build_schedule_context(scheduled_execution_time=datetime(2026, 12, 28, tzinfo=timezone.utc))
    schedule = next(s for s in d.schedules if s.name == "persona_archive_schedule")
    config = schedule.evaluate_tick(context).run_requests[0].run_config
    assert config["ops"]["persona_archive_op"]["config"] == {"execute": True}
    assert d.persona_archive_job.execute_in_process(run_config=config).success
    assert Popen.calls[0][-1] == "--execute"


@pytest.mark.parametrize("age", [None, timedelta(hours=27)])
def test_archive_needs_a_recent_backup(monkeypatch, age):
    last = None if age is None else datetime.now(timezone.utc) - age
    monkeypatch.setattr(d.backup, "last_success", lambda: last)
    with pytest.raises(Failure, match="no successful backup"):
        d.persona_archive_op(build_op_context(), d.PersonaArchiveConfig(execute=True))
    assert not Popen.calls
    d.persona_archive_op(build_op_context(), d.PersonaArchiveConfig())  # dry runs are not gated
    assert len(Popen.calls) == 1


def test_only_the_schedule_really_backs_up():
    context = build_schedule_context(scheduled_execution_time=datetime(2026, 12, 28, tzinfo=timezone.utc))
    schedule = next(s for s in d.schedules if s.name == "s3_db_backup_schedule")
    config = schedule.evaluate_tick(context).run_requests[0].run_config
    assert d.s3_db_backup_job.execute_in_process(run_config=config).success
    d.backup_op(build_op_context(), d.BackupConfig())
    assert Popen.calls[0][2:] == ["-m", "maintenance.backup", "--retention-days", "14", "--execute"]
    assert "--execute" not in Popen.calls[1]


def test_lifecycle_is_dry_run_by_default():
    d.s3_lifecycle_op(build_op_context(), d.S3LifecycleConfig())
    d.s3_lifecycle_op(build_op_context(), d.S3LifecycleConfig(execute=True))
    assert "--execute" not in Popen.calls[0] and Popen.calls[1][-1] == "--execute"


def test_non_zero_exit_fails():
    Popen.code = 2
    with pytest.raises(Failure, match="exit code 2"):
        d.dagster_cleanup_op(build_op_context())


def test_failure_reason_is_the_error_line(monkeypatch):
    monkeypatch.setattr(Popen, "output", ["psycopg2.Error: the cause\n", "CONTEXT:  PL/pgSQL function f()\n", "\n"])
    Popen.code = 1
    with pytest.raises(Failure, match="exit code 1: psycopg2.Error: the cause"):
        d.dagster_cleanup_op(build_op_context())


def test_failure_sensor_sends_job_run_and_first_error_line(monkeypatch):
    from dagster import DagsterInstance, build_run_status_sensor_context, job, op

    @op
    def boom():
        raise ValueError("first line\nsecond line")

    @job
    def broken_job():
        boom()

    sent = []
    monkeypatch.setattr(d.alerts, "send", lambda *a: sent.append(a))
    instance = DagsterInstance.ephemeral()
    result = broken_job.execute_in_process(instance=instance, raise_on_error=False)
    context = build_run_status_sensor_context(
        sensor_name="maintenance_failure_sensor",
        dagster_event=result.get_run_failure_event(),
        dagster_instance=instance,
        dagster_run=result.dagster_run,
    ).for_run_failure()
    d.maintenance_failure_sensor(context)
    assert sent == [("critical", "broken_job failed", f"run {result.run_id}\nValueError: first line")]


def test_retention_config_beats_environment_beats_default(monkeypatch):
    def days():
        d.backup_op(build_op_context(), d.BackupConfig())
        d.persona_archive_op(build_op_context(), d.PersonaArchiveConfig())
        return [c[c.index("--retention-days") + 1] for c in Popen.calls[-2:]]

    monkeypatch.setenv("BACKUP_RETENTION_DAYS", "")
    monkeypatch.delenv("PERSONA_RETENTION_DAYS", raising=False)
    assert days() == ["14", "30"]
    monkeypatch.setenv("BACKUP_RETENTION_DAYS", "21")
    monkeypatch.setenv("PERSONA_RETENTION_DAYS", "60")
    assert days() == ["21", "60"]
    d.persona_archive_op(build_op_context(), d.PersonaArchiveConfig(retention_days=0))
    assert "0" in Popen.calls[-1]  # reaches the script, which refuses it
