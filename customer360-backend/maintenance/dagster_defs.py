"""Maintenance jobs: database cleanup, backup, persona archive, storage check and alerts.

Every schedule and the failure sensor are STOPPED by default: switch them on in the Dagster UI.

Runs are capped at DAGSTER_MAX_RUNTIME_SECONDS (default 3 h), so keep a manual archive run's
max_minutes below that.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

from dagster import (  # noqa: E402
    Config,
    DefaultScheduleStatus,
    DefaultSensorStatus,
    Definitions,
    Failure,
    OpExecutionContext,
    RunFailureSensorContext,
    ScheduleDefinition,
    job,
    op,
    run_failure_sensor,
)

from maintenance import alerts, backup, checks  # noqa: E402

TIMEZONE = "Asia/Ho_Chi_Minh"
ERROR_LIMIT = 300


def _run(context, args) -> list:
    """Run `python <args>` from the backend directory, logging output as it arrives."""
    lines = []
    with subprocess.Popen(
        [sys.executable, "-u", *args],
        cwd=BACKEND_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        try:
            for line in process.stdout:
                lines.append(line.rstrip())
                context.log.info(lines[-1])
        except BaseException:  # run terminated: do not leave the child working
            process.kill()
            raise
    if process.returncode:
        # Database errors end with CONTEXT lines and a blank one: prefer a line naming an error.
        output = [line for line in reversed(lines) if line.strip()] or ["no output"]
        last = next((line for line in output if re.search("error|exception|refus", line, re.I)), output[0])
        raise Failure(description=f"exit code {process.returncode}: {last[:ERROR_LIMIT]}")
    return lines


@op
def dagster_cleanup_op(context: OpExecutionContext) -> None:
    _run(
        context,
        [
            os.path.join(BACKEND_DIR, "scripts", "dagster_db_maintenance.py"),
            "cleanup",
            "--retention-days", os.environ.get("DB_LOG_RETENTION_DAYS") or "14",
            "--run-retention-days", os.environ.get("DB_RUN_RETENTION_DAYS") or "30",
            "--execute",
        ],
    )


def _days(configured, env_name, default) -> str:
    """Launch config first, then the environment. The script itself validates the value."""
    return str(configured) if configured is not None else os.environ.get(env_name) or default


class BackupConfig(Config):
    execute: bool = False  # a manual launch is a dry run; the schedule sets it
    retention_days: Optional[int] = None  # BACKUP_RETENTION_DAYS, else 14


@op
def backup_op(context: OpExecutionContext, config: BackupConfig) -> None:
    args = ["-m", "maintenance.backup", "--retention-days",
            _days(config.retention_days, "BACKUP_RETENTION_DAYS", "14")]
    _run(context, [*args, "--execute"] if config.execute else args)


class PersonaArchiveConfig(Config):
    retention_days: Optional[int] = None  # PERSONA_RETENTION_DAYS, else 30
    max_minutes: float = 120
    batch_size: int = 5000
    execute: bool = False  # a manual launch is a dry run; the schedule sets it
    vacuum_full: bool = False  # locks the persona tables until done


@op
def persona_archive_op(context: OpExecutionContext, config: PersonaArchiveConfig) -> None:
    if config.execute:  # it deletes rows: there must be a recent backup
        last = backup.last_success()
        if not last or datetime.now(timezone.utc) - last >= timedelta(hours=checks.FRESH_HOURS):
            raise Failure(
                description=f"no successful backup in the last {checks.FRESH_HOURS} hours: "
                "run s3_db_backup_job with execute: true first"
            )
    args = [
        "-m", "maintenance.persona_archive",
        "--retention-days", _days(config.retention_days, "PERSONA_RETENTION_DAYS", "30"),
        "--max-minutes", str(config.max_minutes),
        "--batch-size", str(config.batch_size),
    ]
    if config.execute:
        args.append("--execute")
    if config.vacuum_full:
        args.append("--vacuum-full")
    for line in _run(context, args):
        if line.startswith('{"execute"'):
            warnings = json.loads(line).get("vacuum_warnings")
            if warnings:
                context.log.warning(f"VACUUM warnings: {warnings}")


@op
def storage_check_op(context: OpExecutionContext) -> None:
    result = checks.run_storage_check(context.instance)
    context.log.info(f"storage check: {result}")


@op
def alert_test_op(context: OpExecutionContext) -> None:
    context.log.info(f"test alert: {alerts.send_test()}")


class S3LifecycleConfig(Config):
    execute: bool = False


@op
def s3_lifecycle_op(context: OpExecutionContext, config: S3LifecycleConfig) -> None:
    _run(context, ["-m", "maintenance.s3_lifecycle", *(["--execute"] if config.execute else [])])


# render_dagster_instance.py limits every distinct backend_job value to one run at a time, so a
# new value needs no registration. The long jobs share one; the others never wait for them.
@job(tags={"backend_job": "maintenance"})
def dagster_cleanup_job():
    dagster_cleanup_op()


@job(tags={"backend_job": "maintenance"})
def s3_db_backup_job():
    backup_op()


@job(tags={"backend_job": "maintenance"})
def persona_archive_job():
    persona_archive_op()


@job(tags={"backend_job": "maintenance_check"})
def storage_check_job():
    storage_check_op()


@job(tags={"backend_job": "maintenance_alert"})
def alert_test_job():
    alert_test_op()


@job(tags={"backend_job": "maintenance_lifecycle"})
def s3_lifecycle_job():
    s3_lifecycle_op()


def _first_error_line(context) -> str:
    for event in context.get_step_failure_events():
        error = event.event_specific_data.error
        if error:
            message = (error.cause or error).message
            break
    else:
        message = context.failure_event.message or ""
    return (message.strip().splitlines() or ["unknown error"])[0][:ERROR_LIMIT]


# alert_test_job is left out: it is run by hand and its failure means alerting itself is broken.
# A sensor starts no runs, so a failing alert cannot trigger another one.
@run_failure_sensor(
    monitored_jobs=[
        dagster_cleanup_job,
        s3_db_backup_job,
        persona_archive_job,
        storage_check_job,
        s3_lifecycle_job,
    ],
    default_status=DefaultSensorStatus.STOPPED,
)
def maintenance_failure_sensor(context: RunFailureSensorContext):
    """Alert on a failed maintenance run. STOPPED by default, like the schedules."""
    run = context.dagster_run
    try:
        alerts.send(
            "critical",
            f"{run.job_name} failed",
            f"run {run.run_id}\n{_first_error_line(context)}",
        )
    except Exception as exc:  # noqa: BLE001
        context.log.error(f"failure alert not sent: {type(exc).__name__}: {exc}")


schedules = [
    ScheduleDefinition(
        name=name,
        job=job_definition,
        cron_schedule=cron,
        run_config=run_config,
        execution_timezone=TIMEZONE,
        default_status=DefaultScheduleStatus.STOPPED,
    )
    for name, job_definition, cron, run_config in (
        ("dagster_cleanup_schedule", dagster_cleanup_job, "30 1 * * *", None),
        (
            "s3_db_backup_schedule",
            s3_db_backup_job,
            "30 0 * * *",
            {"ops": {"backup_op": {"config": {"execute": True}}}},
        ),
        (
            "persona_archive_schedule",
            persona_archive_job,
            "0 5 * * *",
            {"ops": {"persona_archive_op": {"config": {"execute": True}}}},
        ),
        ("storage_check_schedule", storage_check_job, "0 */6 * * *", None),
    )
]

defs = Definitions(
    jobs=[
        dagster_cleanup_job,
        s3_db_backup_job,
        persona_archive_job,
        storage_check_job,
        alert_test_job,
        s3_lifecycle_job,
    ],
    schedules=schedules,
    sensors=[maintenance_failure_sensor],
)
