"""A deploy waits for its certificate apart, asks again once, and says it.

The 16-dec-2026 trial: the first order of an Odoo's certificate failed,
Traefik never asked again, and the deploy had reported success over an
Odoo every browser refused, with nobody told. The rules held here:

* a name is valid only as a browser judges it (name, dates, chain), from
  the panel; Traefik's own certificate, an expired one or a staging one
  on a production server are not;
* the staging authority's roots are trusted only for a server that asks
  it (QA's);
* a deploy's check asks again once, the first time only; the cron's,
  with growing pauses per server (ten minutes, a hundred, then a day,
  as Let's Encrypt's integration guide asks) and never before the
  authority's «retry after»;
* a refusal by rate limit is kept apart from a failed validation, and
  the limit on failed validations is a failed validation;
* the panel's own alert does not quote the authority on a rate limit
  where provider alerts leave the panel: the provider's does;
* a check that cannot run leaves the instance pending, with an alert;
* names a CDN answers for, the host's own certificate and no TLS are not
  waited for.
"""
import asyncio
import ssl
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.incubacloud.models import _certificate_check as check
from odoo.addons.incubacloud.models.check_certificates_executor import (
    CheckCertificatesExecutor,
)
from odoo.addons.incubacloud.models import cloud_instance_certificate as certificate
from odoo.addons.incubacloud.models.cloud_instance_certificate import (
    ALERT_PENDING,
    ALERT_PENDING_PROVIDER,
)
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.transport import CommandResult, SSHTransport

_STAGING_YML = (
    "certificatesResolvers:\n"
    "  letsencrypt:\n"
    "    acme:\n"
    '      email: "qa@example.com"\n'
    '      storage: "/etc/traefik/acme/acme.json"\n'
    f'      caServer: "{check.STAGING_CA_SERVER}"\n'
    "      tlsChallenge: {}\n"
)
_PRODUCTION_YML = _STAGING_YML.replace("      caServer", "      #caServer")

_RATE_LIMITED_LINE = (
    'time="2026-12-16T05:00:00Z" level=error msg="Unable to obtain ACME '
    'certificate for domains \\"{name}\\": acme: error: 429 :: POST :: '
    "urn:ietf:params:acme:error:rateLimited :: too many certificates (50) "
    "already issued for \\\"example.com\\\" in the last 168h0m0s, retry "
    'after 2026-12-16 10:23:45 UTC" providerName=letsencrypt.acme'
)
_FAILED_LINE = (
    'time="2026-12-16T05:00:00Z" level=error msg="Unable to obtain ACME '
    'certificate for domains \\"{name}\\": acme: error: 400 :: '
    'urn:ietf:params:acme:error:connection :: Timeout during connect" '
    "providerName=letsencrypt.acme"
)
_FAILED_AUTHORIZATIONS_LINE = (
    'time="2026-12-16T05:00:00Z" level=error msg="Unable to obtain ACME '
    'certificate for domains \\"{name}\\": acme: error: 429 :: POST :: '
    "urn:ietf:params:acme:error:rateLimited :: too many failed "
    "authorizations (5) for \\\"{name}\\\" in the last 1h0m0s, retry "
    'after 2026-12-16 05:12:00 UTC" providerName=letsencrypt.acme'
)
#: The same refusal as Traefik 3.8.3 writes it on a terminal (the proxy's
#: compose file sets ``tty``): the names and the answer go in fields of
#: their own, with colours between them.
_TRAEFIK_THREE_LINE = (
    "\x1b[90m2026-12-16T05:00:00Z\x1b[0m \x1b[31mERR\x1b[0m \x1b[1mUnable to "
    "obtain ACME certificate for domains\x1b[0m \x1b[36merror=\x1b[0m\x1b[31m"
    '\x1b[1m"unable to generate a certificate for the domains [{name}]: '
    "{answer}\"\x1b[0m\x1b[0m \x1b[36mACME CA=\x1b[0mhttps://ca.example.com/dir "
    '\x1b[36mdomains=\x1b[0m["{name}"] \x1b[36mproviderName=\x1b[0m'
    "letsencrypt.acme"
)


