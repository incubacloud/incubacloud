# Restore to any minute

A nightly backup takes you back to last night. **Continuous recovery**
takes a production instance back to **any minute** of its backup window:
the database's changes are archived as they happen and the files copied as
they change, so a mistake at 11:42 can be undone by going back to 11:41.

It lives in the instance's **Backups** tab, in the *Continuous recovery*
card above the list of backups. It needs an S3-compatible or an SFTP backup
destination, and keeps its archive there, beside the nightly backups (see
[On an SFTP destination](#on-an-sftp-destination)).

!!! info "IncubaCloud SaaS"
    On the hosted service it is available on every plan, but it is not
    switched on for you: switch it on for each production instance, in its
    **Backups** tab. You choose the objective in **Loses at most**.

## What the card shows

| Field | Meaning |
|---|---|
| **State** | `OK · Archiving`: everything is being archived. `Behind`: the archive is more than three objectives late; we are told, and it usually catches up on its own. `Failing`: nothing is being archived; we are told at once. `Switching on…` / `Off`. |
| **Restorable to** | The earliest minute you can go back to, and how many days are kept (the backup retention). The window grows from the moment it was switched on until it covers the retention. |
| **Last archived** | When the last piece of the database's log reached the archive. |
| **Checked** | When the platform last asked the server. *Last archived* is as fresh as this: the check runs every ten minutes, so a reading a few minutes old is normal. |
| **Loses at most** | The recovery objective: how far behind the archive may be at worst, from 1 minute to 1 hour. Shorter means more frequent uploads. Changing it rebuilds the instance's stack, with a short pause. |

## Restore to a moment

1. Open the instance, go to **Backups** and click **Restore to a moment…**.
2. Pick the **moment**, in your local time. It must be inside the window
   the card shows; the dialog opens on the present.
3. Type the instance's name to confirm, then **Restore**.

What happens next, in order:

1. A backup of the present is taken first, so the state you are leaving
   can be restored too.
2. Odoo is stopped. Nothing of the instance runs meanwhile.
3. The database is brought back to the moment chosen and the files with
   it. Whatever happened after that moment is undone.
4. The restored database's modules are updated to the code the instance
   runs now, as a rebuild does (unless **Auto-update modules on rebuild**
   is off); the job's log names the branches and pinned commits.
5. The instance is started again, and a fresh base copy is taken: the
   window now continues from the restored moment.

A restore does not change the code: to undo a deployment, revert its code
first, or its migration runs again on the restored database. If the update
fails, or has not ended within an hour, the instance still starts, on the
database partly updated, and a warning names the module in the job's log:
fix it and rebuild the instance.

How long it takes depends on the size of the database, usually a few
minutes. The job's log shows every step; if the restored database does
not come up, the previous data is put back and the instance started
again, and the job says so.

**Cancelling it.** **Cancel** on the restore in **Recent activity** stops it
where it is, the previous data is put back and the instance is started
again; the job's log says so, usually within a minute. Once the restored
database is up, the last step, the restore is no longer undone: it
finishes, files and the update of its modules included, and the log says
it had already been applied.

!!! warning "A restore undoes everything after the moment"
    Orders, invoices, messages, anything written after the moment chosen
    is gone from the instance, though it is still in the backup taken
    first. If in doubt, go back less far: you can restore again, to a
    later moment, from the window the card shows.

## Switching it on or off

**Switch on** rebuilds the instance's stack and restarts its database
once; from then on it archives. The first base copy usually takes a few minutes,
and the card says *Switching on…* until it is done.

**Switch off** stops archiving and lets the archive expire with the backup
retention: it is kept for the backup window, then emptied. Switched on
again before then, it is kept. The nightly backups go on as before.

## On an SFTP destination

It works as on S3, with a few things of its own:

- **What it needs.** The instance's backups go to that destination, and
  the destination's server key is confirmed. The card says what is missing
  and links the destination.
- **What it writes.** Beside the instance's backup folder, a folder of its
  own ending in `-pitr`: the database's log, one file per recovery interval,
  the daily base copies, and the files, encrypted.
- **Connections.** At rest, one connection per instance stays open while
  the database is archived, and copying new files opens one more. A base
  copy or a restore uses up to three. On a service that limits connections
  per account, such as a
  [Hetzner Storage Box](https://docs.hetzner.com/storage/storage-box/general),
  give each instance with continuous recovery an account or sub-account of
  its own.
- **The server's key.** It is checked on every connection, as for the
  nightly backups. If the server presents another key, nothing is archived
  and the card says *Failing* and why: check the key on the destination,
  trust it, and rebuild the instance. Meanwhile the database keeps its log
  on the instance's server, and nothing is lost.
- **Editing the destination.** Moving it to another server or port keeps
  continuous recovery on, as does a password the panel asks you to enter
  again. Until the new server's key is confirmed, or the password entered,
  the card says so and the instance cannot be rebuilt; archiving goes on
  with the settings it had until then.
- **Speed.** A restore reads the archive from your server: how long it
  takes depends on it.

Moving an instance to another destination starts its window again from
there; what it archived before stays where it was.

## See also

- [Backups](index.md)
- [Restore a backup](restore.md)
