"""A retried tracking file must count once in the campaign daily numbers.

SQLite runs the real repository SQL, so commits and rollbacks are real too.
"""

import json
import re
import sqlite3
from io import BytesIO
from unittest.mock import MagicMock

import pytest

from source_analytics.config import AnalyticsSettings
from source_analytics.tracking_log_service import TrackingLogAggregationService
from test_tracking_log_components import StateRedis

TENANT = "11111111-1111-1111-1111-111111111111"
SOURCE = "22222222-2222-2222-2222-222222222222"
CAMPAIGN = "33333333-3333-3333-3333-333333333333"
VARIANT = "44444444-4444-4444-4444-444444444444"
FILE_A = "events/2026-08-25-08/a.jsonl"
FILE_B = "events/2026-08-25-08/b.jsonl"


class Cursor:
    def __init__(self, connection):
        self.cursor = connection.cursor()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.cursor.close()

    def execute(self, query, params=()):
        if query.startswith("SET app.tenant_id"):
            return
        self.cursor.execute(
            re.sub(r"NOW\(\)", "CURRENT_TIMESTAMP", query.replace("%s", "?")),
            [value if isinstance(value, int) else str(value) for value in params],
        )

    def fetchone(self):
        return self.cursor.fetchone()

    @property
    def rowcount(self):
        return self.cursor.rowcount


class Database:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute("ATTACH ':memory:' AS customer360")
        self.connection.executescript(
            f"""
            CREATE TABLE customer360.sys_data_source (
                data_source_id, tenant_id, status INT, total_tracked_event INT,
                avg_daily_event INT, avg_events_per_profile REAL, updated_at);
            CREATE TABLE customer360.crm_campaign_experiments (
                tenant_id, experiment_id, campaign_id);
            CREATE TABLE customer360.crm_campaign_experiment_variants (
                tenant_id, experiment_id, variant_id);
            CREATE TABLE customer360.crm_campaign_performance_daily (
                tenant_id, campaign_id, report_date, experiment_variant_id,
                spend NUMERIC, impressions INT, clicks INT, conversions INT,
                revenue_estimated NUMERIC, updated_at);
            CREATE UNIQUE INDEX customer360.ux_variant ON crm_campaign_performance_daily
                (tenant_id, campaign_id, report_date, experiment_variant_id)
                WHERE experiment_variant_id IS NOT NULL;
            CREATE TABLE customer360.crm_campaign_performance_files (
                tenant_id, data_source_id, object_key, events_counted INT, updated_at,
                PRIMARY KEY (tenant_id, data_source_id, object_key));
            INSERT INTO customer360.sys_data_source (data_source_id, tenant_id, status)
                VALUES ('{SOURCE}', '{TENANT}', 1);
            INSERT INTO customer360.crm_campaign_experiments
                VALUES ('{TENANT}', 'experiment', '{CAMPAIGN}');
            INSERT INTO customer360.crm_campaign_experiment_variants
                VALUES ('{TENANT}', 'experiment', '{VARIANT}');
            """
        )

    def cursor(self):
        return Cursor(self.connection)

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def clicks(self):
        return self.connection.execute(
            "SELECT SUM(clicks) FROM customer360.crm_campaign_performance_daily"
        ).fetchone()[0]


def click():
    # No event_id: equal lines are still separate clicks.
    return json.dumps(
        {
            "event_time": "2026-08-25T08:01:00Z",
            "campaign_id": CAMPAIGN,
            "experiment_variant_id": VARIANT,
            "payload": {"event_name": "click", "user_id": "user-1"},
        }
    )


def run(database, redis_client, files, profiles=None):
    s3 = MagicMock()
    s3.get_paginator.return_value.paginate.return_value = [
        {"Contents": [{"Key": key} for key in files]}
    ]
    s3.get_object.side_effect = lambda **kwargs: {
        "Body": BytesIO("\n".join(files[kwargs["Key"]]).encode())
    }
    TrackingLogAggregationService(
        settings=AnalyticsSettings.from_environment(),
        s3_client=s3,
        redis_client=redis_client,
        db_connection=database,
        source_loader=lambda *_args: [(SOURCE, TENANT)],
        database_connector=MagicMock(),
        dao_session_factory=MagicMock(),
        raw_profile_repository_factory=lambda _session: profiles or MagicMock(),
        clock=lambda: "2026-08-25-08",
    ).run(data_source_limit=0, lock_acquired=True)


@pytest.fixture
def redis_client():
    client = StateRedis()
    client.values[AnalyticsSettings.from_environment().event_catalog_cache_key] = "[]"
    return client


def test_crash_before_the_redis_checkpoint_counts_once(redis_client, monkeypatch):
    database = Database()
    files = {FILE_A: [click()] * 3}
    with monkeypatch.context() as patch:
        patch.setattr(
            "source_analytics.source_state.SourceStateStore.increment_hourly_count",
            MagicMock(side_effect=ConnectionError("redis is down")),
        )
        with pytest.raises(ConnectionError):
            run(database, redis_client, files)
    assert database.clicks() == 3

    run(database, redis_client, files)

    assert database.clicks() == 3


def test_cleared_redis_counts_once_and_new_files_still_count(redis_client):
    database = Database()
    run(database, redis_client, {FILE_A: [click()] * 3})
    redis_client.states.clear()
    redis_client.locked_keys.clear()
    redis_client.hll.clear()

    run(database, redis_client, {FILE_A: [click()] * 3, FILE_B: [click()] * 2})

    assert database.clicks() == 5


def test_crash_inside_a_file_counts_only_the_rest(redis_client):
    database = Database()
    files = {FILE_A: [click()] * 3}
    profiles = MagicMock()
    profiles.upsert_raw_profile.side_effect = [None, RuntimeError("crash")]
    with pytest.raises(RuntimeError, match="crash"):
        run(database, redis_client, files, profiles)
    assert database.clicks() == 1

    run(database, redis_client, files)

    assert database.clicks() == 3