class TestWhatTheAuthorityAnswered(BaseCase):
    """The proxy's ACME lines, read."""

    def test_a_rate_limit_is_not_a_failed_validation(self):
        limited, after, line = check.read_answer(
            [_FAILED_LINE.format(name="a"), _RATE_LIMITED_LINE.format(name="a")],
        )
        self.assertTrue(limited)
        self.assertEqual(after, datetime(2026, 12, 16, 10, 23, 45))
        self.assertIn("rateLimited", line)

    def test_a_failed_validation(self):
        limited, after, line = check.read_answer([_FAILED_LINE.format(name="a")])
        self.assertFalse(limited)
        self.assertIsNone(after)
        self.assertIn("Timeout during connect", line)

    def test_no_line(self):
        self.assertEqual(check.read_answer(["", "  "]), (False, None, ""))

    def test_the_limit_on_failed_validations_is_a_failed_validation(self):
        """Its line says rateLimited, but what failed is the validation.

        Read as a rate limit, the operator would look for the quota where
        the DNS or a firewall is at fault; its «retry after» still counts.
        """
        limited, after, line = check.read_answer(
            [_FAILED_AUTHORIZATIONS_LINE.format(name="a")],
        )
        self.assertFalse(limited)
        self.assertEqual(after, datetime(2026, 12, 16, 5, 12))
        self.assertIn("failed authorizations", line)

    def test_the_lines_of_traefik_three(self):
        """Another format, the same answers read from it."""
        refused = _TRAEFIK_THREE_LINE.format(name="a", answer=(
            "acme: error: 403 :: urn:ietf:params:acme:error:unauthorized :: "
            "Failed to connect to 203.0.113.9:443 for the tls-alpn-01 challenge"
        ))
        limited, after, line = check.read_answer([refused])
        self.assertFalse(limited)
        self.assertIsNone(after)
        self.assertIn("Failed to connect", line)
        limited, after, _line = check.read_answer([
            _TRAEFIK_THREE_LINE.format(name="a", answer=(
                "acme: error: 429 :: urn:ietf:params:acme:error:rateLimited :: "
                "too many certificates, retry after 2026-12-16 10:23:45 UTC"
            )),
        ])
        self.assertTrue(limited)
        self.assertEqual(after, datetime(2026, 12, 16, 10, 23, 45))


class TestWhoseStagingCertificatesCount(BaseCase):
    """The staging roots, for a server that asks staging only."""

    def test_a_server_that_asks_staging(self):
        self.assertTrue(check.asks_staging(_STAGING_YML))

    def test_the_commented_line_of_production(self):
        self.assertFalse(check.asks_staging(_PRODUCTION_YML))

    def test_another_directory_is_not_staging(self):
        self.assertFalse(check.asks_staging(
            _STAGING_YML.replace(check.STAGING_CA_SERVER, "https://ca.example.com/dir"),
        ))

    def test_no_configuration(self):
        self.assertFalse(check.asks_staging(""))
        self.assertFalse(check.asks_staging(None))

    def test_the_roots_load_as_authorities(self):
        """Four roots, X1, X2, YE and YR, all usable by the probe."""
        roots = check.staging_roots()
        self.assertEqual(roots.count("BEGIN CERTIFICATE"), 4)
        context = ssl.create_default_context()
        context.load_verify_locations(cadata=roots)


class TestTheCommandsOnTheServer(BaseCase):

    def test_the_retry_writes_its_own_document_in_one_rename(self):
        command = check.retry_command("20261216T050000")
        self.assertIn("X-Ic-Acme-Retry: \"20261216T050000\"", command)
        self.assertTrue(command.endswith(f"mv -f ~/traefik/dynamic/.ic_acme_retry.tmp {check.RETRY_FILE}"))
        self.assertTrue(check.RETRY_FILE.endswith(".yml"))

    def test_the_log_reading_quotes_the_names_and_never_fails(self):
        command = check.acme_log_command(["a.example.com", "b'x"])
        self.assertIn("-e a.example.com", command)
        self.assertIn("-e 'b'\"'\"'x'", command)
        self.assertTrue(command.endswith("|| true"))


class _CertCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "cert-host",
            "ip_address": "10.0.31.1",
            "user": "root",
            "wildcard_domain": "cert.example.com",
            "traefik_deployed": True,
            "traefik_yml": _PRODUCTION_YML,
        })
        self.project = self.env["cloud.project"].create({"name": "cert-proj"})
        self.inst = self._instance(
            "cert-prod", ["erp.cert.example.com"], environment="production",
        )

    def _instance(self, name, hostnames, resolver="auto", environment="staging"):
        """Return a deployed, running instance serving *hostnames*."""
        inst = self.env["cloud.instance"].create({
            "name": name,
            "project_id": self.project.id,
            "environment": environment,
            "host_id": self.host.id,
            "domain_ids": [
                (0, 0, {"hostname": h, "cert_resolver": resolver})
                for h in hostnames
            ],
        })
        inst._transition("deploying")
        inst._transition("deployed")
        inst.running = True
        return inst

    def _alerts(self, code, inst=None):
        return self.env["cloud.alert"].search([
            ("code", "=", code), ("state", "=", "active"),
            ("instance_id", "=", (inst or self.inst).id),
        ])


