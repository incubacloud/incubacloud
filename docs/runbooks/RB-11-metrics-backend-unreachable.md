# RB-11 — The metrics backend is unreachable

**Trigger:** a critical alert with code `metrics_backend_unreachable`, or
the Monitoring dashboards showing no recent data.

**What it means:** the panel's rule cron could not query VictoriaMetrics
on **two consecutive evaluations** (about ten minutes; a single failed
query, or one that succeeded on its automatic retry, raises nothing).
While this lasts, **metric-based alerts are not being evaluated**.

A **429** never raises it (since 12-nov-2026): vmauth answers 429 to a
user over its cap of requests in flight, once the request has waited 5 s
for a place, and only the users that never write have a cap: an account's read user once its credential is rotated (8) and
the operator (16). The central is then busy, not down; the cron skips that run without
resolving anything, and a board says *The metrics central is busy*. See
"Costs and sizing" in `docs/observability-operations.md`.

If the alert comes from a panel that reads another panel's central
at `metrics.<base domain>`, the central belongs to whoever runs that
other panel, and a module on top may relay the alert to them instead of
paging this panel's operators. The fault may be between that panel and
the CDN rather than on the central: check the central's access log for
the panel's requests before touching the stack.

!!! warning "Read this first"
    Standing alerts are deliberately **not** resolved while the backend is
    down. What you see on screen is the last known state, which may be
    stale. Conversely, a quiet panel does **not** mean the fleet is
    healthy — it means nobody is looking. Treat this alert as "monitoring
    is blind", not as "monitoring is broken but harmless".

## 1. Confirm the scope

```bash
# From the central host. vmauth is the published data port; VM and Loki
# have none, so this is the path to test. 200 with "status":"success".
curl -sS -u <account>:<account credential> \
  'http://172.17.0.1:8428/r/api/v1/query?query=vector(1)'

# Is the stack even running?
docker compose -p incubacloud-central ps
```

The credential is the panel's own metrics account, the one its charts read
with: in the panel's Odoo shell,
`env["cloud.settings"]._get_system()._metrics_auth()` returns
`(account, password)`. The deployment and the account sync probe the same
query with it.

`/r/` serves `query` and `query_range` and nothing else; any other path
there answers **400** ("missing route"), which is the list working, not
the central failing. The operator credential no longer reads: its
`/admin-r/` route closed on 17-nov-2026, and `/admin-d/` only deletes
series.

- The query answers and containers are up → the panel cannot *reach* it:
  jump to step 3.
- Containers are down or restarting → step 2.

## 2. The central is down

```bash
docker compose -p incubacloud-central logs --tail 100 victoriametrics
docker compose -p incubacloud-central up -d
```

Common causes, in the order they actually happen:

- **Disk full on the central host.** VictoriaMetrics stops writing and may
  refuse to start. Free space, then start it. Check retention afterwards
  (`Settings → Metrics retention`) — this is the usual root cause of a
  central that fills up.
- **The host was rebooted** and the stack did not come back: the compose
  services use `restart: unless-stopped`, so a container stopped by hand
  stays stopped. `up -d` is enough.
- **The image was pruned.** A `docker system prune -af` on the central
  host removes unused images; re-running the deployment pulls them again.

If in doubt, press **Enable observability** in Settings again. It is
idempotent, rebuilds the stack from the declared state, and re-applies
the account list along the way.

If `direct_path_down` is active too, the central is fine and the direct
entrypoint is not: hosts are back on the public path; follow
[RB-24](RB-24-direct-path.md).

## 3. The central is up but the panel cannot reach it

- Check **Settings → Advanced → Query URL**. Co-located it should be the
  docker bridge address ending in `/r` (e.g. `http://172.17.0.1:8428/r`;
  the panel appends `/api/v1/query`). Two mistakes are common: a loopback
  address, which is the panel container's own namespace and not the
  host's; and a URL pointing straight at VictoriaMetrics, which no longer
  has a published port — every path goes through vmauth.
- A **429** is not this alert: the central answered, busy. If boards say
  *busy* for long, see who holds the account's 8 requests in flight
  (boards open at once).
- A **401** means the panel's account credential and the central's user
  list disagree. Re-deploy the central: the list is rebuilt from the
  panel's own state, so that reconciles them.
- A query that returns none of the expected series usually means the
  wrong account credential — vmauth forces the account label from
  whoever authenticated, and a filter the client adds can only narrow
  the result. One that returns another account's series is a breach of
  the boundary: check that the read route forces `extra_label`
  (`docs/observability-operations.md`).
- From the panel container, not the host:
  ```bash
  docker compose exec odoo curl -sS -u <account>:<account credential> \
    '<metrics backend URL>/api/v1/query?query=vector(1)'
  ```
  A loopback URL that works on the host but not in the container means
  the URL needs to be reachable from the container's network namespace.

## 4. Hosts stopped pushing (dashboards empty, backend healthy)

The backend being reachable does not mean data is arriving.

```bash
# On an affected host:
docker compose -p incubacloud-observability ps
docker compose -p incubacloud-observability logs --tail 50 vmagent
```

- `vmagent` reports auth failures → the account credential on the host
  and the central's list disagree. Re-deploy the central, then let the
  reconciliation cron re-apply the agents (≤15 min), or wait for both.
- `vmagent` cannot resolve or reach the endpoint → check the write URL
  and that the host has outbound HTTPS. Remember the local bridge address
  only works for agents on the central's own host; every other host needs
  the public endpoint.
- Agents are missing entirely → check the host page. It states whether
  they are installed, never installed, or failing. There is no button to
  press: the reconciliation cron retries with a growing back-off, and
  raises an alert once failures persist. If it is not even trying, the
  host is not a target — most often it has no stored SSH host key, which
  means the panel never reached it.

Note that `vmagent` buffers to disk while the central is unavailable, so
a short outage backfills on its own once connectivity returns.

## 5. Close out

Once the query succeeds, the next cron tick (≤5 min) clears the
`metrics_backend_unreachable` alert automatically. Do not dismiss it by
hand — if it clears itself you know the fix actually worked.

Then confirm the fleet is genuinely healthy rather than merely quiet: the
alerts that were frozen during the outage are re-evaluated on that same
tick, so anything that broke while you were blind surfaces now.

## Related

- `docs/observability-operations.md` — architecture, sizing, moving the central
- RB-09 — Docker prune failures (a frequent cause of missing images)
