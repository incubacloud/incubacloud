# RB-32 — The repositories downloaded on the host

**Severity:** warning · **When:** «Fetch the repositories» fails or runs out
of time on a series, the build record or old images of a host have to be
cleared now, the personal access token is rotated, the host's cache of trees
takes too much disk, or the instances still to be rebuilt are wanted.

Every series downloads each repository of `repos.yaml` on the host, in
doodba's image used as a helper, before the image is built with
`AGGREGATE=false` ([architecture](../architecture.md#safe-rebuild)): all but
19.0 from core 1.0.222, 19.0 too from 1.0.224, with no way back to cloning
in the image from 1.0.241. No credential enters the image, its build or the
instance's container. An instance moves to this at
its next deploy or rebuild; until then its image and its `repos.yaml` on the
host still hold the token they were built with.

## 1. Diagnose a failed or slow download

The job's log names the repository and the cause:

| Log line | Meaning | Action |
|---|---|---|
| `<alias>: the server redirects; update the repository's URL` | The server answered a redirect, which is never followed | Correct the line's URL in the panel |
| `<alias>: its URL is refused` | A credential for another server, or not over https | Correct the URL or the Git provider |
| `<alias>: the download failed twice (status N)` | git-aggregator failed; its last lines are above | Read them: a branch that does not exist, a merge conflict, a repository nobody reads |
| `... neither the GitHub App's installation nor the PAT reads it` | No credential sees the repository | Add it to the App's installation, or give the PAT access |
| `the step's budget of 1200s ran out ...` | The downloads together took longer than the budget | Rebuild again: what arrived is kept and only the rest is downloaded |
| `<alias>: the commit that arrived is not the one pinned` | A pinned commit the server does not hold | Correct the pin |
| `⚠ GitHub refused the GitHub App's installation token ...` / `⚠ GitHub did not issue the GitHub App's installation token ...` | GitHub refused the App (4xx), or failed twice; the job goes on with the PAT alone | A refusal: check the App in Settings. A failure: nothing, unless a repository below fails |
| `<url>: fetched with the PAT, because ...` | The App gave no token (its own, or the one scoped to the instance); the PAT is used on the server and does not stay | Nothing for this job; fix the App's cause so the next one uses it |
| `Refused: GitHub did not issue the App's token limited to ... the personal access token does not read <url>` | The scoped token was refused and the PAT does not read that repository | Give the PAT access, or run the job again once GitHub issues the scoped token |
| `Refused: GitHub's API did not answer for <owner>/<repo> ...` | GitHub's API failed twice (timeout, 5xx, a rate limit that names no time) while the panel asked who reads the repository | Run the job again; the repository is never fetched without credentials instead |
| `The panel's GitHub App has used up its GitHub request limit until ... UTC` / `The panel's GitHub personal access token has used up its request limit until ... UTC` | GitHub refused that credential over its hourly or its secondary limit; the time is the one GitHub's answer gave | Run the job again after that time. The personal access token shares its limit with everything else its GitHub user runs (`gh`, CI, other tokens) |
| `<alias>: its pinned commit could not be asked with its credential ...` | The host's cache has the tree, but this instance's credential no longer reads the repository | Nothing, if access was taken away on purpose: the download that follows fails naming it. Otherwise give access back |
| `an earlier download of this instance's repositories (PID N) is still running: it is stopped` | A run an earlier job left (its worker died) was still downloading | Nothing: the new one goes on |
| `<alias>: its tree could not be linked from the host's cache ...` | The cache and the instance are on different file systems, or the disk is full | Check `df -h ~`; a copy takes the tree's whole size per instance |
| `<alias>: a head of its merges moved during the download, or could not be read again ...` | A repository with several merges moved while it downloaded: which merge brought what is not known | Nothing: the tree is this instance's alone, and its next deploy or rebuild fetches it again |

A rebuild whose download fails keeps the instance on its previous image, as
a failed build does. The trees may be left part new, part old; the next run
continues from the markers.

On the host, from the instance's directory:

```bash
$ ls -la odoo/custom/src/.ic-heads/                 # one marker per repository
$ cat odoo/custom/incubacloud-heads.txt             # the commit of each merge
$ cat odoo/custom/src/.ic-fetch-seconds             # the seconds of the last download
$ du -sh ~/.incubacloud/git-trees                   # the host's trees
```

## 2. No way back to cloning in the image

From core 1.0.241 every series fetches on the host, always: the steps
«Record repository heads» and «Trust the Git servers», the GitLab address
pinned for the build (`extra_hosts`) and the system parameter
`incubacloud.repos_in_image_series`, which sent a series back to the
image's own clone from 1.0.222 to 1.0.240, are gone. The update deletes the
parameter; when it named a series, the panel's log says which, with a
warning, and that series fetches on the host from its next deploy or
rebuild. The only way back is a rollback of core (below).

## 3. Clear the build record and old images now

The daily maintenance (`docker_prune`) removes Docker's record of past
builds, the build cache and the images no container uses. To do it at once
on a host:

```bash
$ docker buildx history rm --all
$ docker builder prune -af
```

Old images are removed by the daily maintenance once the instance runs a new
one.

## 4. The host's cache of trees

The trees live in `~/.incubacloud/git-trees` of the account the panel
deploys with, one per repository and commit; each instance's tree is made of
hard links to one. The account deploys for one panel only: two panels on one
account would share the trees, as they already share Docker.

- **Its size.** `du` counts a file once however many links it has, so
  `du -sh ~/.incubacloud/git-trees` is the cache's real size and a `du` of an
  instance's `odoo/custom/src` counts the same files again. What the cache
  and the instances take together:

  ```bash
  $ du -shc ~/.incubacloud/git-trees ~/*/*/odoo/custom/src
  ```

  Odoo 19.0's tree is about 1.2 GB, kept once per commit the host's
  instances are on; each instance's links add only its directories, about
  35 MB.
- **The build contexts.** Docker's build cache keeps the last context of
  each instance it built, the trees included. From 1.0.224 a deploy's and
  a rebuild's build removes the contexts no build is using once it ends
  (`docker builder prune -af --filter type=source.local`, in «Build Odoo
  image» and «Rebuild Odoo image»), so only those of builds still running
  remain; the layers stay. A context that stays means a build running, or
  a core before 1.0.224. To see them, and to remove them by hand:

  ```bash
  $ docker buildx du --filter type=source.local | tail -3
  $ docker builder prune -af --filter type=source.local
  ```

- **What the daily maintenance removes:** a tree no instance links any more
  (its `head` has one link) unchanged for two hours, an entry without `head`
  two hours old, and downloads cut short. While a job holds the cache it
  leaves them for the next night.
- **Empty it by hand**, when no job runs on the host: the instances keep their
  trees, which are links, and the next download of each commit fills it
  again.

  ```bash
  $ flock -x ~/.incubacloud/git-trees/.lock \
        find ~/.incubacloud/git-trees -mindepth 1 -maxdepth 1 ! -name .lock \
        -exec rm -rf {} +
  ```

## 5. Rotate the personal access token

Rotate it once every instance has been rebuilt with this version (section
6), so that no image, `repos.yaml` or copy of a host still holds one that
works. Settings → GitHub → personal access token: save the new one. The
GitHub App's tokens expire within the hour by themselves.

## 6. The instances still to be rebuilt

Instances whose last successful deploy or rebuild is older than the update
that moved their series: of the panel to 1.0.222 for every series but 19.0,
to 1.0.224 for 19.0 (replace both dates):

```sql
db$ SELECT i.id, i.name, i.odoo_version, max(j.date_done) AS last_build
    FROM cloud_instance i
    LEFT JOIN cloud_job j ON j.instance_id = i.id AND j.state = 'done'
        AND j.job_type_id IN (SELECT id FROM cloud_job_type
                              WHERE code IN ('deploy_instance', 'rebuild_instance'))
    WHERE i.active
    GROUP BY i.id, i.name, i.odoo_version
    HAVING max(j.date_done) IS NULL OR max(j.date_done) <
        CASE WHEN i.odoo_version = '19.0' THEN timestamp '2026-11-12'
             ELSE timestamp '2026-11-11' END
    ORDER BY last_build NULLS FIRST;
```

A layer may deploy and rebuild with job types of its own: add their codes
to the list.

Rebuild each from the panel.

## Rollback

- **Of a series:** none from 1.0.241 (section 2).
- **Of core from 1.0.241 to 1.0.224–1.0.240:** nothing by hand. Every
  series still fetches on the host; the parameter of those versions is
  read again, and is empty.
- **Of core from 1.0.224 to 1.0.222 or 1.0.223:** nothing by hand. 19.0 goes
  back to cloning in the image, and the next deploy or rebuild of each 19.0
  instance removes its downloaded trees.
- **Of core to a version before 1.0.222:** an instance already moved does not
  build until, in its directory on the host, `odoo/Dockerfile.dockerignore`
  and the trees of `odoo/custom/src` are removed (everything but `private`,
  `repos.yaml` and `addons.yaml`, and the `.ic-*` entries):

  ```bash
  $ cd ~/<project>/<instance>
  $ rm -f odoo/Dockerfile.dockerignore
  $ find odoo/custom/src -mindepth 1 -maxdepth 1 \
        ! -name private ! -name repos.yaml ! -name addons.yaml \
        -exec rm -rf {} +
  ```

  The older core does not know the host's cache of trees either: once every
  instance is back, remove it too.

  ```bash
  $ rm -rf ~/.incubacloud/git-trees
  ```