class TestWhichNamesAreWaitedFor(_CertCase):

    def test_a_name_that_asks_the_authority(self):
        self.assertEqual(self.inst._certificate_names(), ["erp.cert.example.com"])

    def test_the_hosts_own_certificate_and_no_tls(self):
        custom = self._instance("cert-custom", ["c.cert.example.com"], "custom")
        plain = self._instance("cert-plain", ["p.cert.example.com"], "none")
        self.assertEqual(custom._certificate_names(), [])
        self.assertEqual(plain._certificate_names(), [])

    def test_a_name_a_cdn_answers_for(self):
        """``auto`` behind a CDN whose certificate covers it: nothing to order."""
        with patch.object(
            type(self.host), "_router_tls_mode", return_value="default",
        ):
            self.assertEqual(self.inst._certificate_names(), [])

    def test_a_server_whose_proxy_the_panel_did_not_set_up(self):
        self.host.traefik_deployed = False
        self.assertEqual(self.inst._certificate_names(), [])

    def test_an_instance_not_served_through_the_proxy(self):
        self.inst.odoo_proxy = "none"
        self.assertEqual(self.inst._certificate_names(), [])


class TestTheDeployQueuesTheCheckApart(_CertCase):

    def test_the_check_is_a_hidden_job_of_the_server(self):
        self.assertIn("check_certificates", self.env["cloud.job"]._get_hidden_job_types())
        job_type = self.env.ref("incubacloud.check_certificates")
        self.assertEqual(job_type.apply_to, "host")
        self.assertEqual(job_type.priority_tier, "low")

    def test_a_deploy_queues_it_with_the_wait(self):
        with patch.object(type(self.env["cloud.job"]), "enqueue", return_value=7) as enqueue:
            job_id = self.inst._certificate_watch()
        self.assertEqual(job_id, 7)
        enqueue.assert_called_once_with(
            self.host.id, False, "check_certificates",
            payload={"instance_ids": [self.inst.id], "wait": True, "retry": True},
        )
        self.assertEqual(self.inst.certificate_state, "checking")
        self.assertTrue(self.inst.certificate_since)
        self.assertFalse(self.inst._certificate_ready())

    def test_a_rebuild_of_a_pending_instance_does_not_ask_at_the_minute(self):
        """Only the first wait asks again: the rebuild already made Traefik ask."""
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        with patch.object(type(self.env["cloud.job"]), "enqueue", return_value=7) as enqueue:
            self.inst._certificate_watch()
        self.assertFalse(enqueue.call_args.kwargs["payload"]["retry"])
        self.assertEqual(self.inst.certificate_state, "checking")

    def test_a_second_rebuild_while_the_first_is_checked_does_not_ask_at_the_minute(self):
        """The first check, still to answer, keeps the minute's retry; the second does not."""
        with patch.object(type(self.env["cloud.job"]), "enqueue", return_value=7) as enqueue:
            self.inst._certificate_watch()
            self.inst._certificate_watch()
        first, second = enqueue.call_args_list
        self.assertTrue(first.kwargs["payload"]["retry"])
        self.assertFalse(second.kwargs["payload"]["retry"])

    def test_a_server_left_with_nothing_waiting_starts_its_count_over(self):
        """The instance that kept the count went without a check to reset it."""
        self.host.certificate_retries = 3
        with patch.object(type(self.env["cloud.job"]), "enqueue", return_value=7):
            self.inst._certificate_watch()
        self.assertEqual(self.host.certificate_retries, 0)

    def test_a_server_still_waiting_keeps_its_count(self):
        other = self._instance("cert-stg", ["stg.cert.example.com"])
        other._certificate_record({"state": "pending", "problem": "invalid"})
        self.host.certificate_retries = 3
        with patch.object(type(self.env["cloud.job"]), "enqueue", return_value=7):
            self.inst._certificate_watch()
        self.assertEqual(self.host.certificate_retries, 3)

    def test_a_check_that_cannot_be_queued_does_not_fail_the_deploy(self):
        """The deploy ends done, says it in its log, and nothing half-written stays.

        The server's log keeps where it failed, not only its message.
        """
        executor = object.__new__(DeployInstanceExecutor)
        executor.env = self.env
        with patch.object(
            type(self.env["cloud.job"]), "enqueue", side_effect=RuntimeError("queue refused"),
        ), patch.object(DeployInstanceExecutor, "_sys") as said, self.assertLogs(
            "odoo.addons.incubacloud.models.abstract_executor", "WARNING",
        ) as logged:
            executor._watch_certificate(self.inst)
        self.inst.invalidate_recordset()
        self.assertFalse(self.inst.certificate_state)
        self.assertIn("queue refused", said.call_args.args[0])
        self.assertTrue(logged.records[0].exc_info)

    def test_nothing_to_wait_for_closes_what_was_pending(self):
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        self.inst.domain_ids.cert_resolver = "custom"
        with patch.object(type(self.env["cloud.job"]), "enqueue") as enqueue:
            self.assertFalse(self.inst._certificate_watch())
        enqueue.assert_not_called()
        self.assertFalse(self.inst.certificate_state)
        self.assertFalse(self._alerts(ALERT_PENDING))
        self.assertTrue(self.inst._certificate_ready())

    def test_a_rebuild_waits_only_for_a_new_name(self):
        self.inst._certificate_record({
            "state": "valid", "names": ["erp.cert.example.com"],
        })
        self.assertFalse(self.inst._certificate_names_changed())
        self.inst.domain_ids = [(0, 0, {"hostname": "new.cert.example.com"})]
        self.assertTrue(self.inst._certificate_names_changed())

    def test_a_rebuild_of_a_pending_instance_waits_again(self):
        self.inst._certificate_record({
            "state": "pending", "problem": "invalid",
            "names": ["erp.cert.example.com"],
        })
        self.assertTrue(self.inst._certificate_names_changed())


