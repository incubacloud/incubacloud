# Installing and updating the panel

The IncubaCloud panel is a set of Odoo 19.0 modules. It runs inside an Odoo
19.0 server you operate, new or one you already run; Community is enough. This
guide assumes you administer Odoo. If you need to install Odoo first, follow
Odoo's own [installation guide](https://www.odoo.com/documentation/19.0/administration/on_premise.html)
and come back here.

What follows is only what the panel adds to a working Odoo: its dependencies,
the server settings its jobs need, what the proxy in front must pass, and how to
update it without losing the work in progress.

Using the panel once it runs (hosts, projects, instances, backups, agents) is
covered in the [user documentation](https://docs.incubacloud.io/). A panel that
only your office network reaches has a page of its own there:
[Panel on an internal network](https://docs.incubacloud.io/hosts/internal-network/).

- [What the panel needs](#what-the-panel-needs)
- [Install the modules](#install-the-modules)
- [The Odoo settings that matter](#the-odoo-settings-that-matter)
- [The proxy](#the-proxy)
- [Recommended configuration](#recommended-configuration)
- [Update the panel](#update-the-panel)

## What the panel needs

| Piece | Why |
|---|---|
| Odoo 19.0 | The panel is Odoo modules. |
| OCA [`queue_job`](https://github.com/OCA/queue), release 19.0.2.1.6 (commit `da2664795eb525698f93dfdd63f6ba5c4c9fccba` of branch 19.0, [`oca_dependencies.txt`](oca_dependencies.txt)) | Runs every job: deploys, backups, restores, host setup. The panel is tested against this commit; moving it is a release of its own. |
| The Python packages of [`requirements.txt`](requirements.txt) | `asyncssh` (SSH to the hosts), `ansible-core` and `ansible-runner` (host playbooks), `boto3` (backups), `cryptography` and `pyOpenSSL` (stored secrets; they must move together), `bcrypt`, `PyYAML`, `joserfc` (agents). |
| The Python packages of OCA/queue's `requirements.txt` | `openupgradelib` and `requests`, which `queue_job` declares in its manifest: without them it does not install. |
| OpenSSH's client (`ssh`), and `sshpass` | Ansible connects with `ssh`. `sshpass` only matters for a host registered with a password instead of a key: without it, the panel takes hosts with an SSH key only. If you install it later, restart Odoo: the panel looks for it once, when it starts. A host that already logs in with a password keeps it, and its page warns that the panel has no `sshpass`; the jobs that use Ansible on it fail with a message saying so. |
| A UTF-8 locale for the Odoo process | Ansible refuses to start without one (`Ansible could not initialize the preferred locale`). |
| The encryption key, in Odoo's environment or its configuration file | The key every stored secret is encrypted with: see [The encryption key](#the-encryption-key). |

### The modules

| Module | Install it on the panel? | Adds |
|---|---|---|
| `incubacloud` | Yes | The panel: hosts, projects, instances, jobs, GitHub, backups, terminals. |
| `incubacloud_mcp` | Recommended | The MCP server for AI agents. |
| `incubacloud_pitr` | Optional | Restore to any minute (continuous recovery). |
| `incubacloud_mcp_pitr` | With both above | Continuous recovery for agents. |
| `incubacloud_assistant` | Optional | The assistant inside the panel, with your own AI key (needs `incubacloud_mcp`). |
| `auth_oauth_github` | Optional | Sign-in with GitHub. |
| `incubacloud_connect` | No | The panel installs it on the instances it deploys (sign-in from the panel). |

### Network

- **Out:** SSH to your hosts, and HTTPS to GitHub, to your GitLab servers, to
  your backup storage and, with the assistant, to your AI provider.
- **In:** people reach the panel through your proxy. GitHub's push
  notifications (`/cloud/github/webhook`), GitLab's webhooks
  (`/cloud/gitlab/webhook/`, out of any basic authentication: each delivery
  carries its own token) and AI agents that call from their provider's servers
  (`/cloud/mcp`, and `/mcp` for the agents connected to it before) need it reachable over HTTPS, from the internet or, for a GitLab of
  your own, from its network; everything else works on an internal network.
- **The panel's own address:** a hardened host with a list of allowed SSH
  addresses admits the panel by the address its last hardening came from.
  If the panel's outgoing address changes, those hosts refuse it. On
  Odoo.sh it changes when Odoo.sh moves the project's production. Odoo.sh
  then calls `/_odoo.sh/ip-change` on the database and the panel raises a
  critical alert, *panel_address_changed*, naming the hosts whose list does
  not admit the new address. It changes no host: check the new address
  against Odoo.sh's email or the project's page on Odoo.sh, let it in from
  each host's console, then run *Prepare server* with its hardening ticked
  ([RB-41](docs/runbooks/RB-41-panel-address-change.md)). On Odoo.sh, do
  not make its current address a host's only way in: leave the list empty
  (SSH open, key only) or add an address of yours that does not move.

### Resources

For a panel and its PostgreSQL on one server: **2 vCPU and 4 GB of RAM**, and a
few GB of free disk in Odoo's data directory beyond what your Odoo already uses.

- **Memory.** Each Odoo process with the panel loaded uses about 150 to 250 MB
  (measured on a running panel), in line with Odoo's own estimate for a light
  worker. The configuration below runs about nine of them (five workers, the
  cron worker, the job runner, the live-channel process and the main process),
  close to 2 GB. A job on a host also starts an Ansible process beside its
  worker, which we have not measured, and PostgreSQL for the panel's database
  ran in under 1 GB on the same panel. 4 GB leaves room for both; in 2 GB,
  Odoo and PostgreSQL alone fill the server.
- **CPU.** Jobs mostly wait on SSH: a panel running about 2,400 jobs in eight
  hours used under 2% of one core on average. The 2 vCPU are for module
  updates and bursts, and they fit Odoo's own rule of thumb of
  `2 × CPU + 1` workers for the five workers below.
- **Disk.** A backup restored through the browser is staged in Odoo's data
  directory until the job sends it to the host: up to 2 GiB per upload by
  default.

## Install the modules

1. **Get the code** and add both directories to `addons_path`:

   ```bash
   git clone --branch 19.0 https://github.com/incubacloud/incubacloud.git
   git clone --branch 19.0 https://github.com/OCA/queue.git
   git -C queue checkout da2664795eb525698f93dfdd63f6ba5c4c9fccba
   ```

2. **Install the dependencies** in the environment Odoo runs in:

   ```bash
   pip install -r incubacloud/requirements.txt -r queue/requirements.txt
   apt-get install --no-install-recommends openssh-client sshpass
   ```

   On the official `odoo:19.0` image, add
   `--break-system-packages --ignore-installed` to `pip`: the image ships some
   of these packages from Ubuntu, which `pip` cannot uninstall, and the pinned
   `cryptography` and `pyOpenSSL` must take precedence over Ubuntu's.

3. **Set the encryption key** ([below](#the-encryption-key)).

4. **Apply [the Odoo settings](#the-odoo-settings-that-matter)** and restart Odoo.

5. **Install the modules:**

   ```bash
   odoo -c <your odoo.conf> -d <panel database> -i incubacloud,incubacloud_mcp --stop-after-init
   ```

   Then start Odoo as usual and open `/cloud`. The `admin` user is an
   IncubaCloud Administrator from the start. Add the optional modules the same
   way.

### The encryption key

The panel encrypts the secrets it stores with a Fernet key. Generate one with
the `cryptography` you just installed:

```bash
python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Give it to every Odoo process that loads the panel, the job runner included,
in one of these places. The panel reads the first one that is set and ignores
the others:

1. The environment variable `INCUBACLOUD_SECRET_KEY`.
2. A file holding the key, named by the environment variable
   `INCUBACLOUD_SECRET_KEY_FILE`: a Docker secret or a systemd credential, for
   example.
3. A file holding the key, named in Odoo's configuration file, in a section of
   its own after `[options]`:

   ```ini
   [incubacloud]
   secret_key_file = /etc/odoo/incubacloud.key
   ```

4. The key itself, in that same section:

   ```ini
   [incubacloud]
   secret_key = <the key>
   ```

Each place takes a comma-separated list of keys when you change the key: the
new one first, then the old one
([RB-01](docs/runbooks/RB-01-rotate-secret-key.md)). A place that is set but
empty, that cannot be read or that holds something other than a key is not
skipped: the panel stops there and its log says which place failed. At start,
the log names the place the key was read from, never the key.

A key file must be named with an absolute path (a relative one is an error),
be a regular file (not a pipe or a device) of at most 64 KiB, and hold the key
as UTF-8 text. Make it readable by Odoo's user only: a file that every user of
the server can read is still read, and the log warns about it.

A key in Odoo's configuration file is only as safe as that file: whoever can
read it, or can get into the server, has the key, and with the database every
secret it opens. Keep the file readable by Odoo's user only, and write the key
(or the list of keys) on one line, `secret_key = <the key>`: if Odoo cannot
parse its configuration file, its own error message quotes the line it failed
on, and with it the key. Do not start Odoo with `--save`: it rewrites the file
with Odoo's own options and drops the `[incubacloud]` section, and with it the
key.

On Odoo.sh the configuration file is kept from one production build to the
next, and copied to the staging and development branches. Whoever has a shell
on one of those branches can read the production key, and with a copy of the
production database opens every secret the panel stores: the hosts' SSH keys
and passwords, tokens, the backup destinations' keys. Limit who has access to
the Odoo.sh project. The panel's neutralization deletes the secrets from the
database of the copy, archives the hosts and cancels the pending jobs, but it
does not protect the key: the key is as protected as the access to the
project.

A panel on Odoo.sh cannot run the metrics central: Odoo.sh does not let it.
Give the central a server of its own, registered in the panel and prepared
with Full Setup, and choose it in Settings → Monitoring → *Where the central
runs*. See [Monitoring](https://docs.incubacloud.io/reference/monitoring/#where-to-run-the-central).

For servers that are not the central's to write to it, the central needs a
public name: an A record pointing at its server, with no CDN proxy and no
AAAA record, and a direct port on that server (9443, for example), set on
the server and applied with Full Setup. The URLs carry the port
(`https://metrics.example.com:9443/…`), so the servers must be able to reach
it outbound. Write the name in Settings → Monitoring → *Advanced…* →
*Central's public name*, with *One path, without a CDN* on; the panel moves
to it once the name answers ([operations guide](docs/observability-operations.md#the-single-path-one-name-the-platform-port-the-panels-authority)).

> **Keep a copy of the encryption key somewhere else.** Every secret the
> panel stores is encrypted with it: the hosts' SSH keys and passwords, GitHub
> tokens, the backup destinations' keys and each instance's backup
> passphrase. A copy of the panel's database without this key opens none of
> them. To change it later, follow
> [RB-01](docs/runbooks/RB-01-rotate-secret-key.md).

### Verify it worked

- Odoo's log shows `queue job runner ready for db <panel database>` and
  `Encryption key read from` the place you chose, and no line saying
  `encryption key is missing or invalid` or naming a `limit_` setting.
- `/cloud` opens on the empty projects list.

Next: [connect a host](https://docs.incubacloud.io/hosts/connect/). A host
needs `cron` for its metrics collectors; Debian 13 no longer installs it, and
Full Setup puts it in.

## The Odoo settings that matter

A job (a deploy, a backup, a restore, a host's setup) runs inside an Odoo
request. Its long steps run on the server apart from it: the job leaves them
there when its request has run long enough and comes back for them in a later
one, and the rest runs within the request. `queue_job`'s runner does not run jobs itself: it calls
`/queue_job/runjob` on its own Odoo server, so each running job holds one of
that server's workers. Most of these settings follow from that.

A setup that works, for an Odoo running people's requests and jobs together:

```ini
[options]
server_wide_modules = base,rpc,web,queue_job
workers = 5
max_cron_threads = 1
limit_time_real = 3600
limit_time_cpu = 600
proxy_mode = True
db_name = <panel database>

[queue_job]
channels = root:3,root.user:2,root.bg:1
```

| Setting | Value | Why |
|---|---|---|
| `server_wide_modules` | Odoo's default plus `queue_job` | `queue_job` here is what starts the job runner. The setting replaces Odoo's default list (`base,rpc,web`) instead of adding to it. |
| `workers` | More than the `root` channel's capacity | Each running job holds a worker for its whole run. With `root:3`, three jobs at once hold three workers; `workers = 5` leaves two for the people using the panel. Equal numbers freeze the panel while jobs run. |
| `[queue_job] channels` | `root:3,root.user:2,root.bg:1` | How many jobs run at once, in all and of each kind: [Job channels](#job-channels). |
| `limit_time_real` | `3600`, at least `900` | Odoo's default, 120 seconds, kills any job longer than two minutes. The job is retried, from the start or, if it runs steps apart on its server, from the step it was in ([below](#what-happens-to-a-job-running-during-the-restart)), and after its third death it fails for good (`JobFoundDead`). The panel warns below 900, Odoo.sh's limit. The steps that may run long (downloading the repositories, building the image, initializing, loading or updating a database, the copies and their packaging, a server's tools) go on on the server when the job's attempt has run for 0.6 of the limit, and the job comes back for them; every other step must end within 0.4 of the limit. An archive handed from one server to another goes through the panel as a step that parks the same way. What is not a step still runs within the request: the relays through the panel by SFTP (a backup uploaded to restore, a copy or a download fetched into the panel) and the playbooks (a host's hardening, maintenance and observability). A higher limit gives them more room, which is why we use 3600. |
| `limit_time_cpu` | `600` | Odoo's default is 60 seconds of CPU per request, enforced on each worker. Jobs mostly wait on SSH; 600 is a margin for the long ones, not a measured need. The one that spends CPU is the relay of an archive between two servers: about 7 seconds per GiB in a measure of 16-dec-2026, so one attempt of it fits some 80 GiB. |
| `limit_memory_soft`, `limit_memory_hard` | Odoo's defaults, with workers | They are per worker, and a panel worker stays far below them. With `workers = 0` they mean something else: [below](#with-workers--0). |
| `limit_time_real_cron` | Default, or `0` | The panel's scheduled checks visit every host in one run ([RB-18](docs/runbooks/RB-18-tune-host-edge-protection.md)). Its default follows `limit_time_real`, which is enough at 3600; `0` removes the limit. |
| `max_cron_threads` | At least `1` | The panel's scheduled actions start its background work (health checks, metrics), start any job queue left waiting (every 2 minutes) and close the jobs a lost worker left (every 5). With one thread, one that never ends holds them all: a heartbeat service outside the panel can say so ([RB-38](docs/runbooks/RB-38-scheduled-actions-heartbeat.md)). |
| `proxy_mode` | `True` | Behind a proxy, Odoo then believes its `X-Forwarded-*` headers for the scheme, the host name and the visitor's address. |
| `db_name` or `dbfilter` | The panel's database, by name | Without a session, Odoo picks a database only when exactly one matches, and the agents' endpoint (`/cloud/mcp`, `/mcp`) answers 404 otherwise. Filter by name (`db_name`, or `dbfilter = ^<name>$`), not by host name: the job runner calls its own Odoo on `http_interface` and `http_port` (`0.0.0.0:8069` by default), or on `[queue_job] host` and `port` when they are set, with the database in a header, and Odoo checks that name against `dbfilter` with that address as the host, so a filter built on `%h` or `%d` rejects it and no job runs. |

### Job channels

`queue_job` runs jobs by channel, each with a capacity: how many of its jobs
may run at once. `root` caps them all, each sub-channel caps one kind, and the
sub-channels may add up to more than `root`. Without the setting, every job
runs one at a time.

The panel uses three:

| Channel | What goes there |
|---|---|
| `root.user` | What people ask for: deploys, rebuilds, backups. Production first. |
| `root.bg` | The panel's own background work: health checks, metrics, clean-up. With a capacity of its own, it never holds up a deploy. |
| `root.assistant` | The assistant's steps, with `incubacloud_assistant`. |

With `root:3,root.user:2,root.bg:1`, three jobs run at once: up to two that
people asked for, and one of background work.

**Every Odoo of the panel reads the same channels.** A rebuild can leave its
image build running on the server and come back for it some minutes later.
While it is away, `queue_job` counts its slot as free; the panel keeps it, so
the rebuild finds room when it comes back. The panel decides it where the job
is created: on the web server when someone presses a button, on the runner for
the next step of a job and for scheduled work. Both read the channels as
`queue_job` does, `ODOO_QUEUE_JOB_CHANNELS` from the environment, else
`[queue_job] channels` from odoo.conf, so give them the same value in the same
place. A value only in the runner's environment leaves the web server with
`root:1`, and the panel then holds back jobs that could run.

Give `root.user` a capacity of its own, as above: without it, a rebuild that
comes back waits behind any other job. The log at startup says so.

If the panel ever holds back jobs that should run, `channel_gate = off` in the
`[incubacloud]` section of odoo.conf stops it keeping slots until the cause is
found: jobs then go to `queue_job` as soon as they are asked for, and a rebuild
that comes back waits its turn.

### On Odoo.sh

The settings go in `~/.config/odoo/odoo.conf`, from the branch's shell. What
changes from the table above:

| Setting | On Odoo.sh |
|---|---|
| `server_wide_modules` | As above, with `queue_job`. |
| `[queue_job] channels` | As above. |
| `[queue_job] scheme`, `host`, `port` | Add them: `https`, the project's host name (`<project>.odoo.com`, or its custom domain) and `443`. The job runner cannot reach its own server on `http_interface` and `http_port`: it calls Odoo through the project's public address. Without them, jobs are queued but never start. |
| `workers`, `limit_time_real`, `limit_time_cpu`, the memory limits, `max_cron_threads` | Odoo.sh sets them, and what the file says is not used. Its time limit is 900 seconds: the panel works with it, leaving its long steps running on the server. |
| `proxy_mode` | Nothing to set: Odoo.sh's proxy sends what Odoo needs. |
| `db_name`, `dbfilter` | Odoo.sh sets them: each branch has one database, and the job runner's calls reach it through the project's address. |

```ini
[options]
server_wide_modules = base,rpc,web,queue_job

[queue_job]
channels = root:3,root.user:2,root.bg:1
scheme = https
host = <project>.odoo.com
port = 443
```

Odoo reads the file when it starts: after editing it, run `odoosh-restart cron`
in the branch's shell so the job runner picks up the change.

A backup asked for download (a download, a neutralized copy, a staging's copy)
is kept on the panel for two hours, as an attachment whose pieces go straight
from the server into the filestore: never `/tmp`, never the whole file in
memory. The panel keeps it only under 2 GiB, the most an attachment holds, and
when the project's disk keeps free after it 5 GiB, or a fifth of the disk when
that is less (2.2 GB of a disk of 11 GB), besides what other downloads still
need. Settings › General › Backup downloads chooses where it goes. Automatic,
the default, has the instance's server serve it on Odoo.sh, so the backup does
not reach the project's disk: the server publishes it under the instance's
domain for two hours, and the panel only checks the user and redirects the
browser there, in milliseconds of a worker. An instance needs a domain with a
certificate for that; without one, or when the server cannot serve it, the
panel keeps the backup if it fits, and otherwise the job fails before anything
moves, saying why. An expired backup leaves the disk within the hour.

Ansible jobs (Harden Host, maintenance, the observability agents, Delete Host)
run on Odoo.sh too. Odoo.sh mounts `/dev/shm` read-only, where Ansible keeps the
locks of its queues, so the panel runs each playbook with locks over pipes and
says so in the job's log. A playbook runs within the request: the panel stops it
a minute before what is left of Odoo.sh's 900 s.

Odoo.sh also bears on the panel's [own address](#network), where the
[encryption key](#the-encryption-key) is kept, where the metrics central runs
(same section) and [HTTPS](#https-as-odoo-sees-it).

### With `workers = 0`

The panel also runs on Odoo's threaded server: the runner starts as a thread
and jobs run as request threads of the same process. `queue_job` supports it
but calls it unfit for production, and the limits change meaning:

- **`limit_time_real`** still applies to each request, but past it Odoo reloads
  the **whole server**, and every job running in it dies with it. With the
  default 120 seconds, every deploy longer than two minutes takes the panel
  down and is retried until it fails `JobFoundDead`.
- **`limit_memory_soft`** and **`limit_memory_hard`** apply to the whole process
  instead of a worker: past the soft one it reloads itself with every job
  running in it, and past the hard one its allocations fail.
- **`limit_time_real_cron = 0`** falls back to `limit_time_real`.

Set `limit_time_real` to 900 or more (3600 gives the relays through the panel
more room) and both memory limits to `0` (or to what the whole server may
use). It suits trying the panel; for daily use, run with workers.

### A step left running on a server

A job can end while one of its steps past its point of no return (a database
load or import, a module update) still runs on its server, or while that
server cannot be reached: its worker died three times, or someone ended its
queue job by hand. The step is left to end. Meanwhile the queue of its
instance waits, and the job first in it reads *Queued · waiting for job #N to
end on the server*; every 5 minutes the panel looks at the step, and once it
ended writes its exit status in the closed job's log and lets the queue go on.
With the server down and the instance still on it, the wait ends by itself
2 hours 10 minutes after it began. To end it sooner, once you know the step no
longer runs, delete the job's row from the panel's database
(`DELETE FROM cloud_job_checkpoint WHERE job_id = <N>`): the queue goes on
within two minutes.

### The check at startup

The panel checks these limits when Odoo starts. A server started with
`odoo server` that runs the job runner (`queue_job` among its
`server_wide_modules`) logs a warning per setting and raises the alert
`job_server_limits_too_low` when `limit_time_real` is below 900 seconds or,
with `workers = 0`, when a memory limit is at Odoo's per-worker default or
lower. The alert closes at the next start with values that fit. A web-only
server (`--load=web`) beside a dedicated runner is not judged. The log also
says how long a job's attempt runs before it leaves a long step to the
server, and, only in the log, when `root.user` has no capacity of its own or
other modules use the job queue: a job waiting between two attempts may then
wait for theirs.

## The proxy

The panel needs nothing from the proxy beyond what Odoo itself needs, as
Odoo's [deployment guide](https://www.odoo.com/documentation/19.0/administration/on_premise/deploy.html)
describes it:

- **HTTPS**, with `X-Forwarded-Proto`, `X-Forwarded-Host` (or the original
  `Host`) and `X-Forwarded-For` for `proxy_mode`. Connecting the GitHub App
  refuses a panel served over plain HTTP, and the session cookie is marked
  `Secure` only when the request arrived over HTTPS.
- **`/websocket`**, which carries the panel's live updates (job logs, states).
  With workers, Odoo serves it on `gevent_port` (8072 by default): send that
  path there, with the `Upgrade` and `Connection` headers. With `workers = 0`
  it is served on the main port.
- **Request bodies up to 40 MiB.** A backup restored through the browser is
  sent in pieces of 32 MiB; a proxy with a smaller limit answers 413.

Every other path goes to Odoo as it is. A panel behind a CDN also needs the
visitor's address corrected:
[RB-25](docs/runbooks/RB-25-visitor-address-behind-a-cdn.md).

### HTTPS as Odoo sees it

The session cookie's `Secure` and the panel's defense against a session
cookie set by another host of its domain (the `__Host-session_bind` cookie,
see [CHANGELOG.md](CHANGELOG.md)) both need Odoo to see the request as
HTTPS. Odoo believes `X-Forwarded-Proto` only with `proxy_mode = True` and
when the request also carries `X-Forwarded-Host`. Without them every request
looks like plain HTTP: the panel works, but sets neither, and nothing says
so. Behind your own proxy, it is the proxy that must send both headers; on
Odoo.sh, the platform's.

To check it, open the login page over HTTPS and read the cookies it sets:

```bash
curl -s -o /dev/null -D - https://<panel>/web/login | grep -i '^set-cookie'
```

`session_id` comes with `Secure`, and `__Host-session_bind` beside it. A
`session_id` without `Secure` is a request Odoo took for plain HTTP: look at
`proxy_mode` and at the two headers the proxy sends.

## Recommended configuration

### A dedicated job runner

A single Odoo, configured as above, runs the panel. With more jobs or more
people, we recommend a second Odoo server for the jobs: the same code, the same
database, the same data directory and the same encryption key, with
different command-line options.

- **The web server**, for people: `--load=web --max-cron-threads=0`, so it runs
  neither the job runner nor the scheduled actions. It keeps a shorter
  `limit_time_real` (we use 1200).
- **The runner**, for jobs and scheduled actions: it loads `queue_job` from
  `server_wide_modules` and starts with `--limit-time-real=3600` and enough
  workers for its channels (`root` at most `workers − 1`). The proxy does not
  route to it.

What the split gives:

- A burst of jobs never takes a worker from the people using the panel, and
  the web workers do not need the one-hour limit the jobs do.
- Restarting the web server leaves running jobs alone, and restarting the
  runner leaves the pages up. Live job logs still reach the browser: they
  travel through PostgreSQL, whichever server writes them.
- The runner can grow, or move to another machine, without touching the web
  side.

Run only one job runner per database: `queue_job` elects one through a
PostgreSQL lock and the others wait. The web side, on the other hand, stays on
one machine: each in-browser terminal is a process listening on the loopback of
the server that opened it
([RB-06](docs/runbooks/RB-06-multi-worker-checklist.md)).

Never give channels sized for a dedicated runner to a panel without one: jobs
would take every web worker.

### Back up the panel

The instances' backups go to the destinations you register in the panel. The
panel's own database and data directory need theirs too, with the encryption
key kept apart from those copies: without it the restored
panel opens none of its secrets. Restoring the panel:
[RB-02](docs/runbooks/RB-02-restore-master-db.md).

## Update the panel

An update is new code for the modules, sometimes new Python packages, and a
module update that runs the migrations. Do it when no job is running.

**Settings › General › Version** shows the version the panel runs. Once a day
the panel reads the latest one from this repository's branch, sending nothing
about itself, and when it is newer raises the alert `panel_update_available`
with links to the [CHANGELOG](CHANGELOG.md) and to this section; *Check for
updates* turns it off. The panel does not update itself: it is installed in
too many different ways for that to be safe, so an update is always these
steps.

**1. See that nothing is running.** **Job History** (in the panel's header)
shows what runs; or ask the database:

```sql
SELECT state, count(*) FROM queue_job WHERE state IN ('enqueued', 'started') GROUP BY state;
```

No rows means nothing is running. Jobs that are only queued are safe: they are
rows in the database and start after the restart.

**2. Back up the panel:** its database, its data directory, and the key.
When the release's CHANGELOG entry asks for it, the metrics central's data
too ([how](docs/observability-operations.md#moving-victoriametrics-to-another-release)).

**3. Fetch the code, install new packages, stop Odoo, run the migrations,
start it again:**

```bash
git -C incubacloud pull
pip install -r incubacloud/requirements.txt
# stop every Odoo server of the panel (the runner too)
odoo -c <your odoo.conf> -d <panel database> -u incubacloud,incubacloud_mcp --stop-after-init
# start them again
```

The panel is stopped while the migrations run: a server still running the old
code would go on serving pages and running jobs against a database that changes
under it. List in `-u` every IncubaCloud module you installed.
[CHANGELOG.md](CHANGELOG.md) says what each release changes.

**4. Run Full Setup where the release asks for it.** Some releases change
what runs on the servers themselves, such as the proxy's image: the update
stores the change, and a server runs it from its next Full Setup
(*Prepare server*). The release's CHANGELOG entry says when. Run it on the
servers you manage within the time your patch policy gives the fix, a
security fix first. A server someone else manages shows *Changes not
applied* (`config_dirty`) until its owner runs it.

### What happens to a job running during the restart

The restart ends the worker that runs it, and with it the job's SSH session.

1. `queue_job` sees the job's worker gone and puts the job back in the queue,
   and it runs again once the panel is back. A job whose worker dies a third
   time fails for good (`JobFoundDead`).
   - A job that runs steps apart on its server (deploys, rebuilds, restores,
     backups and downloads, Full Setup, and with `incubacloud_pitr` its base
     copies and restores) **resumes at the step it was in**. A step running
     apart goes on through the restart and is not run again: the job follows
     it or takes its result. The step that was running within the request
     when the worker died runs again.
   - Any other job **runs again from the start**.
2. Every 5 minutes the panel closes the jobs a lost worker left behind (still
   shown running while `queue_job` has failed or removed them) and undoes what
   they leave: a deploy that never finished puts its instance back to draft
   with an error, for instance, and the job's log says what happened.
3. Jobs waiting in an instance's or a host's queue keep their place; a sweep
   every 2 minutes starts any queue left waiting with nothing running.

Running a step again is not always harmless (one cut just as it ended may find
its own work done and fail), which is why step 1 comes first. How jobs are
queued, run and recovered: [architecture](docs/architecture.md#the-job-queue).

---

**Rather not run it yourself?** The [hosted platform](https://www.incubacloud.io/?utm_source=github&utm_medium=install)
runs the same panel for you.
