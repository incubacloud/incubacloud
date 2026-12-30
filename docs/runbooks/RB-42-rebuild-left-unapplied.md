# RB-42 — A rebuild left its work unapplied on the server

**Severity:** warning · **When:** a Start or Restart ends with «started the
instance's previous build», a Start fails with «did not start anything», a
restore is refused with «Refused: rebuild #N left rewritten files and an
image…», or a move is postponed with `unapplied`.

## What the mark is

A rebuild rewrites the instance's files on its server (`copier update`:
the compose files, the Odoo conf, `repos.yaml`, the override…) and
rebuilds its image before it tries that image on a copy of the database,
updates the modules and restarts the instance. A rebuild that ends in
between (stopped, failed in its build or its boot test, its worker gone)
leaves the instance running its previous build, over files and an image
nothing has tried.

So `rebuild.sh copier-update` writes `.incubacloud-unapplied` in the
instance's directory right before copier, and the rebuild's restart
removes it once it worked. The file holds three lines:

```text
job=<the rebuild's job id>
kind=build
at=<UTC>
```

A rebuild whose copier fails before it writes anything removes the mark, or
gives back the one there was. If copier had begun to write, the files of the
project and the `docker-compose.yml` link go back to what they were, and the
mark stays: the env files (`.docker/*.env`) may be the new ones.

`kind=files` comes from a job that rewrites files and builds no image (a
layer's plan change): it holds nothing back. When its copier fails half way
the mark becomes `build`. A `build` mark:

| What | With the mark |
|---|---|
| Start, Restart | Start the containers the instance has, the previous build, without recreating them, and end with a warning. When those containers are not the services the rewritten compose declares (a service added or dropped), nothing is started and the job fails, leaving the instance's status as it was. |
| Restore (backup, upload, link, another instance, point in time) | Refused before anything runs. |
| Move | Postponed before the source stops (`unapplied`), without an alert. |
| An `odoo shell` a layer runs in the image | Refused (exit 26). |
| Stop, delete | As always. |

## The way out: rebuild

Rebuild the instance. A rebuild that passes applies what the previous one
left and removes the mark. A staging or a preview whose database is a
neutralized copy has its Odoo restarted without scheduled actions while
its modules update, and gets them back after the restart: a rebuild that
fails from then on leaves it answering without scheduled actions. Where
that cannot be done (an Odoo still started with the command of a deploy
before 1.0.255, until a rebuild recreates it), its Odoo is stopped
instead, and a rebuild that fails from then on leaves it stopped. In both
cases a rebuild that passes, not a Start, brings it back. A rebuild that
passes but whose «Give the scheduled actions back» fails ends with a
warning: its Odoo may be running without scheduled actions until a
rebuild passes. When the rebuild fails for a reason of the code (a
branch that does not build, a module that does not update), fix the code
and rebuild again: until then the instance runs its previous build, and
restoring or moving it waits.

A rebuild that stops on an empty database, saying «Restore it again» (the
one a failed restore of a copy leaves), removes its own mark as it stops:
restore the copy again, as it says. That restore loads, updates and
neutralizes the database with the files and the image the rebuild left,
and recreates odoo from them at the end.

A rebuild of such an instance that stops earlier, in its copier or its image,
keeps its mark, and the restore is refused with «Rebuild the instance first».
Rebuild it once what stopped it is fixed: that rebuild gets as far as the empty
database, removes its mark and says «Restore it again», and the restore runs.

## By hand, when a rebuild cannot pass

Removing the mark gives back the behaviour from before it existed: the
next `docker compose up` (a Start, a restore, a move) recreates the
containers from the rewritten files and the image the server tags now,
untried. A restore of a copy (a refresh from production, another
instance, an upload) recreates odoo at the end too, with what odoo depends
on that changed. Do it only when that is what you want, for instance to
restore a backup over an instance whose code you are going to rebuild
anyway.

After a copier that failed half way, what is left on the server is copier's own
`.docker/*.env`, without what the rebuild's next steps write: `backup.env` with
the destination's endpoint, and the extra env files (the mail relay's OAuth2
credentials, the point-in-time archive's). Removing the mark by hand and
starting the instance recreates the `backup` service from those: its copies fail
until a rebuild passes, when the destination needs its endpoint.

1. Find the instance's directory on its server: the project's folder and
   the instance's name, under the SSH user's home (`~/<project>/<instance>`).
2. Open a shell on the server as that user, read the mark, and remove it:

   ```bash
   cat ~/<project>/<instance>/.incubacloud-unapplied
   bash <core checkout>/incubacloud/scripts/rebuild.sh clear-unapplied ~/<project>/<instance>
   ```

   Without a copy of the scripts on the server, removing the file is the
   same:

   ```bash
   rm ~/<project>/<instance>/.incubacloud-unapplied
   ```

3. Start, restore or move the instance again.

A layer that holds a move postponed for `unapplied` until a rebuild passes
is not told that the mark was removed by hand: its move keeps waiting for
a rebuild, which it queues again each time the move's window passes, and
the operator is alerted then. Rebuild the instance once it can pass.

## Rollback

Nothing to roll back: the mark is a marker file, not part of the stack. The
next rebuild writes it again before its copier, and removes it after its
restart.
