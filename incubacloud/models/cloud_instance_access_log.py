"""Read one instance's slice of the proxy access log.

Metrics tell you an instance is being hammered: requests per second,
status codes, latency. They cannot tell you *what* is being done to it,
because they carry neither the client IP nor the path — those only exist
in the access log. Without them you can detect an attack but not block
it, which is the difference between an alert and an answer.

Deliberately read on demand over SSH rather than shipped anywhere:

* the data stays on the host that produced it, which matters because
  these lines contain the IP addresses of somebody else's end users.
  One thing of them leaves the host since 1.0.230, where the host sends
  its security logs: for each failed login to an instance's web form,
  the address, the instance's id and the time, in a line the agents
  write (plan #84, C1.9). The request, its path, the host asked for and
  the user never do;
* it reuses the panel's existing SSH path, so there is no new central
  component to secure, size or keep alive;
* and it is enough for the question being asked — "who is hitting this
  instance right now" — which is a live question, not a historical one.

Centralised search, history and alerting on error rates need a log
pipeline, and that is a separate layer with its own isolation problem.

Each line carries ``RouterName`` and ``ServiceName`` in full (for example
``acme-prod-19-0-prod-main@docker``), which is the SAME key the metric
relabelling joins on: the panel feeds copier the project name it also
forces into COMPOSE_PROJECT_NAME. So attribution needs no domain lookup
and survives custom domains, redirects and multi-domain instances.
"""
import json
import logging
import re
from operator import itemgetter

from odoo import _, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

#: Compose project and service of the shared inverse proxy, as deployed
#: by ``full_setup``. Its container name follows compose's convention.
_PROXY_CONTAINER = "inverseproxy-proxy-1"

#: Hard ceiling on how much of the container log we pull per request. The
#: proxy logs every request for every instance on the host, so the slice
#: for one instance is a fraction of this — generous enough to be useful
#: during an incident, bounded enough not to move megabytes per click.
_MAX_TAIL = 5000

#: A router or service the template names: ``<key>-<suffix>``, where
#: ``key`` is ``<project>-<series>-<prod|test>`` (``19-0`` for 19.0) and
#: the suffix is the template's own (``main``, ``longpolling``,
#: ``main-secure-0``…), which holds no series. The project is taken as
#: the longest head that leaves such a suffix, so ``acme-19-0-shop``'s
#: ``acme-19-0-shop-19-0-prod-main`` reads as that project, not as
#: ``acme``'s (2-dec-2026).
_TEMPLATE_NAME_RE = re.compile(
    r"^(?P<project>.+)-(?P<series>\d{1,2}-\d)-(?:prod|test)-[^@]+(?:@.*)?$"
)

#: The shape of core's own name in ``_access_log_names``: the project and
#: the series, ``<project>-<series>-``.
_PROJECT_SERIES_NAME_RE = re.compile(r"-\d{1,2}-\d-$")

#: Paths only a scanner asks for: they belong to other software
#: (WordPress, phpMyAdmin) or are files no site serves (``.env``,
#: ``.git``). A 404 on one of them is somebody probing for a known hole,
#: not a lost visitor. Odoo's own ``/xmlrpc/`` is not ``/xmlrpc.php``.
_SCAN_PREFIXES = (
    "/wp-", "/wordpress", "/.env", "/.git", "/phpmyadmin", "/pma",
    "/xmlrpc.php", "/cgi-bin/", "/vendor/phpunit", "/.aws", "/.ssh",
    "/server-status", "/config.json", "/admin.php", "/boaform",
)

#: Fields kept from each line. Everything else is noise for this view,
#: and not copying it is one less way to leak something by accident.
_KEEP = (
    "time", "ClientHost", "RequestMethod", "RequestPath", "RequestHost",
    "DownstreamStatus", "Duration", "RouterName", "ServiceName",
)


