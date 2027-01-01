# RB-15 — Bump the doodba template pin

**Severity:** planned maintenance · **When:** you decide to adopt a
newer `doodba-copier-template` release for the instances' deploys.

Every instance deploy runs `copier copy` against the template pinned by
**Settings → Doodba template version** (`copier_template_ref`,
currently `v10.0.8`). Pinning means upstream improvements arrive when
*you* run this runbook — never as a surprise inside an instance's deploy.

> **Also re-check the odoo service's `command`.** The compose override
> replaces it to add `--logfile`, so it repeats whatever the template
> puts there: none in `prod.yaml` (the image's CMD) and
> `--workers=3 --max-cron-threads=1` in `test.yaml`. If the candidate
> tag changes either, update `ODOO_COMMAND_PROD` / `ODOO_COMMAND_TEST`
> in `deploy_instance_executor.py` — otherwise staging silently keeps
> the old worker settings. Staging's cron thread is the exception: it
> goes in the Odoo conf (`_conf_content`), never on the command, so that
> a neutralized copy's Odoo can run without scheduled actions while its
> modules update.

> **And the `db` service's `CONF_EXTRA`.** The override replaces the
> template's whole `CONF_EXTRA` with the memory settings sized to the
> database's limit (`_db_conf_extra`, since core 1.0.212); in v10.0.8
> its only line is `work_mem = 512MB`. If the candidate tag adds lines
> to it (`grep -A3 CONF_EXTRA /tmp/render-check/*.yaml` after step 2),
> the override drops them silently: add what still applies to
> `_PG_MEMORY_SHARES` or to the override in the same release.

## 1. Pick the candidate tag

```bash
git ls-remote --tags https://github.com/Tecnativa/doodba-copier-template \
    | tail -5
```

Read the release notes between the current pin and the candidate.
Anything touching `prod.yaml`, Traefik labels, the backup service or
the answers schema deserves extra attention in step 2.

Add its line, the tag and its commit, to the list in
`incubacloud/scripts/lib/template_pin.sh` (for an annotated tag, the
commit of its `^{}` line, not the tag's own object). A tag in the list
is always rendered from its commit; one that is not is rendered from
wherever it points that day, and the job's log says so
(`… is not a release this panel knows the commit of`). When the bump
also moves the setting's default, `test_export_template_ref` fails until
the line is there.

## 2. Sandbox render with the real answers

Render the candidate locally with the exact answers shape the deploy
executor emits (`deploy_instance_executor._build_answers`). A minimal
data file needs: project fields, `odoo_version`, postgres block,
`domains_prod` (one plain entry and one redirect), the smtp block and
the backup block.

```bash
copier copy --defaults --overwrite --trust \
    --vcs-ref vX.Y.Z \
    --data-file answers.yml \
    gh:Tecnativa/doodba-copier-template /tmp/render-check
```

Then verify, at minimum:

- exit code 0 and `_commit: vX.Y.Z` in `/tmp/render-check/.copier-answers.yml`;
- every **non-secret** answers key is recorded in
  `.copier-answers.yml` (a key that disappears means the question was
  dropped upstream — the executor must be adapted first);
- domains and redirects appear in the Traefik labels of `prod.yaml`;
- the backup service carries the rendered `DST`.
- the Odoo routers still follow the scheme the login routers copy
  (`DeployInstanceExecutor._login_router_labels`): names
  `<project>-<version>-<prod|test>-<suffix>-<index>`, a `-secure` twin
  with the TLS labels, service `<key>-main`, the `/web` router at
  priority 10 with the `buffering`, `compress` and `forbid-crawlers`
  middlewares (plus `addSTS`/`forceSecure` when TLS is on, `whitelist`
  with a CIDR list). If the template changes any of it, adapt the login
  routers in the same release: a mismatch does not break the site —
  Traefik drops the login router and the login falls back to the
  template's own — but the login limit is lost until then.
- a series with `postgres_beyond_template` (8.0 to 10.0 on PostgreSQL 12)
  still renders, its deploy and its `copier update`, with the copier
  settings file `_odoo_versions.copier_defaults` gives it: the template
  must still check `postgres_version` against `pg_per_odoo[odoo_version]`
  with `oldest` and `latest`, and render the backup service on 12.

## 3. Canary on staging

Set the new tag in **Settings → Doodba template version** on the panel,
then deploy (or rebuild) **one staging instance** and check it boots,
serves TLS and its backup service starts. The effective ref is echoed
in the job log (`running copier into … @ vX.Y.Z`).

## 4. Roll out / roll back

- **Keep it:** nothing else to do — every next deploy uses the new pin.
- **Problems:** set the previous tag back in Settings. Instances built
  with the bad tag can be rebuilt after the revert; `copier-deploy`
  always renders from scratch with `--overwrite`.
- **A series' floor:** a pin older than a series' `template_min`
  (`_odoo_versions.py`; v10.0.3 for 20.0) takes that series off the
  panel: its pickers drop it, a new project no longer defaults to it
  and only an administrator may still choose it. Its deploys and
  rebuilds refuse before copier runs, naming this runbook. Rolling
  back below v10.0.3 does all of that to 20.0, and a new project goes
  back to 19.0; the projects and instances already on 20.0 keep it, and
  saving them still works.
- **Panels installed before a default moved:** the setting is per
  panel, and a new default does not reach one installed before it.
  Core 1.0.198's migration raises a stored version tag below v10.0.3
  to v10.0.8 (both written in the migration), with a log line naming
  both; an empty pin, a branch or a commit is left as it is. The raise renders
  nothing by itself: each stack takes v10 at its next deploy or
  rebuild, as after a bump by hand, and a staging with an allowlist
  then closes its egress with the gatekeeper. A staging whose own list
  is empty takes its host's list under v10, which shows as unapplied
  changes until its next rebuild.

Rebuilding an existing healthy instance is **not** required after a
bump: the pin only affects the next `copier copy` run for each
instance.

## When a job names a tag that is not on its commit

- `WARNING: the doodba template's vX.Y.Z is on …, not on the commit this
  panel knows`: the job went on with the known commit, and the panel has
  one alert, `template_tag_moved`, that names every release seen so. It
  closes when a job finds them back in their place; one that no instance
  uses any more is not looked at again, and its alert is dismissed by
  hand. Look in the template's repository for why the tag moved. If the
  new commit is the one to use, prefer the release after it; changing
  the line in `template_pin.sh` changes what every instance on that tag
  renders.
- `ERROR: the doodba template no longer has the commit of vX.Y.Z`:
  copier did not run and nothing was rewritten. For the pin of a new
  deploy, set another release in Settings. A rebuild also needs the
  release the instance was last rendered with (`_commit` in its
  `.copier-answers.yml`): it waits until the commit is back or its line
  in the list is changed on purpose.

## What past bumps taught

**v9.6.1 → v10.0.8 (core 1.0.195, 2026-10).** The template changed the
model of a staging's egress: one `gatekeeper` service that owns odoo's
network namespace, filters with nftables and carries the Traefik
labels, instead of `proxy_general` + `odoo_net_setup`. Three things
the sandbox render does not show and this bump had to add:

- the template gives the gatekeeper **no restart policy**; odoo cannot
  start inside the namespace of a container that is not running, so
  without one a host reboot left the staging down (the override adds
  it, `_gatekeeper_override`);
- the image has **no versions**, only `latest` and pull-request tags:
  pinned by digest (`GATEKEEPER_IMAGE`); moving it is a decision like
  this runbook's;
- the shared whitelist network is gone, so **an empty allowlist means
  no egress** rather than the host's proxies; the panel renders the
  host's list in that case.

A stack keeps the model it was rendered with until its next rebuild
(`stack_template_ref`), so the probe and the deploy understand both;
the host's `globalwhitelist` proxies stay until no old-model staging
is left. Production's `prod.yaml` was identical in both versions.

The canary in production (2026-10-22) found what QA had not tried:
the **first rebuild of a staging rendered with the old template**. The
safe boot test runs before the stack is restarted, so it met the new
files with the old containers and no gatekeeper; it now starts the
gatekeeper alone for the test (and removes it if the test fails). Its
boot container also runs with `--no-deps`: otherwise Compose recreates
any dependency whose definition the new template changed — the live
`db`, in the middle of the test. While that gatekeeper runs beside the
old `odoo` until the restart, Traefik sees both containers' routers, so
the staging may answer 502 for those few minutes. In general, a bump
must be canaried on a stack **rendered with the previous pin**, not
only on a fresh deploy.
