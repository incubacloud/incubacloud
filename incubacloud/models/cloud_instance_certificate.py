"""Whether the names of a deployed instance have a valid certificate.

A deploy ends before its proxy has the certificate of a new name: Traefik
asks the authority once the router appears, and if that first order
fails it does not ask again by itself. The deploy then reported success
over an Odoo every browser refused, and nobody heard of it (16-dec-2026).

So the end of a deploy, and of a move's cutover (the destination orders
the certificates anew), queues ``check_certificates`` for the names that
go through the authority (``_certificate_names``), apart from the job:
a hidden job of the server, which neither holds the instance's queue nor
the build lock of the server while it waits. It waits up to
``WAIT_S``, judges each name from the panel as a browser would
(``_certificate_check.probe``), makes Traefik ask once more after
``RETRY_AT_S`` and, if the certificate still does not come, leaves the
instance ``pending`` with what the authority answered, and alerts.

Then ``cron_check_certificates``, every 30 minutes, queues one check per
server with pending names. Looking is a handshake from the panel, not an
order; asking again is, so a check asks again only after the pause the
server's retries so far call for (``RETRY_BACKOFF_S``: ten minutes, a
hundred, then a day, as Let's Encrypt's integration guide asks) and once
the authority's own «retry after» has passed. A retry makes Traefik ask
for every name of the server still without a certificate, so the count
is the server's, and starts over when the server has none pending.
"""
from datetime import timedelta

from odoo import api, fields, models
from odoo.tools.translate import LazyTranslate

from .cloud_alert import alert_text

_lt = LazyTranslate(__name__)

#: The alert of an instance whose certificate does not come, on its panel.
ALERT_PENDING = "certificate_pending"
#: Its twin for the provider, on a panel that hands provider alerts over
#: (a managed panel): the provider runs the certificate authority's
#: account and the names, so it hears of it too.
ALERT_PENDING_PROVIDER = "certificate_pending_provider"

#: How long the check after a deploy waits for the certificate.
WAIT_S = 180
#: When, in that wait, Traefik is made to ask once more.
RETRY_AT_S = 60
#: Seconds from one retry made on a server to the next, by the number of
#: retries made there since it last had nothing pending
#: (``cloud.host.certificate_retries``): at once for the first, then ten
#: minutes, a hundred, and a day for every one after. The deploy's comes
#: at ``RETRY_AT_S`` of its wait, which makes the guide's first minute.
RETRY_BACKOFF_S = (0, 10 * 60, 100 * 60, 24 * 60 * 60)
#: A check queued by a deploy that has not answered in this time is taken
#: over by the cron (the job could not run, or its panel restarted).
CHECKING_STALE_S = 10 * 60

#: How the check's outcome quotes the authority's line for a name
#: (``check_certificates_executor._judge``).
AUTHORITY_LINE = "Certificate authority: "

#: What a managed panel's user reads in place of the authority's line on
#: a rate limit
#: (``cloud.instance._certificate_detail_shown``).
RATE_LIMIT_UNQUOTED = (
    f"{AUTHORITY_LINE}asked to wait before the certificate is ordered again."
)

#: Durations of «deploy finished → certificate valid» past this are said
#: in the log of the check: the order took longer than it does.
SLOW_S = 60