class _CheckCase(_CertCase):
    """Drive the check over fabricated handshakes and a fake clock."""

    def _executor(self, instances, wait, retry=None):
        executor = object.__new__(CheckCertificatesExecutor)
        executor.job = MagicMock(spec=type(self.env["cloud.job"]))
        executor.job.host_id = self.host
        executor.job.payload = {"instance_ids": instances.ids, "wait": wait}
        if retry is not None:
            executor.job.payload["retry"] = retry
        executor.job.id = 0
        executor.env = self.env
        executor._log_buffer = []
        self.now = 0.0

        def clock():
            return self.now

        async def sleep(seconds):
            self.now += seconds

        executor._clock = clock
        executor._sleep = sleep
        return executor

    def _run(self, executor, verdicts, acme_lines=""):
        """Run the check; *verdicts* says each name's Probe, by time.

        :param verdicts: ``callable(name, now) -> Probe``
        :return: the commands the server was asked to run
        """
        transport = MagicMock(spec=SSHTransport)
        commands = []

        async def run(command, timeout=None):
            commands.append(command)
            if "docker compose" in command:
                return CommandResult(acme_lines, 0)
            return CommandResult("", 0)

        transport.run.side_effect = run
        cadatas = []

        def probe(name, cadata=None):
            cadatas.append(cadata)
            return verdicts(name, self.now)

        with patch.object(check, "probe", side_effect=probe), \
                patch.object(CheckCertificatesExecutor, "_sys"), \
                patch.object(CheckCertificatesExecutor, "_check_cancel"):
            asyncio.run(executor.before_execute(transport))
            asyncio.run(executor.on_success({}))
        self.cadatas = cadatas
        self.inst.invalidate_recordset()
        self.host.invalidate_recordset()
        return commands

    @staticmethod
    def _retries(commands):
        return [c for c in commands if check.RETRY_FILE in c]


