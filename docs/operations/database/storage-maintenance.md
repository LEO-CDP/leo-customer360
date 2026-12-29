# Storage Maintenance Guide

This guide is for the operator. It explains the jobs that back up the data and
keep the database and S3 storage small. The code is in
[`customer360-backend/maintenance/`](../../../customer360-backend/maintenance/dagster_defs.py).
The jobs are in the Dagster code location `maintenance`.

> **Important:** all schedules and the failure sensor start **switched off**.
> Until you switch them on, only the older GitHub workflow **DB maintenance
> (Dagster logs)** cleans the Dagster database, daily at about 02:00 (UAT only).
> Nothing backs up the data or archives old persona versions. Do the
> [first-time setup](#first-time-setup) soon after the deploy.

## What Each Job Does

Times are Vietnam time (`Asia/Ho_Chi_Minh`).

| Job | When it runs | What it deletes | What it never deletes |
| --- | --- | --- | --- |
| `dagster_cleanup_job` | `dagster_cleanup_schedule`, daily 01:30 | In the Dagster database: event logs and schedule ticks older than 14 days. Finished runs (success, failure, canceled) older than 30 days. Then runs a plain `VACUUM`. | Unfinished runs. Anything in the application database. S3 files. |
| `s3_db_backup_job` | `s3_db_backup_schedule`, daily 00:30 | Only old backups, after a new one is complete: database backups older than 14 days (the newest 3 complete ones always stay), and replaced file copies older than 14 days. | Anything outside `db/`, `s3/` and `s3-index/` in the backup bucket. The current copy of a file, even when the source file is deleted. |
| `persona_archive_job` | `persona_archive_schedule`, daily 05:00 | Persona versions older than 30 days, with their features, score details and history. It first saves them to S3 and checks the row counts. | Active personas. A profile's current persona. Versions with no `computed_at` date. Anything it could not save and check. It does not run for real without a backup from the last 26 hours. |
| `storage_check_job` | `storage_check_schedule`, every 6 hours | Nothing. It checks database size, S3 size, daily growth and job freshness. It writes a small snapshot under `metrics/storage/` in the main bucket. | Everything. The snapshots are not cleaned up. |
| `s3_lifecycle_job` | Manual only | It sets a bucket rule. S3 then deletes `dagster-compute-logs/` objects older than 90 days (`S3_LOG_RETENTION_DAYS`). Optional second rule: moves `personas/` in the archive bucket to a cheaper class after 30 days. | Other folders. Archived personas. It changes nothing if a bucket already has rules made by someone else. |
| `alert_test_job` | Manual only | Nothing. It sends one test alert. | Everything. |

`maintenance_failure_sensor` is not a job. It sends an alert when one of the
other jobs fails. It does not watch `alert_test_job`.

### What the backup holds

The backup bucket is `<MINIO_BUCKET>-backup`. Versioning is switched on.

- `db/<UTC time>/<database>/`: the databases `customer360` and `db_keycloak`.
  `db_keycloak` is one file, `full.dump`. `customer360` has `main.dump` and one
  `tenant-<id>.dump` for each tenant (the rows of the tables with row security).
  All files of one database show the same moment. Each file is read back and
  checked.
- `db/<UTC time>/manifest.json`: written last. **A folder without it is not
  complete. Do not restore from it.**
- `s3/<bucket>/<key>`: a copy of the S3 files. Only new and changed files are
  copied.
- `s3-index/<bucket>.json`: which version of each file was copied. If it is
  deleted or damaged, the next backup copies every file again.

Not copied: the persona archive bucket, buckets with `tfstate` in the name,
buckets with a name ending in `-backup`, and
the folders `dagster-compute-logs/` and `metrics/` of the main bucket. The
Dagster database is not backed up.

## Settings

GitHub settings are in the repository's Actions secrets and variables (or in the
`uat` / `prod` environment). They reach the Dagster pod only when the `backend`
step is deployed again.