class CloudInstance(models.Model):
    _inherit = "cloud.instance"

    def _access_log_command(self, tail=_MAX_TAIL):
        """Return the shell command that dumps the proxy's recent log.

        The proxy writes its access log to a file on the host (1.0.183);
        a host whose proxy has not been set up since still logs to the
        container's output, which is read instead until its next Full
        Setup. The hardening creates the file empty before that (the
        web-login jail needs it to exist), so an empty file with nothing
        rotated beside it counts as "not set up yet": otherwise such a
        host would show an empty page while its proxy keeps logging to
        the container.

        The file starts empty every night when it is rotated, so the end
        of the previous one is read first: otherwise the page would show
        next to nothing right after midnight. The previous file is the
        newest rotated one that is not compressed yet (rotation compresses
        one night late).

        :param tail: how many lines to read.
        :return: a command string safe to run over SSH.
        """
        self.ensure_one()
        tail = max(1, min(int(tail or _MAX_TAIL), _MAX_TAIL))
        path = self.env["cloud.host"].PROXY_ACCESS_LOG
        return (
            f"if [ -s {path} ] || ls {path}.* >/dev/null 2>&1; then "
            f"{{ prev=$(ls -1t {path}.* 2>/dev/null | grep -v '\\.gz$' | head -n 1); "
            f'[ -z "$prev" ] || tail -n {tail} "$prev"; tail -n {tail} {path}; }} '
            f"| tail -n {tail}; "
            f"else docker logs --tail {tail} {_PROXY_CONTAINER} 2>&1; fi"
        )

    def _access_log_matches(self, entry):
        """Return True when a parsed log line belongs to this instance.

        Matched on the router/service name rather than the Host header:
        the names are derived from panel state, whereas a host can serve
        several domains and redirect between them.

        Core's own name, ``<project>-<series>-``, is matched against the
        project and series read from a template name
        (``_TEMPLATE_NAME_RE``), whole: as a prefix, the ``acme-19-0-`` of
        an instance ``acme`` matched the routers of ``acme-19-0-shop``,
        and showed it another instance's requests. A name a layer adds is
        still matched as a prefix.
        """
        self.ensure_one()
        names = self._access_log_names()
        if not names:
            return False
        for field in ("ServiceName", "RouterName"):
            value = entry.get(field) or ""
            keys = set()
            for candidate in (value, value.removeprefix("https-")):
                parsed = _TEMPLATE_NAME_RE.match(candidate)
                if parsed:
                    keys.add(f"{parsed['project']}-{parsed['series']}-")
            for name in names:
                if _PROJECT_SERIES_NAME_RE.search(name):
                    if name in keys:
                        return True
                elif value.startswith(name) or value.startswith(f"https-{name}"):
                    return True
        return False

    def _access_log_names(self):
        """Return the Traefik name prefixes this instance answers under.

        Core knows the one derived from the copier project name. A layer
        that puts a router in front for sleep/wake overrides this to add
        it, because only it knows that router exists.
        """
        self.ensure_one()
        name = self.doodba_project_name or self.name or ""
        version = (self.odoo_version or "").replace(".", "-")
        if not (name and version):
            return []
        return [f"{name}-{version}-"]

    def _parse_access_log(self, raw, limit=200):
        """Turn raw container output into this instance's recent requests.

        Non-JSON lines are skipped in silence: the proxy's own operational
        messages share the stream, and an unparseable line is not an
        error worth surfacing here.

        :param raw: the container log as one string.
        :param limit: most recent entries to return.
        :return: list of dicts, newest last.
        """
        self.ensure_one()
        rows = []
        for line in (raw or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not self._access_log_matches(entry):
                continue
            rows.append({key: entry.get(key) for key in _KEEP})
        return rows[-limit:]

    def _access_log_summary(self, rows):
        """Summarise a slice of requests the way an incident is triaged.

        Answers the questions actually asked when an instance is under
        load or under attack: how many requests and when, which status
        codes, who is sending the most, who is trying passwords (posts
        to ``/web/login``) and who is probing for other software's holes
        (a 404 on a path of ``_SCAN_PREFIXES``).

        :param rows: parsed entries from ``_parse_access_log``.
        :return: dict with totals, status counts, the top clients and
            paths, requests per minute, login posts by client and the
            scanners.
        """
        self.ensure_one()
        by_status, by_client, by_path = {}, {}, {}
        by_minute, logins, scan_clients, scan_paths = {}, {}, {}, {}
        for row in rows:
            status = str(row.get("DownstreamStatus") or "?")
            by_status[status] = by_status.get(status, 0) + 1
            client = row.get("ClientHost") or "?"
            by_client[client] = by_client.get(client, 0) + 1
            path = row.get("RequestPath") or "?"
            by_path[path] = by_path.get(path, 0) + 1
            minute = (row.get("time") or "")[:16]
            if minute:
                slot = by_minute.setdefault(minute, {"count": 0, "errors": 0})
                slot["count"] += 1
                if status.startswith("5"):
                    slot["errors"] += 1
            bare = path.split("?", 1)[0]
            if row.get("RequestMethod") == "POST" and bare == "/web/login":
                logins[client] = logins.get(client, 0) + 1
            if status == "404" and bare.lower().startswith(_SCAN_PREFIXES):
                scan_clients[client] = scan_clients.get(client, 0) + 1
                scan_paths[bare] = scan_paths.get(bare, 0) + 1

        def _top(counter, size=5):
            return [
                {"key": key, "count": count}
                for key, count in sorted(
                    counter.items(), key=itemgetter(1), reverse=True,
                )[:size]
            ]

        return {
            "total": len(rows),
            "by_status": _top(by_status, 8),
            "top_clients": _top(by_client),
            "top_paths": _top(by_path),
            "by_minute": [
                {"key": key, **by_minute[key]} for key in sorted(by_minute)
            ],
            "login_posts": _top(logins),
            "scan": {
                "total": sum(scan_paths.values()),
                "top_clients": _top(scan_clients),
                "top_paths": _top(scan_paths),
            },
        }

    def _require_access_log_host(self):
        """Return the host to read from, or explain why there is none."""
        self.ensure_one()
        if not self.host_id:
            raise UserError(_(
                "This instance is not placed on a host yet, so there is no "
                "proxy log to read."
            ))
        return self.host_id
