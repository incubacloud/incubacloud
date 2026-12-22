# Migrate from Odoo.sh

Two steps: import the project from your Git repo, then restore the database
from the backup ZIP you download from Odoo.sh. A test while Odoo.sh keeps
working, and the switch, follow the same plan as
[Migrate from another host](from-another-host.md).

!!! info "Honest expectation"
    A full Odoo.sh migration is two steps, not one click.
    We don't do live sync. We don't promise zero downtime during cutover.
    Restore time depends on dump size — budget 10–30 minutes for a typical
    customer database.

## Prerequisites

- Your project's Git URL (find it on the Odoo.sh dashboard).
- A backup ZIP from Odoo.sh.
- An IncubaCloud account — for production use a paid plan (on Free your control
  plane sleeps when idle and gets no automatic backups).
- A host (yours or hired).
- A [backup destination](../backups/index.md#backup-destinations): a
  production instance is not deployed without one, and the panel takes a
  backup there before each restore.

## Step 1 — import the project from Git

1. On the Odoo.sh dashboard, copy your project's GitHub URL. The plain HTTPS
   form (`https://github.com/<owner>/<repo>`) and the SSH form
   (`git@github.com:<owner>/<repo>.git`) both work.
2. In IncubaCloud, on **Projects**, click **Import from GitHub**. Paste the URL
   and pick the branch.
3. We detect the Odoo.sh layout from `.gitmodules` and rebuild the project from
   it: the main repository, with each of its folders that holds modules, and
   each submodule at the commit your repository records. Without
   `.gitmodules`, the project is imported without submodules. The Odoo version
   is the branch's name when it is a series (`17.0`), and otherwise the series
   in the `version` of the main repository's own modules (`17.0.1.0.0`). Each
   repository's `requirements.txt` is read too.
4. Click **Import**. The project shows up with the detected branches and
   version pre-filled, and with a production instance. Versions 8.0 to 20.0
   are recognized. A repository whose version cannot be read, or on a version
   the panel does not offer, is refused before anything is created, and the
   message says how to name it.

!!! warning "Private repos need credentials"
    Connect the platform's GitHub App, or store a personal access token, in
    **Settings → GitHub** before importing. A URL with a token inside it
    (`https://<token>@github.com/...`) is refused: credentials never travel in
    the URL. There are no deploy keys; access goes through the App or the token,
    and it has to reach every submodule repository, not only the main one.

!!! note "Odoo Enterprise"
    The import does not bring Enterprise: add it by hand, as one more
    repository of the project. Odoo partners read `odoo/enterprise` with the
    personal access token of a GitHub user registered in their Odoo partner
    portal (the App cannot read it). Without partner access, download the code
    with your subscription from odoo.com and keep its modules in a private
    repository of your own. Either way it needs your own Odoo Enterprise
    subscription ("On-premise"). See [Projects](../projects/index.md).

## Step 2 — restore the database

1. Download a backup from Odoo.sh. In the production branch's **Backups**
   tab, first request a backup. Once it is ready, download it as an exact
   copy, not a neutralized one, with its filestore. The format is the standard
   Odoo dump (`dump.sql + filestore/`).
2. In IncubaCloud, [deploy](../getting-started/first-deploy.md) the production
   instance the import created. If the instance has no host, choose one before
   deploying. It comes up with an empty database: you're about to overwrite it.
3. Open the instance → **Restore Database**.
4. Send the ZIP in one of three ways: through your browser (up to 2 GB),
   through SSH, with a temporary upload key the panel gives you and an
   `rsync` command to paste, or from a link your server downloads itself
   (see the [restore docs](../backups/restore.md#restore-from-an-external-zip)).
5. The restore job runs and replaces the empty database with your real one.

!!! warning "Restored DB is not neutralized"
    Your restored database keeps the original scheduled actions, mail servers
    and admin users. While Odoo.sh runs, both Odoos would send the same mail to
    your customers and fetch the same mailboxes. Right after the test restore,
    as soon as the restore job ends, with the developer mode on, under
    **Settings → Technical**, archive the **Automation → Scheduled Actions**,
    and the **Email → Outgoing Mail Servers** and **Email → Incoming Mail
    Servers**. Then, to try it without writing to anyone, test in a staging:
    **Clone to Staging** gives you a neutralized copy whose mail stays in the
    panel, in its **Mails** tab ([why](../instances/index.md#email-on-staging)),
    and restoring the ZIP into a staging gives you a neutralized copy too.
    The restore at the switch turns them back on.

## Step 3 — check mail and the base URL

- **Outgoing mail.** For Odoo to send mail, set an outgoing mail server on the
  instance, under **Email**: your provider's SMTP or one of your own
  ([Mail that leaves Odoo](../getting-started/zero-to-odoo.md#7-mail-that-leaves-odoo)).
  Archive any outgoing mail server that came in the backup: it is used before
  the instance's.
- **`web.base.url`**, under **Settings → Technical → System Parameters**, is
  the address Odoo writes into emails, portal links and reports. A
  **restore** and a **rebuild** write the instance's own domain into it, even
  when `web.base.url.freeze` came in the backup: the freeze only stops Odoo
  from rewriting it when an administrator signs in.

!!! note "Your own mail server"
    If you run your own mail server, SPF and DKIM records on your domain help
    your mail avoid spam folders.

## Step 4 — cut over

1. **Try it first** on the address the panel gave the instance, while Odoo.sh
   keeps working: the last invoices, your own modules' screens, a report.
2. **The day before**, lower the TTL of your domain's DNS record, if your DNS
   lets you, to a few minutes.
3. **Stop work on Odoo.sh**, take a fresh backup there and restore it on the
   instance, as in step 2. This time leave the scheduled actions and the mail
   servers on.
4. **Add the name** to the instance's **Networking → Domains**
   ([how](../getting-started/zero-to-odoo.md#6-your-own-domain)), and in your
   DNS **replace the CNAME that points to Odoo.sh with an A record** to your
   server:

    ```text
    A    app.example.com    →    <new host IP>
    ```

5. **Rebuild** the instance for its certificate, sign in, and send a test
   mail.

Your Odoo.sh project can stay until you're confident; then cancel it.

## Verify it worked

- [x] You can log in to the restored instance with the original admin credentials.
- [x] The data matches what you had on Odoo.sh at the time of the dump.
- [x] Your custom modules from the imported repo are installed and visible.
- [x] DNS resolves to the IncubaCloud instance with HTTPS.
- [x] A test mail arrived.

## Troubleshooting

??? note "Submodules missing after the import"
    The panel reads the submodules from `.gitmodules`. Without it in the branch
    you import, the project is imported without submodules. Older Odoo.sh
    projects sometimes lack it in the default branch: import the branch that
    has it.

??? note "Restore is slow"
    Most of the time is spent unzipping the filestore. Large filestores
    (10+ GB) can take an hour. Time your test restore: the one at the switch
    takes as long. Do the switch during a maintenance window.

??? note "Custom modules from Odoo.sh not loading"
    Odoo.sh sometimes pulls modules through submodules from private
    repositories. Check that the GitHub App is installed on every submodule
    repository, or that the personal access token in **Settings → GitHub** can
    read them all, not only the main one.

??? note "I want to keep both running for a few days"
    Don't change DNS yet. Test the IncubaCloud instance on the address the
    panel gave it, with its scheduled actions and mail servers archived. When
    confident, do step 4.

## See also

- [Migrations overview](index.md)
- [Migrate from another host](from-another-host.md)
- [Backups → Restore](../backups/restore.md)
- [Deploy your first instance](../getting-started/first-deploy.md)