| Name | Default | Where to set it |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | none (no Telegram alerts) | GitHub secret |
| `TELEGRAM_CHAT_ID` | none (no Telegram alerts) | GitHub secret. Several IDs: separate with commas |
| `ALERT_EMAIL_TO` | none (no email alerts) | GitHub variable `DB_ALERT_EMAIL_TO`. Several addresses: separate with commas |
| SMTP settings | none (no email alerts) | `deployments/server/smtp.<env>.env`, plus GitHub secret `BREVO_SMTP_PASSWORD`. With no such file for an environment, only Telegram works there |
| `BACKUP_S3_BUCKET` | `<MINIO_BUCKET>-backup` | GitHub variable. Must not be a bucket that holds data |
| `BACKUP_S3_ENDPOINT_URL`, `BACKUP_S3_REGION` | the main S3 settings | GitHub variables. See [Change the backup region](#change-the-backup-region) |
| `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY` | the main S3 keys | GitHub secrets. Both are required when the endpoint is set |
| `BACKUP_DATABASES` | `<DB_NAME>,db_keycloak` | Not passed by the deploy script |
| `DB_VOLUME_GB` | `30` | GitHub variable. Change it after you resize the database volume |
| `DB_LOG_RETENTION_DAYS` | `14` | GitHub variable |
| `DB_RUN_RETENTION_DAYS` | `30` | GitHub variable. Must not be less than `DB_LOG_RETENTION_DAYS` |
| `S3_LOG_RETENTION_DAYS` | `90` | GitHub variable, 7 or more. After a change, run `s3_lifecycle_job` with `execute: true` to update the bucket rule |
| `ARCHIVE_STORAGE_CLASS` | none (archives are not moved) | GitHub variable. Use a class name that VNG vStorage supports |
| `BACKUP_RETENTION_DAYS` | `14` | GitHub variable, 7 or more. The newest 3 complete backups always stay |
| `PERSONA_RETENTION_DAYS` | `30` | GitHub variable, 1 or more. Older persona versions are archived to S3, then deleted. `retention_days` in a manual launch overrides it |
| `STORAGE_GROWTH_ALERT_MB_PER_DAY` | `200` | GitHub variable |
| `PERSONA_ARCHIVE_BUCKET` | `<MINIO_BUCKET>-archive` | Not passed by the deploy script. The default needs no setting. The bucket is created on the first real archive run |
| `DAGSTER_MAX_RUNTIME_SECONDS` | `10800` (3 hours) | Not passed by the deploy script. A longer run is stopped and fails |

## First-Time Setup

Do the steps in this order.

**Merging to `main` deploys UAT automatically, and that deploy also runs the
database upgrade.** The next nightly GitHub cleanup then also deletes finished
Dagster runs older than 30 days. So do step 1 before you merge.

1. **Take a manual database snapshot in the VNG console. This is required.**
   The backup job does not exist until you deploy.
2. **Run the database upgrade SQL.** The script is
   `deployments/postgres/run-sql.sh <uat|prod>`. The CD step `db-schema` runs
   it. It applies `customer360-database/legacy-upgrade.sql`, which changes the
   persona match-count trigger and adds the index `idx_cdp_mp_current_persona`.
   For a local database use `customer360-database/setup-and-upgrade-db.sh`.
3. **Deploy.** Use the CD workflow with the services `db-schema,backend` (or the
   default list).
4. **Run `alert_test_job`.** Check that the message arrives. The run log shows
   `telegram` and `email` as `sent` or `not configured`.
5. **Make the first backup** with `s3_db_backup_job`. First a dry run. It lists
   the databases and counts the files to copy. Then the real run:

   ```yaml
   ops:
     backup_op:
       config:
         execute: true
   ```

   The job must succeed. The first run copies every file, so it takes longest.
6. **Do one test restore** of this backup: see
   [Restore the database](#restore-the-database). Do not continue until it works.
7. **Archive the persona backlog** with `persona_archive_job`. It needs a backup
   from the last 26 hours.
   1. Dry run. It only counts (`eligible`).

      ```yaml
      ops:
        persona_archive_op:
          config:
            execute: false
            retention_days: 7
      ```

   2. Small trial. `batch_size` is the size of one batch, not a total limit.
      So `max_minutes` is also small here, to stop the run after about a minute.

      ```yaml
      ops:
        persona_archive_op:
          config:
            execute: true
            retention_days: 7
            batch_size: 10
            max_minutes: 1
      ```

      Check that the files are in the archive bucket under `personas/`.
   3. The backlog. Keep `max_minutes` at 150 or less.

      ```yaml
      ops:
        persona_archive_op:
          config:
            execute: true
            retention_days: 7
            max_minutes: 150
      ```

      Repeat until nothing is left: the dry run shows `"eligible": 0`.
8. **Give the disk space back with `VACUUM FULL`, in a quiet period.**

   > **Warning:** `VACUUM FULL` locks the four persona tables. Nobody can read
   > or write them until it ends. It also needs free disk space for a copy of
   > each table. Check the free space first.

   ```yaml
   ops:
     persona_archive_op:
       config:
         execute: true
         vacuum_full: true
         retention_days: 7
         max_minutes: 30
   ```

   The 3 hour run limit includes the vacuum. Look in the log for
   `VACUUM warnings`. A warning can mean the database user does not own a table,
   so that table was skipped. Then the table owner must run the `VACUUM FULL`.
9. **Set the S3 rules** with `s3_lifecycle_job`. First the dry run. Read
   `current`, `planned` and `skipped` in the run log.

   ```yaml
   ops:
     s3_lifecycle_op:
       config:
         execute: false
   ```

   Then run it again with `execute: true`.
10. **Switch on** in the Dagster UI:
   - `s3_db_backup_schedule` (without it, `persona_archive_job` stops after 26
     hours)
   - `dagster_cleanup_schedule`
   - `persona_archive_schedule`
   - `storage_check_schedule`
   - `maintenance_failure_sensor`
11. **After a few good days, remove the `schedule:` lines** from
   `.github/workflows/db-maintenance.yml`. Dagster does this work now. Running
   both is harmless.

## Run a Job From the Dagster UI

The Dagster UI has no login. It is on a private network. Open it like this:

```bash
kubectl -n customer360 port-forward svc/dagster 3000:3000
```

Then open `http://localhost:3000`.

1. Open **Jobs**, then the job in the code location `maintenance`.
2. Open **Launchpad**.
3. Paste the run config (below).
4. Click **Launch Run** and watch the run log.

Schedules and the sensor are switched on and off on the **Automation** page.

| Job | Run config |
| --- | --- |
| `dagster_cleanup_job` | None. **A manual run really deletes.** |
| `storage_check_job` | None |
| `alert_test_job` | None |
| `s3_db_backup_job` | Below |
| `persona_archive_job` | Below |
| `s3_lifecycle_job` | Below |

A manual run is a dry run unless you set `execute: true`. The values shown are
the defaults.

```yaml
ops:
  backup_op:
    config:
      execute: false
      retention_days: 14   # 7 or more
```

```yaml
ops:
  persona_archive_op:
    config:
      execute: false
      retention_days: 30
      max_minutes: 120
      batch_size: 5000
      vacuum_full: false   # needs execute: true
```

```yaml
ops:
  s3_lifecycle_op:
    config:
      execute: false
```

For a dry run of the Dagster database cleanup, or a `VACUUM FULL` of the Dagster
tables, use the GitHub workflow **DB maintenance (Dagster logs)**. It is
for UAT only. For a manual run, `dry_run` is ticked by default.

## Restore the database

Restore into a **new, empty** database. Never restore over a live one.

You need `pg_restore` and `psql` version 15 or newer, and access to the backup
bucket. Download one whole `db/<UTC time>/` folder that has a `manifest.json`.
Set `PGHOST`, `PGPORT`, `PGUSER` and `PGPASSWORD` first.

`customer360` (run in the folder `customer360/`, in this order):

```bash
createdb customer360_restore
# As a database admin, if your user may not create extensions:
psql -d customer360_restore -c 'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"; CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS postgis; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS fuzzystrmatch; CREATE EXTENSION IF NOT EXISTS btree_gist;'

pg_restore -d customer360_restore --section=pre-data main.dump
pg_restore -d customer360_restore --section=data     main.dump
for f in tenant-*.dump; do
  pg_restore --exit-on-error -d customer360_restore --data-only "$f"
done
pg_restore --exit-on-error -d customer360_restore --section=post-data main.dump
```

The `post-data` step must be last. It creates the policies, row security,
triggers, foreign keys and indexes.

The first two steps have no `--exit-on-error`, because a user who does not own
the extensions gets errors that do no harm: `must be owner of extension ...` and
`permission denied for table spatial_ref_sys` (PostGIS fills that table itself).
**Any other error means the restore failed.**

`db_keycloak` (and any `full.dump`):

```bash
createdb db_keycloak_restore
pg_restore --exit-on-error -d db_keycloak_restore full.dump
```

- If the database roles of the old server do not exist, add
  `--no-owner --no-privileges`.
- After the restore, compare a few row counts, then point the services to the
  new database.

## Restore one S3 file

Download `s3/<bucket>/<key>` from the backup bucket and upload it to `<bucket>`
as `<key>`. For example, with the AWS CLI:

```bash
aws s3 cp s3://<backup bucket>/s3/<bucket>/<key> ./file --endpoint-url <endpoint>
aws s3 cp ./file s3://<bucket>/<key> --endpoint-url <endpoint>
```

For an older copy of a changed file, list the versions with
`aws s3api list-object-versions --bucket <backup bucket> --prefix s3/<bucket>/<key> --endpoint-url <endpoint>`,
then download it:

```bash
aws s3api get-object --bucket <backup bucket> --key s3/<bucket>/<key> \
  --version-id <id> ./file --endpoint-url <endpoint>
```

Older copies are kept for 14 days after they are replaced.

## Change the backup region

1. Make a key for the other region in the VNG console.
2. Set the GitHub variables `BACKUP_S3_ENDPOINT_URL` and `BACKUP_S3_REGION`, and
   the secrets `BACKUP_S3_ACCESS_KEY_ID` and `BACKUP_S3_SECRET_ACCESS_KEY`. If
   the bucket name is already taken, set `BACKUP_S3_BUCKET` too. End the new name
   with `-backup`: such buckets are never backed up themselves.
3. Deploy the `backend` step.
4. Run `s3_db_backup_job` with `execute: true`. The bucket is created and all
   files are copied again.
5. The old backup bucket stays. Delete it by hand when you no longer need it.

## Bring Archived Persona Versions Back

Each batch is a folder in the archive bucket:

```
personas/tenant_id=<tenant id>/dt=<YYYY-MM-DD>/<batch>/<table>.csv.gz
```

The date is the day it was archived (UTC). There are four files per batch.

First switch off `persona_archive_schedule`. Restored versions are old and not
active, so the next run would archive them again.

Download one batch and unzip the four files. Then use `psql`, one transaction
per batch. Replace `<columns>` with the header line of that file.

```sql
BEGIN;
SELECT set_config('app.tenant_id', '<tenant id>', true);

-- COPY FROM is refused on tables with row-level security, so use a temp table.
CREATE TEMP TABLE r (LIKE customer360.cdp_customer_personas) ON COMMIT DROP;
\copy r (<columns>) FROM 'cdp_customer_personas.csv' WITH (FORMAT csv, HEADER)
INSERT INTO customer360.cdp_customer_personas SELECT * FROM r ON CONFLICT DO NOTHING;

-- These three have no row-level security.
\copy customer360.cdp_persona_features (<columns>) FROM 'cdp_persona_features.csv' WITH (FORMAT csv, HEADER)
\copy customer360.cdp_persona_score_details (<columns>) FROM 'cdp_persona_score_details.csv' WITH (FORMAT csv, HEADER)
\copy customer360.cdp_persona_history (<columns>) FROM 'cdp_persona_history.csv' WITH (FORMAT csv, HEADER)
COMMIT;
```

If `\copy` stops with `unterminated CSV quoted field`, a text value holds a line
with only `\.`, which `psql` 15 reads as the end of the data. The batch is rolled
back and the archived file is fine. Ask a developer to load that batch.

If you set `ARCHIVE_STORAGE_CLASS`, files older than 30 days are in that class.
Check the vStorage rules for reading them.

## What To Do For Each Alert

| Alert says | What to do |
| --- | --- |
| `TEST alert` | Nothing. |
| `databases use ... of the ... GB volume` (warning from 70%, critical from 90%) | Check that the cleanup schedules are on and succeeding. Run `dagster_cleanup_job` and `persona_archive_job`. If still high, `VACUUM FULL` in a quiet period (it needs free space) or resize the volume, then update `DB_VOLUME_GB`. When critical, act the same day. |
| `database grew ... MB/day` or `S3 grew ... MB/day` | Find what is growing: compare the newest two snapshots under `metrics/storage/`. A large import can be normal. |
| `bucket ... cannot be read` | Check that the S3 key may list that bucket. |
| `database size check failed`, `S3 size check failed`, `growth check failed`, `snapshot write failed`, `job freshness check failed` | Open the `storage_check_job` run log. Check the database or S3 connection. |
| `growth not checked: no S3 client or MINIO_BUCKET` | Check the S3 settings of the pod. |
| `s3_db_backup_job: no successful run in the last 26 hours` | No complete backup from the last 26 hours (a dry run does not count). Check the schedule and the last runs, then run it with `execute: true`. |
| `<job>: no successful run in the last 26 hours` | Check that the schedule is on and open the last runs. Check that the Dagster daemon works. |
| `<job> failed` (critical) | Open the run ID in the Dagster UI and read the log. Fix the cause and run again. |

Notes on failed runs:

- `s3_db_backup_job`: no `manifest.json` is written and nothing old is deleted.
  Earlier backups are safe. Fix the cause and run again. `row security without a
  tenant-only policy` means a table has row security that the job cannot back up
  completely.

- `persona_archive_job`: the failed batch is rolled back. Nothing in that batch
  is deleted. Earlier batches are already archived and deleted.
- `dagster_cleanup_job`: `refusing run-retention-days shorter than
  retention-days` means the two retention settings are wrong.
- `s3_lifecycle_job`: `has rules not managed here` means someone else added a
  bucket rule. Nothing was changed. Decide with the owner of that rule.

## Known Limits

- **The backup is in the same region as the source.** If the whole region fails,
  or the S3 key is leaked or used to delete, both copies can be lost. The job
  logs a warning. See [Change the backup region](#change-the-backup-region).
- The backup is once a day. Changes after the last backup can be lost.
- The persona archive bucket is not copied. Archived persona versions exist only
  there.
- If Dagster itself is down, its alerts do not come. Keep the GitHub workflows
  [`db-size-alert.yml`](../../../.github/workflows/db-size-alert.yml) and
  [`health-monitor.yml`](../../../.github/workflows/health-monitor.yml) on.
- A problem that stays is reported again every 6 hours.
- The freshness check covers only `dagster_cleanup_job`,
  `persona_archive_job` and `s3_db_backup_job`. For the first two, a successful
  manual dry run also counts.