class TestTheWaitOfADeploy(_CheckCase):

    def test_a_certificate_that_comes_is_measured(self):
        self.inst.write({
            "certificate_state": "checking",
            "certificate_since": fields.Datetime.now() - timedelta(seconds=25),
        })
        commands = self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("valid", "issued by Let's Encrypt"),
        )
        self.assertEqual(commands, [])
        self.assertEqual(self.inst.certificate_state, "valid")
        self.assertGreaterEqual(self.inst.certificate_seconds, 25)
        self.assertEqual(self.inst.certificate_names, "erp.cert.example.com")
        self.assertIsNone(self.cadatas[0])

    def test_traefiks_own_certificate_waits_asks_once_and_ends_pending(self):
        commands = self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
            _FAILED_LINE.format(name="erp.cert.example.com"),
        )
        self.assertEqual(len(self._retries(commands)), 1)
        self.assertGreaterEqual(self.now, 180)
        self.assertEqual(self.inst.certificate_state, "pending")
        self.assertEqual(self.inst.certificate_problem, "invalid")
        self.assertIn("self-signed certificate", self.inst.certificate_detail)
        self.assertIn("Timeout during connect", self.inst.certificate_detail)
        self.assertTrue(self.host.certificate_retry_at)
        alert = self._alerts(ALERT_PENDING)
        self.assertEqual(len(alert), 1)
        self.assertIn("growing pauses, up to once a day", alert.message)
        self.assertFalse(self.inst._certificate_ready())

    def test_the_retry_comes_after_a_minute_and_the_certificate_after_it(self):
        commands = self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe(
                "valid" if now >= 70 else "invalid",
                "issued by Let's Encrypt" if now >= 70 else "self-signed certificate",
            ),
        )
        self.assertEqual(len(self._retries(commands)), 1)
        self.assertLess(self.now, 180)
        self.assertEqual(self.inst.certificate_state, "valid")
        self.assertFalse(self._alerts(ALERT_PENDING))

    def test_a_rate_limit_is_kept_apart_and_its_time_respected(self):
        self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
            _RATE_LIMITED_LINE.format(name="erp.cert.example.com"),
        )
        self.assertEqual(self.inst.certificate_problem, "rate_limited")
        self.assertEqual(
            self.host.certificate_retry_after, datetime(2026, 12, 16, 10, 23, 45),
        )
        self.assertIn("rate limit", self._alerts(ALERT_PENDING).message)
        self.assertIn("rateLimited", self._alerts(ALERT_PENDING).message)
        with patch.object(
            fields.Datetime, "now", return_value=datetime(2026, 12, 16, 9, 0),
        ):
            self.assertFalse(self.host._certificate_retry_allowed(deploy=True))

    def test_the_panel_is_not_quoted_the_authority_on_a_rate_limit(self):
        """Where alerts are handed over, the platform's twin keeps the line."""
        with patch.object(
            type(self.env["cloud.alert"]), "_provider_alerts_routed", return_value=True,
        ):
            self._run(
                self._executor(self.inst, wait=True),
                lambda name, now: check.Probe("invalid", "self-signed certificate"),
                _RATE_LIMITED_LINE.format(name="erp.cert.example.com"),
            )
        own = self._alerts(ALERT_PENDING).message
        self.assertNotIn("rateLimited", own)
        self.assertNotIn("168h", own)
        self.assertIn("asked to wait", own)
        self.assertIn("rateLimited", self._alerts(ALERT_PENDING_PROVIDER).message)

    def test_the_limit_on_failed_validations_waits_without_a_rate_limit(self):
        self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
            _FAILED_AUTHORIZATIONS_LINE.format(name="erp.cert.example.com"),
        )
        self.assertEqual(self.inst.certificate_problem, "invalid")
        self.assertEqual(
            self.host.certificate_retry_after, datetime(2026, 12, 16, 5, 12),
        )

    def test_a_first_wait_without_its_retry(self):
        """A rebuild of a pending instance waits, and does not ask again."""
        commands = self._run(
            self._executor(self.inst, wait=True, retry=False),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
        )
        self.assertEqual(self._retries(commands), [])
        self.assertGreaterEqual(self.now, 180)
        self.assertEqual(self.host.certificate_retries, 0)

    def test_an_expired_certificate_is_not_valid(self):
        self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("invalid", "certificate has expired"),
        )
        self.assertEqual(self.inst.certificate_state, "pending")

    def test_a_name_that_cannot_be_reached_is_pending_unchecked(self):
        self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("unreachable", "timed out"),
        )
        self.assertEqual(self.inst.certificate_problem, "unchecked")
        self.assertTrue(self._alerts(ALERT_PENDING))

    def test_a_staging_server_trusts_the_staging_roots(self):
        self.host.traefik_yml = _STAGING_YML
        self._run(
            self._executor(self.inst, wait=True),
            lambda name, now: check.Probe("valid", "issued by (STAGING) Let's Encrypt"),
        )
        self.assertEqual(self.cadatas, [check.staging_roots()])

    def test_the_platform_hears_of_it_where_alerts_are_handed_over(self):
        with patch.object(
            type(self.env["cloud.alert"]), "_provider_alerts_routed", return_value=True,
        ):
            self._run(
                self._executor(self.inst, wait=True),
                lambda name, now: check.Probe("invalid", "self-signed certificate"),
            )
        self.assertTrue(self._alerts(ALERT_PENDING))
        provider = self._alerts(ALERT_PENDING_PROVIDER)
        self.assertEqual(provider.audience, "provider")

    def test_a_check_that_could_not_run_leaves_it_pending(self):
        executor = self._executor(self.inst, wait=True)
        with patch.object(CheckCertificatesExecutor, "_sys"):
            asyncio.run(executor.on_abort(OSError("Connection refused")))
        self.assertEqual(self.inst.certificate_state, "pending")
        self.assertEqual(self.inst.certificate_problem, "unchecked")
        self.assertIn("Connection refused", self.inst.certificate_detail)
        self.assertTrue(self._alerts(ALERT_PENDING))