class CloudInstance(models.Model):
    _inherit = "cloud.instance"

    certificate_state = fields.Selection(
        string="HTTPS Certificate",
        selection=[
            ("checking", "Being issued"),
            ("valid", "Valid"),
            ("pending", "Pending"),
        ],
        readonly=True,
        copy=False,
        help="Whether the names of this instance that get their certificate "
             "from the certificate authority present a valid one, as a "
             "browser checks it. Empty when no name goes through the "
             "authority (a CDN answers for it, or the host's own "
             "certificate is served).",
    )
    certificate_problem = fields.Selection(
        string="Certificate Problem",
        selection=[
            ("invalid", "Not issued yet"),
            ("rate_limited", "Authority's rate limit"),
            ("unchecked", "Could not be checked"),
        ],
        readonly=True,
        copy=False,
        help="Why the certificate is pending: the authority did not issue "
             "it, its rate limit refused the order (which is not a failed "
             "validation), or the panel could not check the name.",
    )
    certificate_detail = fields.Text(
        string="Certificate Check Detail",
        readonly=True,
        copy=False,
        help="What the last check saw for each name, and the last line of "
             "the server's proxy about the certificate authority.",
    )
    certificate_since = fields.Datetime(
        string="Certificate Wait Started",
        readonly=True,
        copy=False,
        help="When the deploy that started the wait for the certificate "
             "finished.",
    )
    certificate_seconds = fields.Integer(
        string="Certificate Wait (s)",
        readonly=True,
        copy=False,
        help="Seconds from the end of the last deploy until every name "
             "presented a valid certificate.",
    )
    certificate_checked_at = fields.Datetime(
        string="Certificate Checked At", readonly=True, copy=False,
    )
    certificate_names = fields.Char(
        string="Certificate Names",
        readonly=True,
        copy=False,
        help="The names the last check judged, comma-separated: a rebuild "
             "that brings no new one waits for nothing.",
    )
    certificate_missing = fields.Char(
        string="Names Without a Certificate",
        readonly=True,
        copy=False,
        help="The names the last check found without a valid certificate, "
             "comma-separated: while the instance is pending, the others "
             "can still be opened.",
    )

    def _certificate_names(self):
        """Return the names of this instance that ask the authority.

        Those whose domain resolves to Let's Encrypt
        (``cloud.instance.domain._cert_resolver_answer``), on a server
        whose proxy the panel set up, for an instance served through it.
        A name a CDN answers for with the host's certificate, the host's
        own certificate and no TLS are left out: nothing is ordered for
        them, so there is nothing to wait for.

        :rtype: list
        """
        self.ensure_one()
        inst = self.sudo()
        host = inst.host_id
        if not (host and host.traefik_deployed) or inst.odoo_proxy == "none":
            return []
        return [
            domain.hostname for domain in inst.domain_ids
            if domain.hostname and domain._cert_resolver_answer() == "letsencrypt"
        ]

    def _certificate_names_changed(self):
        """Whether a rebuild brings a name the last check did not see valid.

        Also when the last check did not end valid: the rebuild changed
        the server's configuration, which made Traefik ask again.

        :rtype: bool
        """
        self.ensure_one()
        names = set(self._certificate_names())
        if not names:
            return bool(self.certificate_state)
        seen = set(filter(None, (self.certificate_names or "").split(",")))
        return self.certificate_state != "valid" or not names <= seen

    def _certificate_ready(self, name=None):
        """Whether the instance can be offered as reachable over HTTPS.

        For the screens that offer to open the Odoo: not while its
        certificate is being issued or pending. Given the name a screen
        opens, a pending instance is ready by that name when the last
        check judged it and did not find it missing: the name without a
        certificate is another one (a domain of the user's own whose DNS
        does not point at the server yet). A check that judged no name,
        or kept no missing one, readies none. A name of the instance that
        asks the authority for nothing (``_certificate_names``: one a CDN
        answers for with the host's own certificate) is ready: no check
        waits for it.

        :param str name: the hostname the screen opens, or None for the
            instance as a whole
        :rtype: bool
        """
        self.ensure_one()
        if self.certificate_state == "pending" and name:
            if (
                name in self.sudo().domain_ids.mapped("hostname")
                and name not in self._certificate_names()
            ):
                return True
            judged = set(filter(None, (self.certificate_names or "").split(",")))
            missing = set(filter(None, (self.certificate_missing or "").split(",")))
            return bool(missing) and name in judged and name not in missing
        return self.certificate_state not in ("checking", "pending")

    def _open_domain(self):
        """Return the hostname the panel opens this instance's Odoo by.

        The one its ``web.base.url`` names (``_served_domain``) when it
        is another than the primary domain and is ready
        (:meth:`_certificate_ready`), and, if it asks the authority, the
        last check judged it: one added since, with no rebuild yet, has
        no router. The primary domain otherwise, as before. Odoo writes
        ``web.base.url`` each time an administrator signs in with a
        password, with the address they came by: opened by the panel's
        name, the user's own domain lost it until the next deploy
        (21-dec-2026). The page's open link takes it.

        :return: a hostname, or ``''`` when the instance has no domain
        :rtype: str
        """
        self.ensure_one()
        primary = self.domain or ""
        name = self._served_domain()
        if not name or name == primary or not self._certificate_ready(name):
            return primary
        if name in self._certificate_names():
            judged = set(filter(None, (self.certificate_names or "").split(",")))
            if name not in judged:
                return primary
        return name

    def _certificate_watch(self):
        """Start the wait for the certificate of a deploy that just ended.

        For the end of a deploy that left the instance running on its
        server (not a move's destination, which serves nothing yet), and
        for the end of a move's cutover, which hands it to a server that
        orders its certificates anew. Queues the check, hidden and of the
        server, with ``wait``; an instance with no name to wait for has
        nothing pending and its alerts close. The check asks again at the
        minute (``retry``) only in the first wait: an instance already
        pending, or still being checked after an earlier deploy, is on
        the server's pauses, and its rebuild has made Traefik ask anyway.
        A server with nothing else waiting for a certificate starts its
        count of retries over (``certificate_retries``): the instance
        that kept it may have left without a check to reset it.

        Written with ``sudo``: the deploy's hook runs as whoever asked for
        it, and the queue's job of the platform is the panel's.
        """
        self.ensure_one()
        inst = self.sudo()
        names = inst._certificate_names()
        if not names:
            inst.write({
                "certificate_state": False, "certificate_problem": False,
                "certificate_detail": False, "certificate_since": False,
            })
            inst._certificate_close_alerts()
            return False
        first_wait = inst.certificate_state not in ("pending", "checking")
        host = inst.host_id
        if host.certificate_retries and not host._certificate_waiting():
            host.write({"certificate_retries": 0})
        inst.write({
            "certificate_state": "checking",
            "certificate_problem": False,
            "certificate_detail": False,
            "certificate_since": fields.Datetime.now(),
            "certificate_seconds": 0,
        })
        return self.env["cloud.job"].sudo().enqueue(
            inst.host_id.id, False, "check_certificates",
            payload={"instance_ids": [inst.id], "wait": True, "retry": first_wait},
        )

    def _certificate_record(self, outcome):
        """Write what a check found, and raise or close the alerts.

        :param dict outcome: ``state`` (``valid``, ``pending``, or False
            when no name asks the authority any more),
            ``problem``, ``detail``, ``names`` (those judged),
            ``missing`` (those found without a valid certificate),
            ``valid_at`` (naive UTC datetime when the last name turned
            valid, or None)
        """
        self.ensure_one()
        inst = self.sudo()
        now = fields.Datetime.now()
        vals = {
            "certificate_state": outcome["state"],
            "certificate_problem": outcome.get("problem") or False,
            "certificate_detail": outcome.get("detail") or False,
            "certificate_checked_at": now,
            "certificate_names": ",".join(outcome.get("names") or ()) or False,
            "certificate_missing": ",".join(outcome.get("missing") or ()) or False,
        }
        valid_at = outcome.get("valid_at")
        if outcome["state"] == "valid" and inst.certificate_since and valid_at:
            vals["certificate_seconds"] = max(
                0, int((valid_at - inst.certificate_since).total_seconds()),
            )
        inst.write(vals)
        if outcome["state"] != "pending":
            inst._certificate_close_alerts()
        else:
            inst._certificate_raise_alerts()

    def _certificate_message(self, quote=True):
        """Return the alert's text for this pending instance.

        :param bool quote: whether a refusal by rate limit is told with
            the authority's own line. Not to a managed panel's user: the
            limit is the provider's account's, and its line names the
            provider's domain and quota. The provider's alert and the
            check's log keep it.
        :return: a lazy text, for ``raise_alert``
        :rtype: odoo.tools.translate.LazyGettext
        """
        self.ensure_one()
        detail = self.certificate_detail or ""
        if self.certificate_problem == "rate_limited" and not quote:
            why = _lt(
                "the certificate authority asked to wait before it is ordered "
                "again",
            )
            detail = self._certificate_detail_unquoted()
        else:
            why = {
                "rate_limited": _lt(
                    "the certificate authority's rate limit refused the order "
                    "(not a failed validation)"
                ),
                "unchecked": _lt("the panel could not check the name"),
            }.get(
                self.certificate_problem,
                _lt("the certificate authority has not issued it"),
            )
        message = _lt(
            "The HTTPS certificate of '%(name)s' is pending: %(why)s. The "
            "panel checks it every 30 minutes and asks for it again with "
            "growing pauses, up to once a day.",
            name=self.name, why=why,
        )
        detail = detail.strip()[:1500]
        return alert_text("%s %s", message, detail) if detail else message

    def _certificate_detail_unquoted(self):
        """Return ``certificate_detail`` without the authority's own lines.

        :rtype: str
        """
        self.ensure_one()
        return "\n".join(
            line for line in (self.certificate_detail or "").splitlines()
            if not line.startswith(AUTHORITY_LINE)
        )

    def _certificate_detail_shown(self):
        """Return ``certificate_detail`` as this panel's users read it.

        For the instance's answer (``get_instance``, the page and the
        assistant's tool). On a panel that hands provider alerts over (a
        managed panel), a refusal by rate limit is not told with the
        authority's own line, as the panel's own alert does not tell it
        (``_certificate_message``): the limit is the provider's account's
        and its line names the provider's domain and quota. A line of
        our own says what it means; the provider's alert keeps the
        authority's.

        :rtype: str
        """
        self.ensure_one()
        detail = self.certificate_detail or ""
        if (self.certificate_problem != "rate_limited"
                or not self.env["cloud.alert"].sudo()._provider_alerts_routed()):
            return detail
        return "\n".join(filter(None, (
            self._certificate_detail_unquoted(), RATE_LIMIT_UNQUOTED,
        )))

    def _certificate_check_dns(self):
        """Whether the page sends the user to the DNS of a domain of theirs.

        When the panel could not reach a name (``unchecked``) and one of
        the names last judged is not under a server's wildcard domain
        (``_own_domain_names``): a domain of the user's own, which most
        often does not point straight at the server. A name under the wildcard domain the panel
        cannot reach is the panel's to look at, and the user has nothing
        to do.

        :rtype: bool
        """
        self.ensure_one()
        if self.certificate_state != "pending" or self.certificate_problem != "unchecked":
            return False
        return bool(self._own_domain_names(
            (self.certificate_names or "").split(","),
        ))

    def _certificate_own_domain(self, name):
        """Whether *name* is a domain of the user's own.

        One not under a server's wildcard domain
        (``_own_domain_names``): its DNS is the user's to point at the
        server.

        :param str name: a hostname
        :rtype: bool
        """
        self.ensure_one()
        return bool(self._own_domain_names([name]))

    def _certificate_raise_alerts(self):
        """Raise the pending alert, and its twin for the provider.

        The twin only where provider alerts leave the panel (a managed
        panel): elsewhere its operator is the provider and the first one
        is theirs.
        """
        self.ensure_one()
        Alert = self.env["cloud.alert"].sudo()
        routed = Alert._provider_alerts_routed()
        Alert.raise_alert(
            ALERT_PENDING, self._certificate_message(quote=not routed),
            level="warning", instance=self, host=self.host_id,
        )
        if routed:
            Alert.raise_alert(
                ALERT_PENDING_PROVIDER, self._certificate_message(),
                level="warning", instance=self, host=self.host_id,
                audience="provider",
            )

    def _certificate_close_alerts(self):
        """Close both alerts: nothing is pending any more."""
        self.ensure_one()
        Alert = self.env["cloud.alert"].sudo()
        for code in (ALERT_PENDING, ALERT_PENDING_PROVIDER):
            Alert.resolve_alert(code, instance=self)

    @api.model
    def _certificate_due(self):
        """Return the instances the cron checks again, by server.

        Pending ones, and those a deploy left being checked longer than
        ``CHECKING_STALE_S`` ago, deployed, running and active.

        :return: ``{cloud.host: cloud.instance}``
        :rtype: dict
        """
        stale = fields.Datetime.now() - timedelta(seconds=CHECKING_STALE_S)
        due = self.sudo().search([
            ("deployed", "=", True),
            # A stopped instance has no router, so nothing to judge: its
            # start changes the server's configuration and Traefik asks.
            ("running", "=", True),
            "|",
            ("certificate_state", "=", "pending"),
            "&", ("certificate_state", "=", "checking"),
            ("certificate_since", "<", stale),
        ])
        by_host = {}
        for inst in due:
            if inst.host_id:
                by_host.setdefault(inst.host_id, self.sudo().browse())
                by_host[inst.host_id] |= inst
        return by_host

    # Private: ``ir.cron`` runs it as the platform; nothing calls it
    # through ``call_kw``.
    @api.private
    @api.model
    def cron_check_certificates(self):
        """Queue one check per server with names still pending.

        Every 30 minutes, for the servers the panel can reach
        (``cloud.host._ssh_ready_hosts``): one it cannot would only fail
        to connect ten times and say so again. A server with a check
        queued or running is left for the next pass. The check asks
        again only after its server's pause (``RETRY_BACKOFF_S``) and the
        authority's «retry after»; otherwise it only looks.
        """
        Job = self.env["cloud.job"].sudo()
        reachable = set(self.env["cloud.host"]._ssh_ready_hosts().ids)
        for host, instances in self._certificate_due().items():
            if host.id not in reachable:
                continue
            if Job.search_count([
                ("host_id", "=", host.id),
                ("job_type_id.code", "=", "check_certificates"),
                ("state", "in", Job._active_states),
            ], limit=1):
                continue
            Job.enqueue(
                host.id, False, "check_certificates",
                payload={"instance_ids": instances.ids, "wait": False},
            )


