# Storage Phase 2: Tester Plan

Branch under test: `ops/storage-backup-and-cleanup`. The setup and run steps are in
the [Storage Maintenance Guide](storage-maintenance.md).

## Rules for the tester

- The tester did not write this code. The job is to break it, not to confirm it.
- The tester changes no product code. It reports; fixes go back to the main session.
- Stage A uses only throwaway containers and test data. No UAT access.
- Stage B starts only after the owner deploys. Every step marked **[approve]**
  needs the owner's yes at that moment.
- Never write keys, tenant IDs, customer data or real addresses in a report.
- "Not tested" is a valid result. A guess is not.

Each result is **pass**, **fail** or **not tested**, with the command and its output.

| Severity | Meaning | Effect |
| --- | --- | --- |
| Blocker | Wrong data deleted, data lost, growth not stopped, a secret shown | No merge |
| Major | A job or alert does not work, or fails without anyone knowing | Fix before merge |
| Minor | Unclear message, wrong text in the guide | Can wait |

## Stage A: local, before the merge

Setup: Postgres **15** (the UAT version) with the real schema, tables owned by a
user that cannot bypass row security, MinIO, Redis, and two tenants.

### A1. Loop fix

| # | Test | Pass when |
| --- | --- | --- |
| 1 | Run analytics 3 times on the same files | Runs 2 and 3 read no file and change no profile |
| 2 | Add a file with a lower name to the previous hour | It is processed exactly once |
| 3 | Stop a run after the database commit but before the checkpoint | The next run processes that file again, and event totals are right |
| 4 | Clear Redis between two runs | Record what is processed or counted again |
| 5 | Leave a source idle for 25 hours, then 3 days, then send events | Only the new events are counted |
| 6 | Run analytics, identity resolution and persona saving twice in a row on the same files | The second pass adds 0 persona versions |

### A2. Persona saving

| # | Test | Pass when |
| --- | --- | --- |
| 7 | Change each compared value, one at a time | Each real change saves exactly one new version |
| 8 | Raise a score by 0.1 a day for 10 days | A new version is saved once the total change reaches 0.5 |
| 9 | Remove or change `current_persona_id` | The next run repairs it |
| 10 | Edit a profile in the app | The saved persona and the API answer are correct |

### A3. Archive and delete

| # | Test | Pass when |
| --- | --- | --- |
| 11 | Two tenants, only one with old versions | The other tenant loses nothing |
| 12 | Kill the job during upload, during the check and during the delete | No version is missing from both the database and S3 |
| 13 | Return a cut-off, empty or wrong file from S3 | The job fails and that batch is not deleted |
| 14 | S3 refuses the upload, or the bucket cannot be created | The job fails and nothing is deleted |
| 15 | Make an old version current while the archive runs | Before its batch is selected: the version is kept. After: the change is refused, no profile points at a missing version, and the version is in the archive |
| 16 | Run the archive and persona saving at the same time | No deadlock and no failed profile |
| 17 | Archive, then restore one batch with the exact `psql` steps in the guide | All four tables match the original rows |
| 18 | Archive 200,000 versions | Memory stays stable. Record rows per minute |

### A4. Clean-up, S3 rules and database upgrade

| # | Test | Pass when |
| --- | --- | --- |
| 19 | Clean up runs of every status, in mixed order | Only finished runs older than the limit are deleted |
| 20 | Clean up a database created by a real Dagster 1.13.26 | The Dagster UI still opens and new runs work |
| 21 | Apply the S3 rule on a bucket with someone else's rule | It stops and changes nothing |
| 22 | Apply the S3 rule | It covers only `dagster-compute-logs/` |
| 23 | Upgrade from the `main` schema, twice | No error, and matched profile counts stay correct |
| 24 | Insert, change and delete active personas after the upgrade | Matched profile counts are still correct |

### A5. Alerts, schedules and deploy

