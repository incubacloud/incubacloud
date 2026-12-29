# Create your first project

A project groups everything that belongs to one customer or one product:
its instances, its repositories, its environments. Every Odoo deployment in
IncubaCloud lives under a project.

!!! info "Why projects?"
    A project keeps together what belongs to one customer, and its environments
    (staging and production). It also sets which team members can see what.

## 1. Open the dashboard

From `/cloud`, click **New Project** at the top right. A side panel slides in
with the project form.

## 2. Fill in the basics

- **Name** — your customer's name or the product name. Shows up in lists and breadcrumbs.
- **Description** (optional) — a short note for your team.

## 3. Connect a Git repository (optional, recommended)

If your code is already on GitHub, on **Projects** press **Import from GitHub**
instead of **New Project**, and paste the repository's URL. The panel reads the
project's layout and creates the project with its repositories and its production
instance:

- `.copier-answers.yml` → **doodba** layout. We pick up the answers (Odoo version, Postgres version, repos, addons) and fill defaults for you.
- `.gitmodules` → **Odoo.sh** layout. We register the modules so your custom code is available at deploy time.

**New Project** reads no layout: add your repositories by hand in its
**Repositories** tab. If you don't have a repo yet, skip this step: you can add
it later in the same tab, in the project's **Settings**.

!!! warning "Private repositories"
    For private GitHub repos, install the platform's **GitHub App**
    (`Settings → GitHub`) — it grants repository access without sharing
    credentials — or store a personal access token in `Settings → GitHub`.
    A URL with a token inside it
    (`https://<token>@github.com/your-org/your-repo.git`) is refused:
    credentials never travel in the URL.

## 4. Pick a backup destination

**Backup destination** applies to every production instance of the project,
unless an instance sets its own. A production instance cannot be deployed
without a destination: choose one here, on the instance, or for every
production instance in **Settings → General → Default backup destination**.
See [Set up backups](../backups/index.md) for the full walkthrough, and
[Before you create the first instance](../instances/index.md) for what the
first deploy needs.

## 5. Save

You land on the project detail page. The sidebar lists environments (none yet)
and a button invites you to deploy the first instance.

[:octicons-arrow-right-24: Next: deploy your first instance](first-deploy.md)

## Environments

Each project supports:

- **One production instance.** The customer-facing one. Deploys here go through
  the safe-rebuild flow (boot test before swap).
- **Many staging instances.** For test copies. They share configuration with production
  but use independent databases. Their deploys go through the same boot test.

You can clone production data to a staging instance at any time
(see [Backups → Restore](../backups/restore.md)).

## Verify it worked

- [x] The new project shows up in your `/cloud` dashboard list.
- [x] Opening it shows the sidebar and a `Deploy instance` CTA.
- [x] If you imported a repo, the project lists its repositories and its production instance.

## Troubleshooting

??? note "Repo connection says \"unable to authenticate\""
    Verify the URL works from your terminal first:
    `git clone <your-url> /tmp/test-clone`. If that succeeds, double-check the
    GitHub App installation covers this repository (or that the token is active).

??? note "Layout not detected"
    We look for `.copier-answers.yml` and `.gitmodules` in the repo root.
    If neither is present, we treat the repo as a generic codebase — you can
    still deploy, you just lose the auto-fill of versions and module list.