class TestTheCronsCheck(_CheckCase):

    def test_it_asks_again_once_and_does_not_wait_three_minutes(self):
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        commands = self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
        )
        self.assertEqual(len(self._retries(commands)), 1)
        self.assertLess(self.now, 60)

    def test_the_retries_of_one_server_space_out_up_to_a_day(self):
        """Ten minutes after the first, a hundred after the second, then a day."""
        self.assertEqual(certificate.RETRY_BACKOFF_S, (0, 600, 6000, 86400))
        self.host.write({
            "certificate_retries": 1,
            "certificate_retry_at": fields.Datetime.now() - timedelta(minutes=5),
        })
        commands = self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
        )
        self.assertEqual(self._retries(commands), [])
        self.assertEqual(self.now, 0)
        for retries, too_soon, due in (
            (0, timedelta(0), timedelta(0)),
            (1, timedelta(minutes=9), timedelta(minutes=10)),
            (2, timedelta(minutes=99), timedelta(minutes=100)),
            (3, timedelta(hours=23), timedelta(days=1)),
            (7, timedelta(hours=23), timedelta(days=1)),
        ):
            self.host.certificate_retries = retries
            with self.subTest(retries=retries):
                if too_soon:
                    self.host.certificate_retry_at = fields.Datetime.now() - too_soon
                    self.assertFalse(self.host._certificate_retry_allowed(deploy=False))
                self.host.certificate_retry_at = fields.Datetime.now() - due
                self.assertTrue(self.host._certificate_retry_allowed(deploy=False))

    def test_each_retry_counts_until_the_server_has_nothing_pending(self):
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        other = self._instance("cert-stg", ["stg.cert.example.com"])
        other._certificate_record({"state": "pending", "problem": "invalid"})
        commands = self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
        )
        self.assertEqual(len(self._retries(commands)), 1)
        self.assertEqual(self.host.certificate_retries, 1)
        # Valid, but another instance of the server is still pending.
        self.host.certificate_retry_at = fields.Datetime.now() - timedelta(minutes=10)
        self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe(
                "valid" if now else "invalid",
                "issued by Let's Encrypt" if now else "self-signed certificate",
            ),
        )
        self.assertEqual(self.inst.certificate_state, "valid")
        self.assertEqual(self.host.certificate_retries, 2)
        # Nothing pending any more: the next name starts at the beginning.
        self._run(
            self._executor(other, wait=False),
            lambda name, now: check.Probe("valid", "issued by Let's Encrypt"),
        )
        self.assertEqual(self.host.certificate_retries, 0)

    def test_a_certificate_that_came_closes_the_alert(self):
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        self.assertTrue(self._alerts(ALERT_PENDING))
        self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe("valid", "issued by Let's Encrypt"),
        )
        self.assertEqual(self.inst.certificate_state, "valid")
        self.assertFalse(self._alerts(ALERT_PENDING))

    def test_a_name_that_no_longer_asks_the_authority_is_not_pending(self):
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        self.inst.domain_ids.cert_resolver = "custom"
        commands = self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe("invalid", "self-signed certificate"),
        )
        self.assertEqual(commands, [])
        self.assertFalse(self.inst.certificate_state)
        self.assertFalse(self._alerts(ALERT_PENDING))

    def test_one_check_per_server_for_every_pending_instance(self):
        other = self._instance("cert-stg", ["stg.cert.example.com"])
        for inst in (self.inst, other):
            inst._certificate_record({"state": "pending", "problem": "invalid"})
        stopped = self._instance("cert-off", ["off.cert.example.com"])
        stopped._certificate_record({"state": "pending", "problem": "invalid"})
        stopped.running = False
        Job = type(self.env["cloud.job"])
        with patch.object(Job, "enqueue") as enqueue, patch.object(
            type(self.host), "_ssh_ready_hosts", autospec=True, return_value=self.host,
        ):
            self.env["cloud.instance"].cron_check_certificates()
        enqueue.assert_called_once()
        payload = enqueue.call_args.kwargs["payload"]
        self.assertEqual(sorted(payload["instance_ids"]), sorted((self.inst | other).ids))
        self.assertFalse(payload["wait"])

    def test_a_server_the_panel_cannot_reach_is_left_out(self):
        """As the restart check: no job that can only fail to connect."""
        self.inst._certificate_record({"state": "pending", "problem": "invalid"})
        with patch.object(type(self.env["cloud.job"]), "enqueue") as enqueue, patch.object(
            type(self.host), "_ssh_ready_hosts", autospec=True,
            return_value=self.env["cloud.host"],
        ):
            self.env["cloud.instance"].cron_check_certificates()
        enqueue.assert_not_called()

    def test_a_deploys_check_left_unanswered_is_taken_over(self):
        self.inst.write({
            "certificate_state": "checking",
            "certificate_since": fields.Datetime.now() - timedelta(minutes=11),
        })
        due = self.env["cloud.instance"]._certificate_due()
        self.assertEqual(due[self.host], self.inst)
        self.inst.certificate_since = fields.Datetime.now()
        self.assertFalse(self.env["cloud.instance"]._certificate_due())


