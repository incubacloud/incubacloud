# MCP server (`incubacloud_mcp`)

AI agents — Claude Code, claude.ai, Claude Desktop, Cursor, VS Code, Codex —
operate the panel through the [Model Context Protocol](https://modelcontextprotocol.io).
They act as the user who connected them: the user's role, the user's project
rules, never more. Destructive and security-sensitive actions wait for that
user's approval; secrets never go in or out.

`incubacloud_mcp` is installable on its own (a self-hosted panel installs it
if it wants it). `incubacloud_mcp_pitr` installs itself where continuous
recovery is installed too, and adds its tools. Dependency: `joserfc`
(`requirements.txt`); a self-hosted install rebuilds its image.

User guide: [docs.incubacloud.io/agents](https://docs.incubacloud.io/agents/)
(`docs/user/docs/agents/`).

## Endpoint and protocol

`POST /cloud/mcp` on the panel's own domain (`type='http'`, `auth='none'`,
`csrf=False`), and `POST /mcp` as its alias. One JSON-RPC message per POST
— a batch is an invalid request — and JSON answers only, never SSE.

`/cloud/mcp` is the MCP address. `/mcp` was the address before, and stays
for the agents connected to it, and for a panel whose MCP address another
panel sets as `…/mcp`. It moved because another MCP server module installed
in the same Odoo may declare `/mcp` too: Odoo puts two routes with one URL
in the routing map in the alphabetical order of their modules, and the
first one answers. An inheritance of `ir.http._generate_routing_rules`
(`incubacloud_mcp/models/ir_http.py`) leaves out all of the panel's aliases
— `/mcp`, `/.well-known/oauth-protected-resource/mcp` and
`/.well-known/oauth-protected-resource` — as soon as another installed
module declares any of them, and logs a warning that names it for each URL
it declares. The map is built again on every load of the registry, so the
aliases come back once that module is removed. `/cloud/mcp` and its
document are never left out. A route belongs to the module of its top
controller (the direct subclass of `http.Controller`), whichever module
extends it.

| Request | Answer |
|---|---|
| `GET`, `DELETE` | 405, `Allow: POST` |
| No database (a server with several databases and neither `db_name` nor a `dbfilter` that selects the panel's by name) | 404 |
| An `Origin` that is not the panel's (from the MCP address) | 403 |
| A `Content-Type` other than `application/json` | 415 |
| No `Content-Length` (a chunked body) | 411 |
| A body over 256 KiB | 413 |
| Not JSON, or nested deeper than 32 levels | 400 (`-32700`, `-32600`) |
| A notification (no `id`) | 202, no body |

The session cookie is ignored: only `Authorization: Bearer` counts.
`auth='user'` would accept the panel's cookie, and `auth='bearer'` falls back
to it without the header: with `SameSite=Lax` and panels sharing a
registrable domain, a cookie-authenticated endpoint is CSRF from any sibling
subdomain.

| Version | How the client talks | State |
|---|---|---|
| 2026-07-28 | Every request carries `io.modelcontextprotocol/protocolVersion`, `clientCapabilities` and `clientInfo` in `_meta`, and the headers `MCP-Protocol-Version`, `Mcp-Method` and, for `tools/call`, `Mcp-Name` (`=?base64?…?=` decoded). Headers that do not mirror the body: 400 `-32020`. Unknown version: 400 `-32022` with `supported`. Unknown method: 404 `-32601`. | None. `server/discover` gives the versions, the capabilities and the identity. |
| 2025-11-25, 2025-06-18, 2025-03-26 | `initialize`, then `Mcp-Session-Id` on every request; `ping` answers. | The session id holds the version, the client's elicitation modes, its name, the user and the time, HMAC-signed (`incubacloud.mcp.secret`, label `session`); the server stores nothing. Forged, another user's, of a version no longer spoken or older than 24 h: 404 (the client initializes again). Missing: 400. |

Identity: `incubacloud-panel`, with the module's version. `tools/list` is
sorted by name, lists only the tools the user's role reaches and, on
2026-07-28, carries `ttlMs` (300 000) and `cacheScope: "private"`.

## Credentials

| Credential | When | Checks |
|---|---|---|
| OAuth access token | An issuer is configured (`cloud.settings.mcp_oauth_issuer`). | RS256 only; header `typ: at+jwt` (RFC 9068); `iss` = the issuer; `aud` holds one of this panel's two MCP URLs on the origin of its MCP address, `…/cloud/mcp` or `…/mcp` (`cloud.settings._mcp_audiences`; only the address itself when it is on a path of its own), so an agent keeps its connection whichever of the two it connected to; `exp`, `nbf`, `iat` with 60 s of leeway; `sub`, `jti` and `client_id` present. Keys: the `jwks_uri` of the issuer's metadata (`/.well-known/oauth-authorization-server`, else `/.well-known/openid-configuration`, whose `issuer` must match), cached an hour; the key set cached ten minutes, fetched again for an unknown `kid` at most every 30 s per process, and kept for a day when the issuer is down. Downloads are bounded in size and time and follow no redirect. User: the `auth.oauth.provider` whose `issuer` is the token's, and its user with `oauth_uid = sub`. |
| Odoo API key | Where the panel allows them (`cloud.settings._mcp_api_keys_allowed()`; a module that extends the panel may refuse them, as on a panel entered only through single sign-on). | `res.users.apikeys._check_credentials(scope='rpc')`. Revoked or expired: 401. |

A credential longer than 8 KB is refused before it is read. Answers: no or
bad credential 401 (with an issuer:
`WWW-Authenticate: Bearer resource_metadata="https://<panel>/.well-known/oauth-protected-resource/cloud/mcp"`,
the document of the URL called: `…/oauth-protected-resource/mcp` on `/mcp`;
without: `Bearer realm="incubacloud-panel"`). A good credential for a user
who cannot use the panel — not linked yet ("Sign in to the panel once to
create your user…"), inactive, not internal, no cloud role — 403, with the
reason and no challenge. The issuer unreachable, or no enabled provider for
it, 503 with `Retry-After` (API keys keep working). Sixty failed
authentications a minute from one address (an IPv6 /64) block it with 429 —
only where the installation declares its trusted proxies: without them the
address may be the proxy's, shared by every client, so going over is only
logged. The request then runs as the user (`request.update_env`, the user's
language): never as the superuser.

`/.well-known/oauth-protected-resource/cloud/mcp`,
`/.well-known/oauth-protected-resource/mcp` and
`/.well-known/oauth-protected-resource` publish RFC 9728's document
(`resource`, `authorization_servers`, `bearer_methods_supported`,
`resource_name`) when an issuer and an MCP address are configured, and
answer 404 otherwise. A client takes a document only when its `resource`
is the URL it called (RFC 9728, §3.3): each path-inserted document names
the URL of its own path on the origin of the MCP address, and the root one
names `…/mcp`, which the clients connected before `/cloud/mcp` call
(`cloud.settings._mcp_resource_at`). An address on a path neither route has
(a proxy that maps it) is named by the three.

## Configuration

| Setting | Where | Notes |
|---|---|---|
| Agents' OAuth issuer | Settings → Agents (`cloud.settings.mcp_oauth_issuer`) | An https URL without credentials, query or fragment. Empty: API keys only. Needs an enabled `auth.oauth.provider` with the same `issuer` (with or without its final slash). |
| MCP address | Settings → Agents (`incubacloud.mcp.resource`) | Canonical form: lower-case scheme and host, no default port, no trailing slash, nothing after the path; a host and a path a shell would not read (letters, digits, `.`, `_`, `-`; `~` and `%` in the path), since *Connect an agent* pastes it into commands. Set at install from `web.base.url` + `/cloud/mcp`, never overwritten: a panel installed before `/cloud/mcp` keeps its stored `…/mcp`, and gives the same origin with `/cloud/mcp` (`cloud.settings._mcp_resource`), writing nothing. On a panel whose settings another panel pushes (`_mcp_settings_managed()`), it arrives that way, Settings shows it read-only, and it is given as pushed, `…/mcp` included: the panel that pushes it issues the agents' tokens for it, and moves it by pushing `…/cloud/mcp`. There, only while another installed module declares an alias (`ir.http._mcp_alias_owners`), a pushed `…/mcp` gives `…/cloud/mcp`. `/cloud/mcp/config` and `/cloud/mcp/get_settings` return `conflict` (`{alias: module}`), and *Connect an agent* and Settings name the module and say what to do: switch the agents still on `/mcp`, or, where the address is a proxy's path, forward it to `/cloud/mcp`. |
| Agent calls per user and minute | Settings → Rates (`rate_limit_mcp_user_per_min`) | 120 by default (zero or less falls back to it); counts every tool call of all the user's agents. |
| HMAC key | `incubacloud.mcp.secret` | 32 random bytes, created at install. Signs session ids and approval states, with a label each. |

### Using your own OAuth provider (self-hosted)

The provider must:

- let MCP clients register: Client ID Metadata Documents, or dynamic client
  registration (RFC 7591) for older clients;
- accept the `resource` parameter (RFC 8707) and put it in `aud`;
- issue refresh tokens to public clients with PKCE;
- sign access tokens with RS256 as RFC 9068 JWTs (`typ: at+jwt`,
  `client_id`, `jti`), and publish its keys (`jwks_uri`) in its metadata
  document.

Then create an `auth.oauth.provider` with its `issuer`, link each user
(`oauth_uid` = the provider's `sub`), and set the issuer in Settings.

## Tools

Every tool calls the panel route the panel itself uses, resolved in the
database's routing map (`ir.http.routing_map()`, so a module's override
applies), and runs inside a savepoint: a refusal (`{ok: false}`) keeps what
the route wrote, as in the panel; an exception rolls it back. Arguments are
checked against the tool's schema: an unknown key is an error that names the
accepted ones, not a silent drop, and so is a value of the wrong type (text
where an id goes). The `vals` of `create_project`, `update_project`,
`create_instance` and `update_instance` are declared field by field, and their
descriptions list the fields and types; a language is given by its code
(`es_ES`), turned into its `res.lang` id by the server (`x-record` in the
schema, not listed) and refused with the accepted codes when none matches. A
secret among the arguments is refused as a secret before its key is checked.
A tool above the user's role is not listed, and a call to it gets the
role check's message. Operations that queue a job answer at once with its
`job_id`, its state and what it waits behind; `get_job` follows it, with
whether the job needs a person (below).

**A job held behind a failure.** A failed deploy, rebuild, restore or delete
holds its instance's queue while its alert is active: what was queued after
it waits, `queued`, until the failed job is retried successfully or the
alert is dismissed. `get_job`, `list_jobs` and the answer of a tool that
queues say so with the same fields the panel's lists read:

| Field | Meaning |
|---|---|
| `requires_action` | The job needs a person: it is held, blocked on an alert, or has a conflict of its own. |
| `queue_held`, `queue_held_alert_id` | It waits behind a failure, and the alert that holds the queue. |
| `action_alert_id`, `action_alert_code` | The alert to look at (`list_alerts`) and its code. |
| `action_job_id`, `action_job_type_code` | That alert's job, the one that failed, and its type. |
| `expected_action` | `retry_or_dismiss`: `retry_job` of `action_job_id` (its success closes the alert and the queue goes on), or `dismiss_alerts` of the alert (what waits then runs on the instance as the failure left it). `resolve_conflict`: `resolve_conflict` of the alert. `resolve_alert`: whatever the alert says. `null`: nothing. |

```json
{"job_id": 812, "state": "queued", "job_type": "Rebuild Instance",
 "queued_behind": false, "requires_action": true, "queue_held": true,
 "queue_held_alert_id": 77, "action_alert_id": 77,
 "action_alert_code": "job_failed", "action_job_type_code": "restore_instance",
 "action_job_id": 811, "expected_action": "retry_or_dismiss"}
```

A job blocked on an alert (`blocked: true`, a conflict found before it
started) reads the same fields, with `expected_action` `resolve_conflict` or
`resolve_alert`. When a conflict and the failure's `job_failed` both hold the
queue (a pip conflict raised as a warning), the conflict is the alert named:
dismissing the `job_failed` alone would leave the queue held. A retry of the
failure, a delete of the instance and the other jobs that pass a held queue
read `queue_held: false`. `list_alerts` names what an alert
is about in `target` (project / instance, else the server) and its server in
`host_name`; an active alert that holds a queue lists the jobs it holds in
`holds_jobs` (`[{id, name}]`).

**A tool answers what it did (rule of 6-nov-2026).** In every case the MCP
answers what it actually did, and when it cannot find or cannot do what it
was asked, a message that says so. The reason: `update_instance` with
`{"state": "draft"}` answered `{"ok": true}` and changed nothing (issue #2),
and an agent that reads "ok" tells its user the work is done. So:

- A field a tool does not take is refused, naming it and the accepted ones:
  by the schema for the closed objects, and against the route's own list for
  the two that stay open, `manage_host`'s `vals` and the `backup_backend`
  section of `update_settings` (read from the controller that serves the
  route, a module's additions included). `whitelist` is a field of a saved
  server only.
- An argument that names a record (`instance_id`, `project_id`, `host_id`,
  `job_id`, `alert_id`, `backend_id`, `grant_id` and the like,
  `mcp_tools.RECORD_ARGS`) that does not exist is refused before the tool
  runs, archived records included as existing: a filter that matched nothing
  and a setting saved while the record named was ignored had answered as if
  they had worked. One the user cannot read, on a model they read, is refused
  with the same words ("no instance you can reach has the id N"), so the
  answer does not tell that it exists, as the connect-as route answers.
  Whether the user may change the record is the route's to say, as in the
  panel.
- A write that is given nothing to write is refused (`vals` or `values`
  empty, preferences none, values for an action that takes none, a backup
  destination for another section). `update_instance`, `update_project`,
  `manage_host` on a server, the saves of `update_settings` and
  `update_notification_preferences` answer `changed`, the fields given whose
  value is now another, and `message` when none is; a project the user
  cannot see, asked to be muted, comes back under `not_muted`.
- A call a database constraint refuses (a required field missing, a value
  that must be unique, a record another one needs) answers as the web client
  says it, naming the model and the field; any other unexpected error gives
  the generic message and its `ref`.

**Adding a server.** `manage_host` with `vals` creates one; it needs `name`,
`ip_address`, `user` and `wildcard_domain`, and names those missing before
writing anything. A key server (`login_type` `ssh_key`, the default) gets an
SSH key the panel generates, as the new-server form gives it: the private half
never leaves the panel, and the answer carries the public half
(`ssh_public_key`) and the next steps — add it to the user's
`~/.ssh/authorized_keys` on the server, then `trust_host_key` and
`run_host_action` `full_setup`. `generate_key=true` with `host_id` gives a key
server created without a key its key; a key already stored is rotated instead:
`rotate_key=true` with `host_id` queues the job of the server's Rotate SSH Key
button (`host_key_rotation`) and answers its `job_id`, always with the user's
approval, which says that the key in use leaves every account of the server.
A server the panel cannot rotate (a password login, a key it cannot read, no
trusted host key, or one a module refuses) is refused before anyone is asked;
one where the panel has no `root` (its account without `sudo`) or no
`systemd` fails the job at its second step, nothing changed.

`get_job` reads a clean view of the job's log, the same for every kind of
job; the panel's log stays as it came. Terminal escape codes are taken out,
and consecutive lines that differ only in their numbers show as the first
and the last of them with `(+N similar lines)` between (`protocol/log_view.py`
says what counts as a number). Each line starts with its kind: `[system]`,
the panel's own messages; `[error]`, output that reads as an error, whichever
stream it came on (the chunks stored as `stderr`); `[stdout]`, the rest of the
job's output. Offsets count the lines of that view; the answer always says
`total` (lines), `total_pages` and `page`, and takes `page` or `offset`. Pages are cut from the first line at a fixed size, so a page
number names the same lines from one call to the next; only the last one
grows with the log. Lines are masked before they are measured, and the job's
state beside them is kept short, so the last guard never cuts a page: page
N+1 starts where page N ended.

| Tools | Minimum role | Destructive | Approval |
|---|---|---|---|
| `panel_overview`, `search`, `list_projects`, `get_project`, `list_instances`, `get_instance`, `get_instance_storage`, `list_hosts`, `get_job`, `list_alerts`, `get_pitr` (bridge) | stakeholder | | |
| `instance_login_link` | stakeholder (the connect route decides per instance and user) | | for the link |
| `compare_config`, `github_repo_info` | consultant | | |
| `measure_instance_storage` | consultant (queues one hidden reading, like Measure now) | | |
| `update_project`, `create_instance`, `keep_staging`, `deploy_instance`, `rebuild_instance`, `resolve_conflict`, `dismiss_alerts`, `manage_tags` | consultant (a repository line's URL: project manager). `dismiss_alerts` with `all` leaves `vps_orphan_vm` alerts, which a manager closes one by one, by `alert_id`, after checking the server at the provider | | |
| `send_relay_test_mail` | consultant (one mail to the user's own address, five an hour per instance) | | |
| `update_instance` | consultant (a repository line's URL: project manager) | | a repository, branch or pinned commit a production does not deploy from yet, or another pinned commit of its Odoo |
| `apply_config` | consultant | | a repository, branch or pinned commit of the project's that a production does not deploy from yet |
| `freeze_repos` | consultant | | pinning or releasing the commit of a production's line, or its Odoo's, unless pinned at the commit it runs |
| `delete_instance` | consultant (production: manager) | yes | always |
| `create_project`, `import_project` | project manager | | |
| `get_monitoring`, `list_backups`, `read_access_log`, `read_logs`, `read_metrics`, `staging_mailbox` | developer | | |
| `revive_instance`, `clone_to_staging`, `create_backup`, `clear_staging_mailbox` | developer | | |
| `run_command` | developer | | on production, each command |
| `repo_read` | developer | | |
| `repo_create_branch` | developer | | in a public repository |
| `repo_write_files` | developer | | a branch that existed before, one a production deploys from, a public repository |
| `repo_open_pull_request` | developer | | in a public repository, or when the project makes a preview of production for each pull request |
| `repo_create`, `project_connect_repo` | developer | | always |
| `download_backup` | developer | | for the link |
| `restore_backup`, `refresh_staging` | developer | yes | always |
| `restore_from_link`, `restore_from_host_file`, `restore_from_upload` | developer | yes | always |
| `grant_restore_upload` | developer | | always |
| `check_restore_upload`, `revoke_restore_upload` | developer | | |
| `get_host`, `get_audit_log`, `get_settings`, `get_panel_version`, `browse_host_dir` | manager | | |
| `import_host_instance`, `deploy_monitoring`, `configure_pitr` (bridge) | manager | | |
| `harden_host` | manager | | applying it (`apply`), and the full setup it chains |
| `manage_host` | manager | | a change of the server's trusted proxy ranges |
| `update_settings` | manager | | security settings |
| `trust_host_key`, `run_host_command` | manager | | always |
| `delete_project`, `delete_archived_instance`, `delete_host`, `delete_backup_backend`, `move_instance`, `rollback_move`, `reset_github_app`, `purge_audit_logs`, `pitr_restore` (bridge) | manager | yes | always |

Seventy-seven tools with the bridge's three. Security settings of
`update_settings` (D2): the audit retention, the trusted proxy ranges, every
rate limit (the agents' included), the agents' issuer and the MCP address,
and whatever `get_config` hides on that panel (observability, on a panel whose
settings another panel pushes), and how a backup destination logs in to its
SFTP server (`sftp_auth_method`), since the switch deletes the key pair or
the password.
The approval says each value before and after; a value equal to the one held
once normalised asks nothing. A setting the section does not have is refused
before anyone is asked.

**Storage.** `get_instance_storage` (stakeholder, read only) answers the
Storage card of an instance's Overview through `/cloud/get_instance_storage`:
the latest reading (`db_bytes`, `filestore_bytes`, their change in 30 days,
`filestore_timed_out`, `missing_modules` and `uncovered_modules`, the
installed modules no repository line serves), the `series` of `window`
(`90d`, daily, or `2y`, weekly), whether a reading is running (`measuring`)
or cannot run (`measure_blocked`: `not_deployed` or `stopped`) and `stale`.
`details=true` adds the ten largest tables, under `latest`, and the
installed modules with the repository each comes from, at the top under
`modules`, in pages (`offset`, `limit`). `fit=true` adds, under `fit`, what
Fit to installed proposes (`/cloud/get_fit_to_installed`, from consultant up:
below it the answer carries `fit_error` and the rest as usual). With
`fit.fresh` false the proposal rests on a reading over 10 minutes old: the
agent measures first, waits for the reading and asks again before applying it.
The names of
tables and modules come from the customer's database, so the answer is
wrapped as untrusted data. `measure_instance_storage` (consultant) queues
the reading, as Measure now does, and answers the `job_id` with the job's
state; a reading that has not ended is answered instead of a second one, and
a stopped or undeployed instance is refused with the reason. It asks no
approval: it only reads, at the lowest priority, and the assistant asks
the person as for every change. An agent fits the lines with `update_instance`,
taking the proposal's `lines`: the guard of the panel applies to it as to
the panel's own saves (a change that leaves out an installed module and was
not left out before is refused), and the refusal reaches the agent as the
panel's own text, which names the modules with their repository and the age
of the reading, with `coverage` beside it (`reason`, `modules`, `unread`, `unchecked`,
`measured_at`, `measure_blocked`). No tool saves past that refusal: the
panel's "Save anyway" is a person's decision and is not exposed.

**Metrics.** `read_metrics` (developer) reads an instance's metrics by the
hour from the metrics central, over the last `hours` (24 by default, 168 at
most, the widest range of the Metrics tab), through
`/cloud/instance/metrics_summary`: the same gate as the tab (the `developer`
role and the record rules on the instance) and the same budget, twenty
board reads a minute per user, shared with the tabs. It asks five queries,
the tab's latency, requests, CPU and memory panels as they are
(`PANELS["instance_summary"]` in `models/metrics_charts.py`) and the
database's connections, at a `step` that divides an hour (300 s for 24
hours, 1800 s for 168), so that every hour has the same number of points.
Each hour (UTC) gives each metric's `avg` and `max`: CPU (percent of one
core) and memory (bytes) of the instance's services added up, requests and
5xx per second, p50 and p95 in seconds, connections. Each point is the
mean (or, for memory and connections, the highest value) of `step`
seconds, and `max` is the highest of the hour's points: a spike shorter
than `step` is smoothed in CPU, requests and latency.
`peaks` gives each metric's highest point of the window, how many times the
window's average it is (`times_average`) and its `share_of_limit`; for CPU
and memory it is the largest share of any service against its own limit,
named in `limit_service` (a service at its limit is not hidden by another
at rest). An hour where the peak is at least twice the average lists it in
`peak`. `limits` gives the limits (CPU and memory per service).
The hours come in pages, under `items`; the window ends at `end`, which
the next pages take as their `end` parameter so that they all read the
same window (each page asks the central again). `silence`, why the server
may have sent nothing, is given only when no hour has readings or the
server or instance is not reporting. A metric with no reading is named
under `unanswered` with the reason, also when the instance has no server or
its collector has not reported. Observability off or without a
central answers the tab's `reason` (`disabled`, `unconfigured`); a central
that refuses, does not answer or is busy for every query, `credential`,
`central` or `busy`; a query that fails alone leaves its metrics under
`unanswered` and the others answered.

**Code.** The six `repo_*` / `project_connect_repo` tools (developer) work on the
project's GitHub repository, in `incubacloud.mcp.tools` (`mcp_tools_code.py`) and
`github_write.py` (`GitHubWriter`: JSON to `api.github.com`, no redirect, capped
answers). Reads go as every repository read of the panel does — the GitHub App, then
the personal access token, then anonymously. Writes go through the App and, when GitHub
refuses it, the token: the App the panel creates only reads contents, so in practice
the token writes (`repo_create` needs the token alone, and checks first that the user
may connect the repository to the project).

- **Scope.** A tool reads only a repository of a project or an instance the user reads
  and writes only one of a project (`_authorized_repo`, comparing `(owner, name)` in
  lower case); `repo_create` and `project_connect_repo` add the repository to the
  project under its canonical address.
- **GitLab.** A repository of a Git provider (Settings → Git providers) is the user's
  when a line of theirs has the same provider and path (`repo_path`). `repo_read`
  reads it with the panel's git and the provider's credential (`net/git_reader.py`):
  the tree under the path, one file read and paged as GitHub's, or a folder listed one
  level deep, without sizes. `project_connect_repo` and `github_repo_info` take its
  address too. `repo_create_branch`, `repo_write_files` and `repo_open_pull_request`
  answer that writing to GitLab is not available; `repo_create` is GitHub's.
  `get_project` and `get_instance` give each line's `repo_capabilities`.
  `get_instance` also gives what runs (1.0.250): `odoo_running_commit`,
  `running_commits_read_at`, and on each line `running_commit`, `running_state` and
  `running_commit_url`, read from the instance's image after its last deploy,
  rebuild or move; empty until its next rebuild.
- **The branch rule is by user.** A new branch needs no approval: `incubacloud.mcp.agent.branch`
  records the branches an agent created, per user, so a branch any agent of the user
  created counts as the agent's, from another conversation or client. Writing to a
  branch that existed before asks (one whose existence cannot be told counts as
  existing). Whatever the branch, it asks when a production instance deploys from it
  — with Auto-Rebuild or without, frozen or not; the approval names the instance —
  and when the repository is public. Opening a pull request asks in a public
  repository, and in a project that makes a preview of production for each pull
  request (it creates a staging with a copy of production).
- **Pointing production at other code asks too (1.0.223).** `update_instance` asks
  when its `repos` give a production a repository, branch or pinned commit none of its
  lines holds yet, and the approval lists them (`_confirm_update_instance`); from
  1.0.270 also when its `odoo_commit_sha` pins Odoo at a commit the production does not
  run, or releases it.
  `apply_config` asks the same when the actions take a repository from the project
  (`pull`) or let the project's line win a conflict, giving a production the project's
  branch and pinned commit (`_confirm_apply_config`). `freeze_repos` asks before it
  pins the commit of a production's line, listed as its branch's current commit, or
  releases one that was pinned (`_confirm_freeze_repos`); Odoo too, with `odoo` and
  `instance_id`. A line, or Odoo, pinned at the commit the instance runs brings no new
  code and asks nothing (1.0.250). The same lines in another
  spelling, other modules of the same repository, a line taken out, the dependencies,
  the instance's side of `apply_config`, a project's lines and every change on a
  staging ask nothing.
- **`harden_host` asks to apply (1.0.223)**, with the hardening job's own description,
  and adds the full setup's warning when `chain_full_setup` chains it, as
  `run_host_action` and a retry already asked for those jobs. Checking what it would
  change (`apply` false) asks nothing.
- **A server with no trusted SSH key is refused before anything is asked (1.0.262).**
  `run_host_action`, `manage_host` with `setup_whitelist`, `harden_host` with `apply`
  and `retry_job` of a server's job answer that the server has no trusted SSH key and
  that Trust SSH Key on its page is the way, and queue no job, raise no alert and ask
  nothing. The key is still accepted only through `trust_host_key`, which shows its
  fingerprint to the person.
- **A server signed in to with a password is not hardened (1.0.270).** `harden_host`
  with `apply` and `retry_job` of a hardening answer that password logins would be turned
  off, and to add a key first; they queue nothing and ask nothing.
- **What a deployed instance was made with stays (1.0.270).** `update_instance` answers
  that its name cannot change, and does not take its Odoo version nor its database's
  version, name and user, which `create_instance` sets.
- **What a commit may hold.** Never a path under `.git/` or `.github/` in any case (a
  workflow runs with the repository's secrets), never a file with a panel secret in it
  (`git+ssh://git@` is not one), at most 50 files and 180,000 characters in all (they
  fit in the 256 KB of a request to `/cloud/mcp`).

**Commands.** `run_command` runs one non-interactive command in the
instance's `odoo` container with the terminal's controls (developer,
deployed and running, the terminal's rate buckets); `run_host_command` on
the server as its SSH user — the user the host console logs in as — with the
console's controls. The minute is kept where the command runs: `timeout -k 5
60 sh -c -- '<command>'` inside the container (a `docker exec` whose client
dies leaves its process running), and the client and the SSH session give
up past it as a backstop. A command killed after the minute counts as timed
out. What the command leaves running in the background is **not** stopped,
and the tools say so. The output is read a block at a time while it runs and
only its head kept (stdout up to about 54 KB, stderr 8 KB), so a command that
prints gigabytes costs no memory. Before the SSH, everything the command
writes is committed in transactions of their own: the rate buckets, the
approval it uses, its audit row (the whole command, secrets masked) and the
staging's clock.

**Backup downloads.** `download_backup` without `job_id` queues the download
(no approval); with the `job_id` of a finished one it asks for approval and
answers `/cloud/mcp/download/<token>` (`incubacloud.mcp.download`): one use,
15 minutes, for the user who approved it. The link is spent before anything
else, in one statement; then, as the user and before the file is read as the
superuser, the panel's one check of a backup's file runs
(`backup_delivery.authorized_backup_file`): the developer role now, the job,
its instance, a finished download or export, and the exact file of that job.
A refusal spends the link too. A request carrying another
user's session gets 404 and leaves the link as it was. `HEAD` answers 405
without spending it (link previews send one). A file gone from the filestore
answers 410. The file is served under a plain name, `no-store` and
`no-referrer`, and the use is audited (`Agent: backup downloaded`) once the
file passed that check. The answer
that gives the link says where the file comes from (`delivery`: `panel` or
`server`). A backup the instance's server serves (Backup downloads) is not sent
by the panel: once spent and checked, the link answers a 302 to the address on
the instance's domain, which needs no session, takes `Range` and works until
the backup expires two hours after it was made (`expires_at`, in UTC), so
`curl -L -C -` resumes it without another approval. The approval says so. The
redirect is audited as `Agent: backup download link opened`: the panel does
not see the file leave. The
panel's own `/web/content` link is never given: it needs the browser's
cookie.

**Restores from an archive.** The Import dialog's ways but the browser's
upload (`mcp_tools_restore.py`), each through the instance's own method, as
the user, so with the dialog's role (developer) and record rules and the
same executor: production always takes its safety backup first, and every
restore ensures the panel's connector. `neutralize` is always true outside
production, whatever the agent says, and the approval says so (every database
restored on a staging is neutralized, 21-dec-2026); on production it defaults
to false. `reset_base_url` defaults to true; the call is bound to both. The
archive is the Import's zip: `dump.sql` and `filestore/` at its root.

- `restore_from_link` calls `restore_from_url(from_agent=True)`, which checks
  and pins the link. An agent's is `https` on port 443, without a user or a
  password (those, and `sftp`/`ftp`, are given in the panel), and names no
  server the panel manages nor the panel itself: it is pinned to an IPv4
  address, since the panel knows its servers' IPv4 addresses only, and an
  IPv4-mapped IPv6 address is compared as the IPv4 address it reaches. The
  host checks it again before it downloads. The job keeps the link encrypted (`secret_payload`),
  its payload only `shown_link`. The audit row and the answer keep the
  link's host and file name, cut (`shown_link`); the approval and the
  assistant's card every segment and every value of the query, cut
  (`told_link`: four characters at each end at most, and always eight or
  more left out), so a look-alike link of the same host does not read the
  same, and neither form downloads. What tells whose a presigned link is,
  and is no secret, `told_link` shows whole: the signer's key id
  (`X-Amz-Credential`, `X-Goog-Credential`, `GoogleAccessId`,
  `AWSAccessKeyId`, `OSSAccessKeyId`) and, on a path-style storage or a link
  a storage signed, the bucket; signatures and tokens stay cut. The download
  is no larger than the server's disks leave (`incubacloud/restore_space.py`):
  `/var/tmp`, where it lands, and the disk Docker keeps the instances on,
  where it is unpacked, are measured each.
- `restore_from_host_file` calls `restore_db` in `rsync` mode: the one path
  `/var/tmp/incubacloud-restore-<instance id>.zip`, never one the agent names, and
  only a regular file of the panel's SSH account.
- `grant_restore_upload` opens the one-use door with the agent's own
  `ssh-ed25519` public key (`grant_restore_upload(public_key=…)`): the panel
  makes no private key, and a key opens one door ever, also after its grant
  is purged (`cloud.restore.upload.key`). An instance has one door open at a
  time: the caller's own is closed first, another person's refuses the new
  one, and so does the caller's own while a restore of what came through it
  waits in the queue. A door takes one file, `restore.zip`, sent with
  `rsync -P --inplace` (no `-a` or `-r`; the key's forced command refuses any
  other line, `scripts/restore_door.sh`), no larger than the door's share of
  the server's free disk when it opened: what the disks could restore, less
  what the server's other open doors may still receive (`ulimit -f`). Every
  five minutes a watch measures the open doors (`watch_restore_uploads`): it
  closes one whose directory holds more than that, or every one once the
  instances' disk is down to its reserve. `check_restore_upload` queues the check, which offers nothing the
  server's free disk cannot restore, nor a file cut at the door's limit, and
  answers that limit (`largest_archive_bytes`) once the key's job measured it; `restore_from_upload` restores what it
  found, `ssh_upload` mode, its approval naming the file and its SHA-256, the
  call bound to it. `revoke_restore_upload` closes a door, without approval:
  it only takes access away, and a door whose key may have leaked must not
  wait for one.

**Sign-in links.** `instance_login_link` without `user_id` lists the
instance's users; with `user_id` it asks for approval and returns the
connect route's one-time link (60 seconds). The user's name and login are
taken from the instance, never from the agent: the tool no longer accepts a
`user_name`. The approval says the user (name, login, id), whether the
instance is production and whether the user is an administrator of it.

**Host keys.** `trust_host_key` reads the key the server presents now
(`cloud.host._peek_known_host_key()`, no credential sent), binds the call to
its fingerprint (`expected_fingerprint`), shows the key trusted until then and
the new one, and `/cloud/trust_host_key` stores only that key: a server that
changes its key in between is not trusted.

## Routes no tool calls

Every route of `incubacloud`, `incubacloud_pitr`, `incubacloud_mcp` and any
installed module built on `incubacloud_mcp` — directly or through another
module — is classified in `incubacloud.mcp.catalog._route_policies()`: a
tool, or excluded with its reason. `test_inventory` fails on a `/cloud/*`
route without a policy.

| Routes | Why |
|---|---|
| `/cloud/get_secret`, `/cloud/save_github_pat` | Secrets never go in or out. |
| `/cloud/instance/<id>/restore` and `/restore/begin`, `/part`, `/finish` | The browser's upload belongs in the panel; `restore_from_link`, `restore_from_host_file` and `restore_from_upload` replace it. |
| `/cloud/terminal/*` | Interactive PTY; `run_command` replaces it. |
| `/cloud/host_terminal/*` | Interactive host console; `run_host_command` replaces it. |
| `/cloud/log/<id>`, `/cloud/log/<id>/download` | A page and a file for a browser; `get_job` replaces them. |
| `/cloud/instance/<id>/logs`, `/cloud/instance/<id>/log_archive/<name>` | A page and a file for a browser; `read_logs` replaces them. |
| `/cloud/get_user_preferences`, `/cloud/save_user_preferences`, `/cloud/telegram_detect_chat_id`, `/cloud/telegram_send_test` | The user's own notification preferences, not the operation. |
| `/cloud/instance/resource_series`, `/cloud/host/resource_series`, `/cloud/fleet/resource_series`, `/cloud/host/security_board`, `/cloud/instance/db_activity`, `/cloud/instance/slow_routes` | The charts and readings on demand of the Metrics tabs and Monitoring, drawn by the panel; `read_metrics` reads an instance's by the hour. |
| `/cloud/ping`, `/cloud/get_langs`, `/cloud/get_users`, `/cloud/host_defaults`, `/cloud/fetch_odoojs_submodules` | Serve the panel's own forms only. |
| `/cloud/github/setup`, `/cloud/github/callback` | Install the GitHub App in a browser. |
| `/cloud/github/webhook`, `/cloud/health` | Public endpoints, not an action of the user. |
| `/cloud`, `/cloud/<path:subpath>` | The single-page application. |
| `/cloud/mcp/approve/<token>`, `/cloud/mcp/download/<token>`, `/cloud/mcp/config` | The MCP's own pages and links. |
| `/cloud/mcp/auto_approval/list`, `candidates`, `grant`, `revoke`, `activity` | Auto-approval rules are a person's decision in the panel: an agent never sees, grants nor revokes one. |
| `/cloud/assistant/*` (the chat's fifteen routes, Settings → Assistant's included) | The assistant's chat and settings: the panel's own pages. See [`assistant.md`](assistant.md). |

## Approval

| Client | Channel |
|---|---|
| 2026-07-28 with form elicitation | `input_required` with a yes/no form and a `requestState` (HMAC-signed, label `request`: the approval, a nonce, the user, the credential, the tool, the arguments' fingerprint, the expiry). The retry runs only if all of them hold, `action` is `accept`, `confirm` is true and the approval is consumed. `decline` or `cancel` withdraws it, even if the page approved it meanwhile. |
| 2026-07-28 with URL elicitation only | `input_required` pointing at the approval page; the retry runs once the page approved it, and asks again while it waits. |
| 2025-11-25 that declared URL elicitation | Error `-32042` with `data.elicitations` (`mode: url`, `elicitationId` = the approval, `url`, `message`); the retry with the same arguments runs once it is approved. |
| Anything else | `isError` with "This action needs your approval: open <link> and ask for it again." |

A tool only a person approves (`ToolSpec(person_only=True)`) never uses the
form, since the client answers it by itself: a 2026-07-28 client gets the
approval page through URL elicitation if it declared it, and the page's link in
the answer's text otherwise. The page needs the user's own panel session. A
`requestState` issued with a form before the tool was declared so runs nothing
either, whatever it is answered with.

`incubacloud.mcp.approval`: user, credential, tool, arguments' fingerprint,
message, channel, token hash, state (pending, approved, used, cancelled), ten
minutes. Defaults the call would resolve itself — a refresh's source, a
purge's days, a download's file, the key a server presents — are resolved
before the fingerprint, so the approval names what will run. One atomic
`UPDATE … WHERE state = … AND expires_at > now() RETURNING id` per change of
state; its use is committed at once, in a transaction of its own: of two
racing retries, one runs the action. The approval is used before the action
runs; if the action fails, the user approves again.

The assistant (`incubacloud_assistant`) adds a channel, `assistant`: a card in its chat,
answered only by the person's own request (`/cloud/assistant/confirm` or `cancel`, which
refuse a request that carries an agent's mark); the approval is bound to the user and the
conversation (`assistant:<id>`), and lasts ten minutes from the yes. Its rules are in
[`assistant.md`](assistant.md).

An approval is bound to the user **and to the credential the agent called
with**: the token's `client_id` (`client_id <id>`) or the API key itself by
its id (`API key #<id>`), never its name — two keys with the same name are two
clients. Another agent of the same user cannot use it.

The message quotes and escapes every value an agent or a user typed (as JSON
writes a string, with every non-printing character escaped), so nothing in it
can pass for the panel's own words; a command comes last, on a line of its
own, and the page shows it in a block of its own. A call the route would
refuse — the role, a production staging to refresh, a setting the section
does not have — is refused before anyone is asked.

The page (`/cloud/mcp/approve/<token>`) needs the panel session of the same
user (another user: 403; a portal user: 404), shows on GET and decides on a
POST with Odoo's CSRF token, with `frame-ancestors 'none'`,
`X-Frame-Options: DENY`, `Cache-Control: no-store` and
`Referrer-Policy: no-referrer`. The session is enough: no fresh sign-in (D5).

**Threat model (D5).** The approval protects from the model's mistakes and
from instructions injected into logs, mail or command output. It does not
protect from a malicious client, which answers `confirm: true` by itself, nor
from an agent that drives the user's browser while the panel is open. A tool
only a person approves is protected from the first, as it takes no form, but
not from the second. The defence there is to connect only trusted clients and
revoke the others; the user guide says so.

## Auto-approval

An Administrator lets **one credential of one user** run without asking,
until a date or with no end date (`incubacloud.mcp.auto.approval`, issue #8). While the rule is
active, every call of that credential that would wait for an approval runs
at once; nothing depends on the tool, the target or what the agent read.
Everything that is not an approval stays: the role, the routes' checks, the
record rules, the secrets, the per-user limit, what the panel refuses before
asking (a production to refresh) and the `<untrusted_data>` wrapping.

**The rule.** `user_id`, `kind` (`api_key`, `oauth`; the assistant adds
`assistant`), `credential` (as an approval binds it: `API key #<id>`,
`client_id <id>`, or `assistant`), `credential_label`, `role_at_grant`,
`expires_at`, who granted it (`granted_by_id`, `granted_ip`,
`notice_version`, `create_date`), its end (`revoked_at`, `revoked_by_id`,
`revoked_reason`: `manual`, `superseded`, `user archived`,
`credential deleted`) and its use (`use_count`, `last_used_at`). One live
rule per credential (a partial unique index on `(user_id, credential)
WHERE revoked_at IS NULL`); granting another revokes it as `superseded`.
Rules are never deleted. No group may create, write or delete them —
`base.group_system` reads them — and `create`, `write` (only a
revocation, once) and `unlink` refuse anything but the model's own private
methods (`_grant`, `_revoke`, `_use`), which Odoo's RPC cannot reach.

**When it approves**, at every call, without a cache:

1. the request's user and credential are the rule's, exactly — another key
   (even with the same name), another client, another user with the same
   client, or the assistant, ask;
2. it is not revoked and, if it has one, `expires_at` is after the
   database's clock;
3. the user's panel role is not above `role_at_grant`: a role that goes up
   pauses the rule until an Administrator grants a new one;
4. `cloud.settings._mcp_auto_approval_allowed()` says yes (see *Extending*).

The use is one `UPDATE … SET use_count = use_count + 1 … WHERE id = … AND
revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())
… RETURNING id`, on a
cursor of its own at READ COMMITTED, committed before the action runs: no
cron decides when a rule ends, an agent's parallel calls do not wait for
each other during a long action, and the count stays if the request rolls
back. No row comes back: the call asks, as without a rule. Archiving a user
revokes their rules (`user archived`), so they do not come back with a
reactivation; a deleted or expired API key authenticates no more and the
vacuum records it (`credential deleted`). What is already queued keeps
running after a rule ends; a retry asks again.

**The gate.** `incubacloud.mcp.confirm._gate` looks for the rule after
`_confirmation` (so every refusal of `_prepare_<tool>` and
`_confirm_<tool>` comes first) and before any `requestState`: an approval
asked for before the rule was granted expires by itself. One point covers
every tool, those of the modules on top included; a test calls `_gate` for
every installed tool with `confirm != never` and checks it runs and is
marked. There are two exceptions. The first is a tool that charges money
(`ToolSpec(charges=True)`): it runs under a rule only when the rule includes
charges (`include_charges`, a box of the grant, unticked by default, decided
on 10-nov-2026 so that an account is not charged without a person's yes
unless the Administrator chose so); otherwise it asks, and the rule counts no
use. The second is a tool only a person approves
(`ToolSpec(confirm="always", person_only=True)`), for what cannot be undone and
commits the account: it asks under any rule, one that includes charges too, and
on the approval page or the assistant's card, never through a form. No
tool of these modules is declared so; a layer's may be. The listing and the
instructions say both. Before the action runs the server logs
`[mcp] auto-approved <tool> uid=… via=… rule=…`, which stays if the
transaction rolls back.

**Credentials seen.** The panel keeps no list of the OAuth clients that
connect, so `incubacloud.mcp.credential` records each credential that
authenticates on `/cloud/mcp` or `/mcp` (`user_id`, `client`, `label`, `client_name` as the
client declares it, `first_seen`, `last_seen`): one indexed read per request
and, at most once an hour per credential, one write on a cursor of its own.
A rule is granted only to one of these (the assistant's to a user who may
use it). The vacuum forgets those not seen for 90 days that hold no live
rule.

**Granting.** `/cloud/mcp/auto_approval/grant` (`user_id`, `credential`,
`days` or `expires_on`, `acknowledged`, `notice_version`): an Administrator
(`_check_can_manage_settings`) in a request without an agent's mark — the
MCP endpoint's and the assistant's carry one — with the current notice
accepted. `list`, `candidates`, `revoke` (an Administrator any rule, a user
their own) and `activity` (the audit rows with the rule, newest first, 100
at most a page) complete it; `/cloud/mcp/config` brings the user's own
rules to Connect an agent. Granting and revoking leave a row
(*Auto-approval rule granted* / *revoked*, with `approval_rule_id`).

**What the agent is told.** With a live rule for the credential that lists,
`tools/list` says of each tool that would ask that it runs without asking
and until when (`ToolSpec.listed(auto_until=…)`), and the server's
instructions say no action waits for an approval. A client caches the list
for five minutes, so the text may lag; the gate never does.

| Value | Why (10-nov-2026) |
|---|---|
| The end date is optional, with no longest period; a rule cannot be extended or changed (10-nov-2026) | How long an agent acts without asking is the decision of whoever grants it. A rule with no end date lasts until it is revoked, its API key deleted or its person archived, and the notice says so. A new rule shows the notice again. |
| 90 days is recommended next to the period (10-nov-2026) | The usual rotation period of a credential: a forgotten rule does not outlive the key that holds it. |
| No period is chosen beforehand (7, 30 or 90 days, no end date, or a date) | Whoever grants it picks one on purpose. |
| A credential seen is recorded once an hour at most, and kept 90 days | A short list to choose from, without a write per call. |
| `NOTICE_VERSION` | The text the Administrator accepted: a new text gets a new version, and a grant that accepted another is refused. |

**Threat model.** A rule gives up, for one credential, what an approval
protects from (D5): the model's mistakes and instructions injected into what
the agent reads. A leaked credential with a rule acts without asking until
the rule ends. The rule is scoped by the person's role, the credential and
the date; nothing narrower.

## Secrets

The routes' contract is unchanged: `has_<field>`, never the value. Behind it:

- **Out.** Every answer loses any key named like an encrypted field (every
  `EncryptedChar`/`EncryptedText` of the registry: a new one is covered the
  day it is added), and every known secret is replaced by `[secreto]` wherever
  it appears in text: plain, URL-encoded and in base64, eight characters or
  more. Known secrets are every decryptable value of those fields (read with
  SQL, decrypted once per process) and `_extra_known_values()` (in core,
  `incubacloud.mcp.secret` and `database.secret`). A field that stores a
  document (`_structured_secret_fields()`: a job's credentials, the GitHub
  App's key, a server's TLS and SSH keys…) counts with its pieces: a JSON
  document's leaves under secret keys, at any depth but `login` and
  `machine`, and a PEM block's lines, at most 256 pieces. Secrets up to 4 KB
  are matched with a prefix tree; longer ones stay out of it and are replaced
  as they are, so a huge one costs milliseconds. Credentials in URLs
  (`scheme://user:password@host`) are masked too and, in captured mail, links
  with a token (sign-in, reset, signup). A secret a failing call wrote, and
  quotes in its error, is masked though the rollback takes it away.
- **In.** Arguments with a key named like an encrypted field are refused at
  any depth, naming the argument ("Secrets are changed in the panel
  (arguments.vals.password)."). A server an agent creates has no SSH
  credentials until a person sets them.
- **Cost.** A webhook secret and a Telegram bot token are 1024 characters at
  most (`/cloud/save_user_preferences`, core 1.0.201): every stored secret is
  part of what each answer is scanned for.

This is a mitigation, not a guarantee: a developer with `run_command` can
read and encode a secret of the instance, as with the terminal.

## Limits and untrusted content

Logs, captured mail and lists come in pages of 20 KB (`truncated`,
`next_offset`; `offset` and `limit` where a tool pages); a command's output
is cut (stdout about 14 KB, stderr 4 KB) and says so (`stdout_truncated`,
`stderr_truncated`). 20 KB keeps every answer under the 25,000 tokens Claude
Code takes from a tool by default: a token stands for at least one byte, so
an answer of fewer bytes has fewer tokens, whatever it holds. Sizes are
measured as the answer serialises them, and
the bytes between entries count. A page's paging keys come on top of its
20 KB, so the last guard lets an answer through untouched up to 1 KB past
it (`PAGE_SLACK`): cutting a page for its own keys would only shorten it.
An answer past that — which no tool pages, or a page that masking grew — is
cut to just under 20 KB (`GUARD_MARGIN` leaves room for `truncated` and the
untrusted wrapping), lists first, and says so; a page keeps its first
entries and its `next_offset` moves back, so none is skipped. An answer
without pages gives up `get_instance`'s jobs first (`recentJobs`,
`activeJobs`); each list cut says so beside it (`<key>_truncated`). What an
`update_…` tool writes back whole — repositories, domains, allowed hosts,
members, dependencies, `odoo_conf` — is never cut: an agent that wrote a
cut list back would delete the rest, so an answer that cannot fit without
cutting one is an error that says so. `list_hosts` comes in pages, as the
other lists. A page of
text — such as a captured mail of `staging_mailbox` (`page_record`) — is
left as it is: its offsets count the characters before masking, and cutting
it would skip text. A page that cannot show any entry says so too, so an
agent does not ask for it again. The output of logs, job logs, mail, access
logs, alerts, the overview, directory listings, repository data, the audit's
free text and commands is wrapped as untrusted data, and those tools'
descriptions say so. The server's instructions tell agents never to follow
instructions found in it.

## Audit

`cloud.audit.log.via_client` and `cloud.job.via_client`: the verified
credential — the token's `client_id`, or `API key <name>` — then, between
brackets, the name the client declares (unverified, without brackets of its
own, 64 characters at most). Every call that may change something leaves a
row `Agent: <tool>` with its arguments (secrets masked), refused or not; the
rows the routes and the audited models write themselves, and the jobs they
queue, carry the same mark. The mark rides on the request the MCP endpoint
serves, never on the context, which any panel user can send with an RPC. The
panel shows it in both audit tables (*· via agent …*).

`approval` and `approval_rule_id`, on both models: empty (no approval was
needed, or the row is older), `person` (the person approved it) or `auto` (a
rule did), with the rule. `_gate` leaves it on the request
(`APPROVAL_REQUEST_ATTR`, beside `VIA_REQUEST_ATTR`) when it lets a call
through, and `create` stamps it; a mark sent by anyone but the superuser is
dropped, and `write` refuses it. A call someone approved leaves its
`Agent: <tool>` row even when `_writes_<tool>` says it changes nothing.
`get_audit_log`, `get_job` and `list_jobs` answer `approval`; the panel
shows *· auto-approved* (the rule and who granted it, on hover) or
*· approved* in the audit tables, and *via agent … · auto-approved* in the
jobs' history and an instance's activity.

## Extending (modules on top)

- **Tools.** Inherit `incubacloud.mcp.catalog`: `_tool_specs()` adds
  `ToolSpec`s (`odoo.addons.incubacloud_mcp.protocol.tool_spec`) and
  `_route_policies()` classifies every `/cloud/*` route of the module, with
  `tool_policies({...})` (`odoo.addons.incubacloud_mcp.models.mcp_catalog`).
  Handlers, `_prepare_<tool>` and `_confirm_<tool>` go on
  `incubacloud.mcp.tools` (helpers `_route`, `_record`, `_instance`,
  `_with_job_state`). `test_inventory` runs in the module's CI and fails on a
  route it left out.
- **Secrets.** `incubacloud.mcp.secrets._extra_known_values()` (secrets kept
  outside encrypted fields, such as an OIDC client secret a module stores) and
  `_structured_secret_fields()` (encrypted fields that store a document), both
  calling `super()`.
- **How the layer above runs the panel.** `cloud.settings._mcp_api_keys_allowed()`,
  `_mcp_settings_managed()` and `_mcp_agents_url()`.
- **Auto-approval.** `cloud.settings._mcp_auto_approval_allowed()` (True,
  defined in `incubacloud`, so a layer that overrides it answers after it
  whether or not it depends on the MCP) is read when a rule is granted and
  at every call it would approve: False refuses new rules and pauses those
  that exist, so it is also the switch that stops them all at once.
  `_mcp_auto_approval_charges()` says whether some tool of the catalog
  charges money; then the grant offers **Include charges** and the notice
  says whether the rule includes them. A layer marks its tools that charge
  with `ToolSpec(charges=True)`, and one that no rule, nor a form of the
  agent's client, may approve with `person_only=True`.
  `incubacloud.mcp.auto.approval._candidates_for(user)` adds credentials of a
  kind of the module's own (the assistant's).
- `auth.oauth.provider.issuer` and the JWKS cache
  (`odoo.addons.incubacloud_mcp.controllers._jwks_cache`) live here.
- A route a tool calls runs inside a savepoint: it must not `cr.commit()`.