class CloudHost(models.Model):
    _inherit = "cloud.host"

    certificate_retry_at = fields.Datetime(
        string="Last Certificate Retry",
        readonly=True,
        copy=False,
        help="When the panel last made this server's proxy ask the "
             "certificate authority again for its names without a "
             "certificate.",
    )
    certificate_retries = fields.Integer(
        string="Certificate Retries",
        readonly=True,
        copy=False,
        help="How many times the panel has made this server's proxy ask the "
             "certificate authority again since the server last had no "
             "certificate pending: each one waits longer for the next, up "
             "to a day.",
    )
    certificate_retry_after = fields.Datetime(
        string="Certificate Retry After",
        readonly=True,
        copy=False,
        help="The time the certificate authority said to come back at, "
             "when its rate limit refused an order of this server.",
    )

    def _certificate_retry_allowed(self, deploy):
        """Whether a check may make this server's proxy ask again now.

        Never before the authority's «retry after». The first wait of a
        deploy asks once whatever the last retry (the deploy changed the
        server's configuration anyway, which already made Traefik ask);
        any other check, only after the pause ``RETRY_BACKOFF_S`` gives
        for the retries made so far.

        :param bool deploy: the check follows a deploy
        :rtype: bool
        """
        self.ensure_one()
        now = fields.Datetime.now()
        if self.certificate_retry_after and self.certificate_retry_after > now:
            return False
        if deploy or not self.certificate_retry_at:
            return True
        pause = RETRY_BACKOFF_S[min(self.certificate_retries, len(RETRY_BACKOFF_S) - 1)]
        return now - self.certificate_retry_at >= timedelta(seconds=pause)

    def _certificate_waiting(self):
        """Whether an instance of this server waits for its certificate.

        Pending or being issued: while one does, the server's retries keep
        their count.

        :rtype: bool
        """
        self.ensure_one()
        return bool(self.env["cloud.instance"].sudo().search_count([
            ("host_id", "=", self.id),
            ("deployed", "=", True),
            ("certificate_state", "in", ("pending", "checking")),
        ], limit=1))
