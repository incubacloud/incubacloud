# Restore a backup

Three flavours:

- **Download exact** — full database with original users, crons, mail servers, credentials.
  For forensic recovery.
- **Download neutralized** — same data, but crons turned off, mail servers archived,
  the credentials of the mail servers and the payment providers emptied, and a red
  ribbon on top. Meant for a dev laptop.
- **Restore in place** — replaces the live database of an instance with the chosen backup.
  Used to roll back a bad update.

## Pick the right mode

If you're moving data to development or staging, **download neutralized**.
If you're rolling back production after a broken release, **restore in place**.
If you need a forensic copy with original credentials and crons, **download exact**.

## Download a backup

1. Open the instance and go to **Backups**. You see a chronological list of backups
   available in its backup destination.
2. Pick a backup, click **Download**.
3. Choose **Exact** or **Neutralized**.
4. The job starts and shows a progress bar.
5. When ready, click the download link. You get a standard ZIP
   (`dump.sql + filestore/`), the same on every Odoo version from 8.0 to 20.0 —
   restorable on any Odoo of the same version.

**Neutralized** carries the files too, a production's included.

The link works for two hours; after that, ask for the backup again. A large
backup, or any backup when the panel runs on Odoo.sh, comes straight from the
instance's server under the instance's own domain, when the instance has a
domain with a certificate; without one, the panel keeps the backup if it fits.
Your browser shows its name, size and progress, and you can pause and resume
it. The address the browser goes to works without signing in, for whoever has
it, until the two hours are over: do not share it. **Settings → General →
Backup downloads** chooses where it comes from.

## Restore in place

1. Open the instance and go to **Backups**.
2. Pick the backup you want to restore.
3. Click **Restore**.
4. Type the instance's name to confirm. Before restoring, the panel takes a backup
   of the current state.
5. Wait for the restore to finish. The instance is usually unavailable for a
   few minutes while the database is replaced; a large database takes longer.
   When the job ends in green, you're back online with the older data.

If a backup of the instance is running, the restore stops without touching the
database and the job says so: start it again once the backup ends. If the
backup you picked holds no complete copy of the database, the restore stops
without touching it too: start the instance and restore another date.

The daily backup does not start while a restore runs, whether of one of these
backups, of a ZIP or of a link: it waits, and is taken when the restore ends. If
the restore fails or stops half way, it may be delayed by a few hours. This
applies to each instance from its next deploy or rebuild.

Before Odoo starts, the restored database has its modules updated to the code
the instance runs now, as a rebuild does (unless **Auto-update modules on
rebuild** is off); the job's log names the branches and pinned commits. A
restore does not change the code: to undo a deployment, revert its code first,
or its migration runs again on the restored database. If the update fails, Odoo
stays stopped and the job says which module failed: fix it, dismiss the job's
alert and rebuild the instance.

!!! warning "In-place restore is destructive"
    The current database is replaced by the backup. Anything created or modified after
    that backup's timestamp is lost.

## Restore from an external ZIP

A backup that did not come from here — an export from your previous provider, a
dump a colleague sent you — can be restored the same way. Three routes, and the
right one depends on where the file is and how big it is.

On a staging the restored database is always neutralized, whichever route it
takes: scheduled actions and outgoing mail servers off, and Odoo's test banner
on, so a copy of production never invoices or emails your real customers. On a
production it is restored as the ZIP holds it. If neutralizing a copy fails on a
staging, restoring the same ZIP again fails the same way: download the
neutralized copy at its source, or import it into a production.