class TestWhatTheInstanceAnswers(_CertCase):
    """``get_instance`` (the page, the assistant's tool) on a rate limit."""

    def setUp(self):
        super().setUp()
        self.inst._certificate_record({
            "state": "pending", "problem": "rate_limited",
            "names": ["erp.cert.example.com"],
            "detail": (
                "erp.cert.example.com: self-signed certificate\n"
                f"{certificate.AUTHORITY_LINE}too many certificates (50) already "
                "issued for \"example.com\" in the last 168h0m0s"
            ),
        })

    def _detail(self, routed):
        with patch.object(
            type(self.env["cloud.alert"]), "_provider_alerts_routed", return_value=routed,
        ):
            return self.inst._certificate_detail_shown()

    def test_a_managed_panels_user_is_not_quoted_the_authority(self):
        """Where alerts are handed over, as the panel's own alert does."""
        detail = self._detail(routed=True)
        self.assertNotIn("168h", detail)
        self.assertNotIn("example.com\"", detail)
        self.assertIn("erp.cert.example.com: self-signed certificate", detail)
        self.assertIn(certificate.RATE_LIMIT_UNQUOTED, detail)

    def test_the_provider_reads_the_authoritys_line(self):
        """A panel whose operator runs the authority's account: as it was."""
        self.assertEqual(self._detail(routed=False), self.inst.certificate_detail)

    def test_another_problem_is_told_as_it_is(self):
        self.inst.certificate_problem = "invalid"
        self.assertEqual(self._detail(routed=True), self.inst.certificate_detail)


class TestWhatThePageSaysToDo(_CertCase):
    """The user is sent to their DNS only when that can be the cause."""

    def _pending(self, inst, problem):
        inst._certificate_record({
            "state": "pending", "problem": problem,
            "names": inst.domain_ids.mapped("hostname"),
        })

    def test_a_domain_of_the_users_own_that_could_not_be_checked(self):
        own = self._instance("cert-own", ["erp.acme.example"])
        self._pending(own, "unchecked")
        self.assertTrue(own._certificate_check_dns())

    def test_a_name_of_the_platform_is_the_panels_to_look_at(self):
        self._pending(self.inst, "unchecked")
        self.assertFalse(self.inst._certificate_check_dns())

    def test_a_name_under_a_wildcard_written_with_its_star_is_the_panels(self):
        """A server's wildcard domain stored as ``*.x`` reads as ``x``."""
        self.host.wildcard_domain = "*.cert.example.com"
        self._pending(self.inst, "unchecked")
        self.assertFalse(self.inst._certificate_check_dns())

    def test_a_certificate_not_issued_yet_needs_nothing(self):
        own = self._instance("cert-own", ["erp.acme.example"])
        self._pending(own, "invalid")
        self.assertFalse(own._certificate_check_dns())

    def test_which_names_are_the_users_own(self):
        """Not under the server's wildcard domain, nor the domain itself."""
        self.assertTrue(self.inst._certificate_own_domain("erp.acme.example"))
        self.assertFalse(self.inst._certificate_own_domain("erp.cert.example.com"))
        self.assertFalse(self.inst._certificate_own_domain("ERP.Cert.Example.com"))
        self.assertFalse(self.inst._certificate_own_domain("cert.example.com"))
        self.assertFalse(self.inst._certificate_own_domain(""))


class TestWhichNameCanBeOpened(_CheckCase):
    """A pending instance is opened by a name that has its certificate.

    The check keeps the names it found without one
    (``certificate_missing``). The screens that offer to open the Odoo ask
    for the name they open: while the instance is pending, only a name the
    check judged and did not find missing is ready. A domain of the user's
    own that does not point at the server yet no longer hides the address
    of the platform that works.
    """

    PLATFORM = "erp.cert.example.com"
    OWN = "erp.acme.example"

    def setUp(self):
        super().setUp()
        self.inst.write({"domain_ids": [
            (0, 0, {"hostname": self.OWN, "cert_resolver": "letsencrypt"}),
        ]})

    def _pending_on_own(self):
        """Record a check that found only the user's own domain without one."""
        self.inst._certificate_record({
            "state": "pending", "problem": "invalid",
            "names": [self.PLATFORM, self.OWN], "missing": [self.OWN],
        })

    def test_the_check_keeps_the_names_without_a_certificate(self):
        self._run(
            self._executor(self.inst, wait=False, retry=False),
            lambda name, now: (
                check.Probe("valid", "issued by Let's Encrypt")
                if name == self.PLATFORM
                else check.Probe("invalid", "self-signed certificate")
            ),
        )
        self.assertEqual(self.inst.certificate_state, "pending")
        self.assertEqual(self.inst.certificate_missing, self.OWN)
        self.assertTrue(self.inst._certificate_ready(self.PLATFORM))
        self.assertFalse(self.inst._certificate_ready(self.OWN))
        self.assertFalse(self.inst._certificate_ready())

    def test_a_valid_check_leaves_nothing_missing(self):
        self._pending_on_own()
        self._run(
            self._executor(self.inst, wait=False),
            lambda name, now: check.Probe("valid", "issued by Let's Encrypt"),
        )
        self.assertEqual(self.inst.certificate_state, "valid")
        self.assertFalse(self.inst.certificate_missing)
        self.assertTrue(self.inst._certificate_ready(self.OWN))

    def test_nothing_is_ready_while_it_is_issued(self):
        self._pending_on_own()
        self.inst.certificate_state = "checking"
        self.assertFalse(self.inst._certificate_ready(self.PLATFORM))

    def test_a_name_the_check_did_not_judge_is_not_ready(self):
        """A check that could not run, one from before, another name."""
        self.inst._certificate_record({
            "state": "pending", "problem": "unchecked",
            "detail": "The check could not run: timeout",
        })
        self.assertFalse(self.inst._certificate_ready(self.PLATFORM))
        self.inst.certificate_names = f"{self.PLATFORM},{self.OWN}"
        self.assertFalse(self.inst._certificate_ready(self.PLATFORM))
        self._pending_on_own()
        self.assertFalse(self.inst._certificate_ready("shop.cert.example.com"))

    def test_a_name_that_asks_the_authority_for_nothing_is_ready(self):
        """Behind a CDN that answers with the host's own certificate, the
        address is never judged; a pending domain of the user's own does
        not hide it."""
        self.inst.domain_ids.filtered(
            lambda d: d.hostname == self.PLATFORM
        ).cert_resolver = "custom"
        self.inst._certificate_record({
            "state": "pending", "problem": "invalid",
            "names": [self.OWN], "missing": [self.OWN],
        })
        self.assertTrue(self.inst._certificate_ready(self.PLATFORM))
        self.assertFalse(self.inst._certificate_ready(self.OWN))
        self.assertFalse(self.inst._certificate_ready())


