"""S3 lifecycle rules for the platform buckets (VNG vStorage).

  python -m maintenance.s3_lifecycle                    # print current and planned rules (default)
  python -m maintenance.s3_lifecycle --execute          # apply, then read back and verify

put_bucket_lifecycle_configuration replaces ALL rules of a bucket, so this refuses to touch a
bucket holding any rule it did not create (ID not starting with `leo-maintenance-`).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from botocore.exceptions import ClientError

ID_PREFIX = "leo-maintenance-"
# Constants on purpose: an empty prefix would expire the whole bucket.
LOG_PREFIX = "dagster-compute-logs/"
ARCHIVE_PREFIX = "personas/"
ARCHIVE_AFTER_DAYS = 30
MIN_LOG_RETENTION_DAYS = 7


def make_client(prefix=""):
    """`prefix`: e.g. "BACKUP_", to read BACKUP_S3_* with the S3_* settings as fallback."""
    import boto3
    from botocore.config import Config

    def env(name, default=None):
        return os.environ.get(prefix + name) or os.environ.get(name, default)

    kwargs = {
        "region_name": env("S3_REGION", "us-east-1"),
        "verify": os.environ.get("S3_VERIFY_SSL", "true").lower() != "false",
        "config": Config(
            s3={
                "addressing_style": "path"
                if os.environ.get("S3_FORCE_PATH_STYLE", "false").lower() == "true"
                else "auto"
            }
        ),
    }
    for env_name, argument in (
        ("S3_ENDPOINT_URL", "endpoint_url"),
        ("S3_ACCESS_KEY_ID", "aws_access_key_id"),
        ("S3_SECRET_ACCESS_KEY", "aws_secret_access_key"),
    ):
        if env(env_name):
            kwargs[argument] = env(env_name)
    return boto3.client("s3", **kwargs)


def current_rules(client, bucket):
    """The bucket's rules, [] if it has none, None if the bucket does not exist."""
    try:
        return client.get_bucket_lifecycle_configuration(Bucket=bucket).get("Rules", [])
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code == "NoSuchLifecycleConfiguration":
            return []
        if code == "NoSuchBucket":
            return None
        raise


def rule(name, prefix, **action):
    return {"ID": ID_PREFIX + name, "Status": "Enabled", "Filter": {"Prefix": prefix}, **action}


def meaningful(rules):
    """The fields that decide what a rule does, ignoring defaults a server may add."""
    return sorted(
        (
            r.get("ID", ""),
            r.get("Status"),
            # Some S3-compatible servers answer with the legacy top-level Prefix.
            r.get("Filter", {}).get("Prefix", r.get("Prefix")),
            sorted(set(r.get("Filter", {})) - {"Prefix"}),
            r.get("Expiration", {}).get("Days"),
            [(t.get("Days"), t.get("StorageClass")) for t in r.get("Transitions", [])],
        )
        for r in rules
    )


def run(client, log_retention_days=90, execute=False):
    if log_retention_days < MIN_LOG_RETENTION_DAYS:
        sys.exit(f"refusing log-retention-days < {MIN_LOG_RETENTION_DAYS}")
    main_bucket = os.environ.get("MINIO_BUCKET")
    if not main_bucket:
        sys.exit("MINIO_BUCKET is not set")
    archive_bucket = os.environ.get("PERSONA_ARCHIVE_BUCKET") or f"{main_bucket}-archive"
    storage_class = os.environ.get("ARCHIVE_STORAGE_CLASS")

    current = {main_bucket: current_rules(client, main_bucket)}
    if current[main_bucket] is None:
        sys.exit(f"bucket {main_bucket} does not exist")
    planned = {
        main_bucket: [
            rule("expire-dagster-logs", LOG_PREFIX, Expiration={"Days": log_retention_days})
        ]
    }
    skipped = []
    if not storage_class:
        skipped.append("archive rule skipped: ARCHIVE_STORAGE_CLASS is not set")
    else:
        existing = current_rules(client, archive_bucket)
        if existing is None:
            skipped.append(f"archive rule skipped: bucket {archive_bucket} does not exist")
        else:
            current[archive_bucket] = existing
            planned.setdefault(archive_bucket, []).append(
                rule(
                    "archive-personas",
                    ARCHIVE_PREFIX,
                    Transitions=[{"Days": ARCHIVE_AFTER_DAYS, "StorageClass": storage_class}],
                )
            )

    print(json.dumps({"current": current, "planned": planned, "skipped": skipped},
                     indent=2, default=str))

    # Check every bucket before writing to any.
    for bucket, rules in current.items():
        foreign = [r.get("ID", "<no id>") for r in rules if not r.get("ID", "").startswith(ID_PREFIX)]
        if foreign:
            sys.exit(f"bucket {bucket} has rules not managed here: {foreign}; nothing changed")
    if not execute:
        print("dry-run only; pass --execute to apply")
        return
    for bucket, rules in planned.items():
        client.put_bucket_lifecycle_configuration(
            Bucket=bucket, LifecycleConfiguration={"Rules": rules}
        )
        stored = current_rules(client, bucket) or []
        if meaningful(stored) != meaningful(rules):
            sys.exit(f"bucket {bucket}: rules read back do not match what was sent: "
                     f"{json.dumps(stored, default=str)}")
        print(f"{bucket}: applied and verified")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--log-retention-days", type=int,
                   default=os.environ.get("S3_LOG_RETENTION_DAYS") or "90")
    p.add_argument("--execute", action="store_true", help="apply the rules (default is dry-run)")
    args = p.parse_args(argv)
    run(make_client(), args.log_retention_days, args.execute)


if __name__ == "__main__":
    main()