| # | Test | Pass when |
| --- | --- | --- |
| 25 | Break Telegram only, then email only, then both | One failing does not stop the other. Both failing fails the job |
| 26 | Search all logs and errors for the test bot token and passwords | Nothing found |
| 27 | Fail each watched job in a running local Dagster, with the sensor on | Exactly one alert per failed run |
| 28 | Start a fresh local Dagster | All new schedules and the sensor are off |
| 29 | Launch the archive job by hand with no config | Dry run only |
| 30 | Start the storage check while the archive runs | The check does not wait for the archive |
| 31 | Build the settings files with values set, empty and missing | Correct files, and secrets only in the secret file |
| 32 | Run the new tests against the old code | The tests for the loop fix and persona saving fail there |
| 33 | Follow the guide word for word | No missing or wrong step |

### A6. Backup

| # | Test | Pass when |
| --- | --- | --- |
| 34 | Back up two tenants, then restore with the exact steps in the guide | Every table has the same rows, and policies, triggers and foreign keys are all there |
| 35 | Write to the database while the backup runs | The restored data shows one moment, with no broken foreign keys |
| 36 | Add a table with row security but no tenant policy | The backup fails and names the table |
| 37 | Kill the job during a dump, an upload and the clean-up of old backups | No `manifest.json` for the broken backup, and earlier backups still restore |
| 38 | Make one S3 file unreadable, then cut off a stored dump | Both are noticed. Nothing old is deleted |
| 39 | Change and delete source files between two backups | Changed files are copied again, the old version can be read back, deleted files stay in the backup |
| 40 | Make backups look 15 days and 40 days old | Only old ones are deleted, and the newest 3 complete ones always stay |
| 41 | Run the archive for real with no backup, an old one and a new one | It runs only with a backup newer than 26 hours |
| 42 | Set another endpoint without its own keys | It refuses to start, and the main keys are not sent |

**Stage A is done when** there are no blockers or majors left, and every failed
test has been fixed and run again.

## Stage B: on UAT, after the merge

1. **[approve]** Take a database snapshot in the VNG console, **before** merging.
2. Write down the starting numbers with read-only queries: table sizes, persona
   versions, Dagster runs, S3 size and event totals.
3. **[approve]** Merge. This deploys UAT and runs the database upgrade.
4. Check that all Dagster locations load and that the first analytics, identity
   resolution and persona runs succeed.
5. **[approve]** Run `alert_test_job`. Someone confirms that both the email and
   the Telegram message arrived.
6. Watch growth for 2 days (see below).
7. **[approve]** Dry-run the backup, then run it for real. Record its size, its
   time (the limit is 3 hours) and app response times. Restore it into a separate
   database and compare row counts. Do not continue until this works.
8. **[approve]** Dry-run the archive, then the small trial from the guide.
   Restore one trial file into a separate database and compare it.
9. **[approve]** Clear the backlog. Record rows per minute, disk load and app
   response times. Stop if the app gets slow or the disk passes 80%.
10. **[approve]** Run `VACUUM FULL` in a quiet period, after checking free space.
11. **[approve]** Dry-run, then apply the S3 rule. Check it in the VNG console.
    Check after 2 days that only old Dagster logs are gone.
12. **[approve]** Switch on the schedules and the failure sensor.
13. Check every job each morning for 3 days.

### Growth check (step 6)

| Measure | Early December | Pass when |
| --- | --- | --- |
| Two largest persona tables | about 194 MB a day | below 20 MB a day |
| Dagster job logs in S3 | about 126 MB a day | below 30 MB a day |
| Profiles repeated between two runs | nearly all | only profiles with new events |

This counts only if tracking events arrived **and** identity resolution
succeeded during those 2 days. If not, the result is **not tested**.

### Stop and go back

| Problem | Action |
| --- | --- |
| Wrong rows deleted | Switch off the archive schedule. Restore from the S3 archive, or from the backup or snapshot if a file is missing |
| Jobs fail after the deploy | Deploy the previous version. The database upgrade can stay |
| The app is slow during clean-up | Stop the run. Finished batches are safe, and the next run continues |

**Stage B is done when** growth passes, the backlog is clear, both restores worked
(the backup and the persona archive),
both alert channels work, and all scheduled jobs succeeded 3 days in a row.

## Final report

- One table with every test number, its result and its evidence.
- Problems found, by severity, with steps to repeat them.
- What was not tested, and why.
- One clear answer: ready, ready with conditions, or not ready.

## Not covered

A backup in another region (the owner chose the same region for now), the consent
fixes (separate branch), and correcting old event totals.