Before it stops Odoo, the job reads the whole archive and checks that it can be
loaded: that it is not cut or damaged, and that `dump.sql` is at its top and
holds an Odoo database. If it cannot be loaded, the job ends in red saying why,
and the instance goes on with the database it had. Three more are refused
there: a file of `pg_dump` in its own format (a `.dump`), which has to be
[made into a ZIP](#bring-an-odoo-you-run-elsewhere); a database that comes from
PostgreSQL 18 or later when the instance runs an earlier version; and a backup
that includes commands to create its own database (`pg_dump --create`), because
here IncubaCloud creates it: make it again without that option.

After the load, the job checks that the whole database came in. If anything in
it could not be loaded, the restore fails, none of it is kept, and the job names
what failed. Only what changes nothing in the database is let through: owners
and permissions of users that exist only on the source server, settings of the
load itself, comments, commands that delete something that does not exist, and
what every new database already has.

### From your browser

Open the instance → **Restore Database** → **Through your browser**, and pick the
ZIP. Nothing to install: the file is sent in pieces, so it is not limited by the
size a single request may carry, and a piece that fails is re-sent on its own. A
progress figure tells you where it is.

The ceiling here is disk, not the network: the file waits on the panel's own
storage until it is sent to the host. 2 GB by default; your administrator can
raise it.

### From your computer, without a size limit

For a 20 GB database, or when you would rather not send it through the panel at
all, use **Through SSH**. You do not need an account on the machine and you do
not need to have a key of your own:

1. Click **Give me an upload key**. We generate a key pair, install the public
   half on the host, and show you the private half **once**.
2. Copy the command shown, put your file's name in place of
   `<your-backup.zip>` and run it. It writes the key with private
   permissions, sends your file as `restore.zip`, and removes the key
   afterwards.
3. Click **Check what arrived**. The host reports the name, the size and the
   SHA-256 of the file it actually received — check it is yours.
4. Click **Import**.

The key can only write into one directory on the host, cannot open a shell, and
stops being accepted after twelve hours whether or not anyone remembers to
remove it. The restore removes it as soon as it starts.

!!! note "Windows"
    The command uses `rsync`, which Windows does not ship. On Windows use the
    browser route, or **From a link** below.

### From a link

If the backup already lives somewhere reachable — your previous provider's
download URL, an FTP or SFTP server, a pre-signed link from object storage —
use **From a link** and paste the address. The host downloads it itself, so
nothing passes through your connection or through the panel, and there is no
size limit. `https://`, `sftp://` and `ftp://` are accepted, and a link carrying
a user and password works too; the password is stored encrypted and never shown
again. An `ftp://` link travels unencrypted, its password and the backup
included: use `sftp://` or `https://` if the server offers them.

### Bring an Odoo you run elsewhere

To move the data of an Odoo installed somewhere else — a package install, a
container, another provider — into a **new production instance**:

1. **Check the three things a restore needs.**
    - **The same Odoo series** as the database: a database of another version
      has to be upgraded first.
    - **Every module the database has installed**, available to the instance:
      put the repositories that carry them in the project
      ([which modules a repository brings](../projects/index.md#which-modules-a-repository-brings)).
    - **PostgreSQL** of the source's major version or a newer one, chosen on the
      new-instance form's **Database** section (on an instance saved as a
      draft, its **Database** tab, under **More**).
2. **Make the ZIP** on the source.

    === "With Odoo's database manager"

        Open `/web/database/manager`, **Backup** the database with the format
        **zip** (the other one leaves the filestore out). For small databases:
        the download goes through Odoo's web server.

    === "By hand, on the source server"

        ```bash
        mkdir odoo-export && cd odoo-export
        pg_dump --no-owner --format=plain --dbname=<database> > dump.sql
        cp -r <data_dir>/filestore/<database> filestore
        zip -r ../odoo-export.zip dump.sql filestore
        ```

        `<data_dir>` is the `data_dir` of the source's Odoo configuration
        (`~/.local/share/Odoo` of the user Odoo runs as, when unset). Run
        `pg_dump` with the client of the source server's PostgreSQL.

    === "From a .dump of pg_dump"

        ```bash
        mkdir odoo-export && cd odoo-export
        pg_restore --no-owner --file=dump.sql <your-backup.dump>
        cp -r <data_dir>/filestore/<database> filestore
        zip -r ../odoo-export.zip dump.sql filestore
        ```

        Run `pg_restore` from the PostgreSQL version that made the file, or a
        newer one. A `.dump` holds no attachments: without the `filestore`
        folder of the source's Odoo, the instance is left without images or
        documents.

    In every case, `unzip -l` shows `dump.sql` and `filestore/…` at the top of
    the archive, not inside another folder.

3. **Create the instance**: a production instance in a project with those
   repositories and a [backup destination](index.md#backup-destinations).
   **Deploy** it: it comes up with an empty database, which the restore
   replaces.
4. **Restore Database**, by one of the three routes above. On a panel or a host
   only your network reaches, use the browser or SSH: a link is fetched from
   the internet only.

The job stops Odoo, replaces the database and the filestore, installs the
panel's sign-in module if it is missing, and starts Odoo again. The archive is
loaded as a **copy**: the database gets a new unique id and a new secret, so it
does not pass for the source database.

!!! warning "Nothing is switched off"
    The data comes back as it was: scheduled actions, outgoing mail servers,
    users. If the source installation still runs, both now send mail and run
    the same scheduled actions. Stop the source first, or switch them off on
    one side.

Before Odoo starts, the modules whose code differs from what the database last
ran are updated to the instance's code, as a rebuild does, unless **Auto-update
modules on rebuild** is off. If that update fails, Odoo stays stopped and the
job names the module: fix it, dismiss the job's alert and rebuild the instance.
Sign in with the users and passwords of the source database.

## If a restore fails

The job says which database the instance was left with:

- **The one it had.** The restore failed before replacing it. If the job says
  Odoo was left stopped, start the instance.
- **None.** The restore failed once the database had been replaced, and Odoo
  is stopped. Restore again: on a production, the job names the backup taken
  before the restore, which holds the database as it was. The backup before
  this new restore says there was nothing to copy, and the restore goes on.
  On a staging, untick **Take a safety backup before restoring** for this new
  restore: there is no database to copy, and the restore does not run when
  that backup fails.
- **It could not be read.** Do not start the instance: restore again. On a
  production, the job names here too the backup taken before the restore.

## Verify it worked

For downloads:

- [x] The ZIP opens and contains `dump.sql` + `filestore/`.

For an Odoo brought from elsewhere:

- [x] The instance opens on your data, attachments and images included.
- [x] **Settings → Technical → Automation → Scheduled Actions** shows the ones
  you expect active, and only those.

For in-place restore:

- [x] The instance is back up.
- [x] The data matches the backup's timestamp.
- [x] The job log ends in green.

## Troubleshooting

??? note "Restore failed: passphrase mismatch"
    The backups in the instance's path were encrypted with a passphrase other
    than the instance's: an import that could not take its server's (the import
    said so), or a panel whose database was restored without its encryption key.
    The passphrase they were made with is the `PASSPHRASE` line of the
    `.docker/backup.env` the server had: an administrator of the panel writes it
    back on the instance from Odoo's shell.

??? note "The restore says the file is a web page"
    The link did not answer with the backup: it has expired, asks to sign in, or
    opens a page with a download button. Get a new link that downloads the file
    directly. A link that redirects to another address is not followed: use the
    final one.

??? note "The restore says the backup cannot be loaded"
    Check the archive's layout first: `dump.sql`, in plain SQL, at the top of
    the ZIP, with `filestore/` beside it (`unzip -l`). If the job says it is cut
    or damaged, download it or send it again.

??? note "The restore says the backup could not be loaded whole"
    The job names what failed. The same file fails again: fix it in the source
    database and make the backup again. If the job names an extension this
    server could not create and the database does not use it, run
    `DROP EXTENSION <name>;` in the source database first; if something uses it,
    PostgreSQL refuses and says what. A database that does use it cannot be
    restored here. If the job says the server's disk filled up, free up space or
    enlarge the disk, and restore the same file again.

??? note "The instance starts but Odoo fails on a module"
    A module installed in the database is not available to the instance: its
    repository is missing, or left out by the repository's **Modules** list.
    Add it and rebuild.

??? note "Restore failed: schema version mismatch"
    The backup was taken from a different Odoo version than the instance you're
    restoring to. Deploy a fresh instance with the matching Odoo version, then
    restore there.

??? note "The upload key expired before I finished"
    Ask for another one — they are single-use and cost nothing. Each key writes
    into a directory of its own, so the new command starts the upload from the
    beginning: what the previous key got across is not reused.

??? note "The link was refused"
    We only fetch from `https`, `sftp` and `ftp`, and only from an address that
    is reachable from the public internet. A link pointing at a private or
    internal address is refused on purpose: otherwise "restore from a link"
    would be a way to make our hosts read things they should not.

??? note "I want to restore to a different instance, not the source"
    Each instance sees only its own backups. On the source, press **Download**
    on the backup you want and choose **Exact database dump**. Then deploy the
    new instance and use **Restore Database** on it with that ZIP.

## See also

- [Backups overview](index.md)
- [Migrate from Odoo.sh](../migrations/from-odoosh.md) — uses the same restore flow.
