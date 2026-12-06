# Pending items

Last updated: 2026-12-06. Times are Bangkok time.

## Optional

- **2. Remaining Mac clean-up.** `~/hermes-backup-migrate-20261013.zip` has
  been deleted. Optionally remove the Mac's `~/.hermes` and its Hermes sandbox
  images (`nousresearch/hermes-sandbox:desktop`, `hermes-lakehouse-sandbox`,
  about 4.7 GB).
- **3. Off-server backups.** Daily backups stay on the server in
  `~/hermes-backups`. A copy elsewhere (NAS, cloud storage) needs a
  destination.

## Possible later

- **6. Chat with Hermes on LINE.** Needs its own LINE channel; today the
  shared channel's webhook goes to the OpenClaw demo. It would also need a
  public HTTPS URL for the webhook again (a tunnel) and `LINE_PUBLIC_URL`.

## Done on 2026-12-06

- Removed Databricks completely and replaced it with a 100% GCP-native FinOps
  & Storage Hygiene suite on project `moukda-lakehouse`: Dataproc Clusters,
  Dataproc Serverless Spark batches, Compute Engine VMs, BigQuery table
  metadata, and Cloud Storage bucket lifecycle checks.
- Granted read-only IAM roles (`roles/bigquery.metadataViewer`,
  `roles/storage.bucketViewer`, `roles/compute.viewer`, alongside existing
  `roles/dataproc.viewer`) to `hermes-finops-auditor@moukda-lakehouse`.
- Upgraded the dashboard (`finops/web.py`) with checked BigQuery tables, GCS
  buckets, and GCP Compute / Serverless Spark inventory views + health badges.
- Switched `finops.praponb.com` to live GCP `Production-Lakehouse` data on
  `127.0.0.1:8650`, removed `hermes-finops-demo` and `~/hermes-demo`, and
  removed unused Databricks secrets/CLI from the server.
- Verified weekday scheduled runs (`27f143f1b1ae`, item 8).
- Deleted `~/hermes-backup-migrate-20261013.zip` on the Mac (item 2).
- Upgraded `cloudflared` tunnel image to `2026.11.2` (PR #12, 2026-12-02).

## Done on 2026-10-22

- gcloud on the Mac uses moukda77770919@gmail.com (CLI login, Application
  Default Credentials and the VS Code extension all verified); the
  prapon@gmail.com login is no longer needed.
- Removed the unused `hermes-line` tunnel, its `hermes-line.praponb.com` DNS
  record and its token; `LINE_PUBLIC_URL` commented out in the Hermes `.env`.
- FinOps dashboard at https://finops.praponb.com (PR #5), behind
  Cloudflare Access app `finops` (prapon@gmail.com only).

## Done on 2026-10-13

- Hermes and the auditor moved to Docker on `192.168.1.49`.
- Server hardening: log caps, daily backups, local-only webhook, build cache
  pruned, reboot test passed.