class TestTheOpenLinkNamesTheAddress(_CertCase):
    """The panel opens the Odoo by the address ``web.base.url`` names.

    Odoo writes ``web.base.url`` each time an administrator signs in with
    a password, with the address they came by. The panel's open link took
    the primary domain, the panel's name: an administrator who came that
    way put mail and portal links back on it until the next deploy
    (21-dec-2026). It now takes the domain of the user's own a deploy
    writes (``_served_domain``) once the check has judged it valid, and
    the primary domain until then.
    """

    PLATFORM = "erp.cert.example.com"
    OWN = "erp.acme.example"

    def _add_own(self, **vals):
        """Add the user's own domain as the Networking tab's save does."""
        self.env["cloud.instance.domain"].create(
            {"instance_id": self.inst.id, "hostname": self.OWN} | vals,
        )

    def _checked(self, state, missing=()):
        """Record a check of every name of the instance."""
        self.inst._certificate_record({
            "state": state, "problem": "invalid" if missing else False,
            "names": self.inst.domain_ids.mapped("hostname"),
            "missing": list(missing),
        })

    def test_only_the_panels_name(self):
        self._checked("valid")
        self.assertEqual(self.inst._open_domain(), self.PLATFORM)

    def test_the_users_own_domain_once_its_certificate_is_valid(self):
        self._add_own()
        self._checked("valid")
        self.assertEqual(self.inst.domain, self.PLATFORM)
        self.assertEqual(self.inst._open_domain(), self.OWN)

    def test_the_panels_name_while_the_own_domain_has_no_certificate(self):
        self._add_own()
        self._checked("pending", missing=[self.OWN])
        self.assertEqual(self.inst._open_domain(), self.PLATFORM)

    def test_the_own_domain_while_the_panels_name_is_pending(self):
        """The panel's name without a certificate, the own domain judged
        valid: the link opens the own domain and the page's flag, which
        judges the name it opens, says it is ready."""
        self._add_own()
        self._checked("pending", missing=[self.PLATFORM])
        self.assertEqual(self.inst.certificate_state, "pending")
        self.assertFalse(self.inst._certificate_ready(self.PLATFORM))
        open_domain = self.inst._open_domain()
        self.assertEqual(open_domain, self.OWN)
        self.assertTrue(self.inst._certificate_ready(open_domain))

    def test_the_panels_name_while_the_certificates_are_issued(self):
        self._add_own()
        self._checked("valid")
        self.inst.certificate_state = "checking"
        self.assertEqual(self.inst._open_domain(), self.PLATFORM)

    def test_an_own_domain_no_rebuild_serves_yet(self):
        """Added after the last check: no router serves it until a rebuild."""
        self._checked("valid")
        self._add_own()
        self.assertEqual(self.inst._open_domain(), self.PLATFORM)

    def test_an_own_domain_that_redirects_is_not_opened(self):
        """The address a deploy writes, which skips a redirect."""
        self._add_own(redirect_to=self.PLATFORM)
        self._checked("valid")
        self.assertEqual(self.inst._open_domain(), self.PLATFORM)
