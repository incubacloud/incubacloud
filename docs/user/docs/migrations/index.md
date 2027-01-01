# Migrations

Move an existing Odoo into IncubaCloud without rebuilding from scratch.
Every move follows the same plan: bring the project, bring the data, try it
while the old Odoo keeps working, and switch over at a quiet moment.

## Pick your starting point

- :material-source-branch:{ .lg .middle } **Coming from Odoo.sh** — your project lives in a Git repo on Odoo.sh
  and you can download backups from the dashboard.
  [:octicons-arrow-right-24: Walkthrough](from-odoosh.md)

- :material-server-network:{ .lg .middle } **Coming from another host** — your own server, a hosting
  provider, Docker or a package install: what to check first, the three ways
  to bring the project, the data, a test, and the switch.
  [:octicons-arrow-right-24: Walkthrough](from-another-host.md)

- :material-server:{ .lg .middle } **Importing an instance already running on a VPS** — doodba already deployed
  on a host you can SSH into, and you want to bring it under IncubaCloud's
  management without redeploying.
  Use **Host detail → Import Instance** in the SPA. We read `.copier-answers.yml`,
  `repos.yaml`, `addons.yaml`, `.env` and the docker-compose file directly.

- :material-database-arrow-up:{ .lg .middle } **Importing a project from Git** — your custom code is in a Git repo
  (doodba layout via `.copier-answers.yml` or Odoo.sh layout via `.gitmodules`)
  and you'll restore data later via the Backups → Restore flow.
  On **Projects**, press **Import from GitHub** and paste the repo URL.

## What we cannot do (yet)

- **Live sync** — we don't replicate continuously from a running instance.
- **Detection from a `*.odoo.sh` URL** — you must paste the Git URL of the repo,
  not the Odoo.sh dashboard URL.
- **Cutover with zero downtime** — the instance is usually unavailable for a
  few minutes during the database restore; a large database takes longer.
- **Automatic neutralization of databases restored on production** — a
  database restored on a production keeps its original cron jobs, mail
  servers, and admin users (on a staging it is always neutralized). To
  neutralize one there, download the
  [neutralized backup](../backups/restore.md) instead and import that.

## See also

- [Backups → Restore](../backups/restore.md) — the second half of any data migration.
- [Hosts → Connect](../hosts/connect.md) — needed if your data lives on a VPS we
  don't manage yet.
