import pytest
from botocore.exceptions import ClientError

from maintenance import s3_lifecycle as s3


def error(code):
    return ClientError({"Error": {"Code": code}}, "GetBucketLifecycleConfiguration")


class Client:
    def __init__(self, buckets, stored=None):
        self.buckets = buckets  # name -> rules
        self.stored = stored  # what the server keeps instead of what was sent
        self.puts = []

    def get_bucket_lifecycle_configuration(self, Bucket):
        if Bucket not in self.buckets:
            raise error("NoSuchBucket")
        if not self.buckets[Bucket]:
            raise error("NoSuchLifecycleConfiguration")
        return {"Rules": self.buckets[Bucket]}

    def put_bucket_lifecycle_configuration(self, Bucket, LifecycleConfiguration):
        rules = LifecycleConfiguration["Rules"]
        self.puts.append((Bucket, rules))
        self.buckets[Bucket] = self.stored(rules) if self.stored else rules


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("MINIO_BUCKET", "main")
    monkeypatch.delenv("PERSONA_ARCHIVE_BUCKET", raising=False)
    monkeypatch.delenv("ARCHIVE_STORAGE_CLASS", raising=False)


LOG_RULE = {
    "ID": "leo-maintenance-expire-dagster-logs",
    "Status": "Enabled",
    "Filter": {"Prefix": "dagster-compute-logs/"},
    "Expiration": {"Days": 90},
}


def test_dry_run_makes_no_put():
    client = Client({"main": []})
    s3.run(client)
    assert client.puts == []


def test_execute_sends_exact_prefix_and_days():
    client = Client({"main": []})
    s3.run(client, execute=True)
    assert client.puts == [("main", [LOG_RULE])]


@pytest.mark.parametrize("rules", [[{"ID": "someone-else"}], [{"Status": "Enabled"}]])
def test_unknown_rule_stops_everything(monkeypatch, rules):
    monkeypatch.setenv("ARCHIVE_STORAGE_CLASS", "COLD")
    client = Client({"main": [], "main-archive": rules})
    with pytest.raises(SystemExit, match="nothing changed"):
        s3.run(client, execute=True)
    assert client.puts == []


def test_own_old_rule_is_replaced():
    client = Client({"main": [{**LOG_RULE, "Expiration": {"Days": 14}}]})
    s3.run(client, execute=True)
    assert client.buckets["main"] == [LOG_RULE]


def test_server_defaults_are_tolerated():
    def legacy(rules):
        return [{**{k: v for k, v in r.items() if k != "Filter"}, "Prefix": r["Filter"]["Prefix"],
                 "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}} for r in rules]

    s3.run(Client({"main": []}, stored=legacy), execute=True)


def test_read_back_mismatch_fails():
    client = Client({"main": []}, stored=lambda rules: [{**rules[0], "Filter": {"Prefix": ""}}])
    with pytest.raises(SystemExit, match="do not match"):
        s3.run(client, execute=True)


def test_archive_skipped_without_class(capsys):
    client = Client({"main": [], "main-archive": []})
    s3.run(client, execute=True)
    assert [b for b, _ in client.puts] == ["main"]
    assert "ARCHIVE_STORAGE_CLASS is not set" in capsys.readouterr().out


def test_archive_skipped_without_bucket(monkeypatch, capsys):
    monkeypatch.setenv("ARCHIVE_STORAGE_CLASS", "COLD")
    client = Client({"main": []})
    s3.run(client, execute=True)
    assert [b for b, _ in client.puts] == ["main"]
    assert "does not exist" in capsys.readouterr().out


def test_archive_rule(monkeypatch):
    monkeypatch.setenv("ARCHIVE_STORAGE_CLASS", "COLD")
    client = Client({"main": [], "main-archive": []})
    s3.run(client, execute=True)
    archive = dict(client.puts)["main-archive"][0]
    assert archive["Filter"] == {"Prefix": "personas/"}
    assert archive["Transitions"] == [{"Days": 30, "StorageClass": "COLD"}]


def test_other_errors_raise_and_short_retention_refused():
    class Denied(Client):
        def get_bucket_lifecycle_configuration(self, Bucket):
            raise error("AccessDenied")

    with pytest.raises(ClientError):
        s3.run(Denied({}), execute=True)
    with pytest.raises(SystemExit):
        s3.run(Client({"main": []}), log_retention_days=6, execute=True)


@pytest.mark.parametrize("value,days", [("30", 30), ("", 90), (None, 90)])
def test_log_retention_comes_from_the_environment(monkeypatch, value, days):
    if value is None:
        monkeypatch.delenv("S3_LOG_RETENTION_DAYS", raising=False)
    else:
        monkeypatch.setenv("S3_LOG_RETENTION_DAYS", value)
    client = Client({"main": []})
    monkeypatch.setattr(s3, "make_client", lambda: client)
    s3.main(["--execute"])
    assert client.puts[0][1][0]["Expiration"] == {"Days": days}
