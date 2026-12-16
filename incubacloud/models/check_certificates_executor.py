"""Wait for the certificates of a server's instances, ask again, say it.

``check_certificates`` is a hidden job of a server, queued by the end of a
deploy (``wait``) and by ``cloud.instance.cron_check_certificates``. Why
apart from the deploy, and the rules on retries, are in
``cloud_instance_certificate``; how a name is judged, in
``_certificate_check``.

Everything happens in ``before_execute``: the names are judged from the
panel, the server is only asked to rewrite one dynamic document (the
retry) and to print its proxy's ACME lines. What was found is written by
the outcome hooks. A run that cannot reach the server or fails leaves its
instances ``pending``, with an alert: an unanswered check is not a valid
certificate.
"""
import asyncio
import time
from itertools import chain

from odoo import fields

from . import _certificate_check as check
from .abstract_executor import AbstractSSHExecutor, _redact_tokens
from .cloud_instance_certificate import AUTHORITY_LINE, RETRY_AT_S, SLOW_S, WAIT_S

#: Seconds between two rounds of handshakes while the check waits.
POLL_S = 10
#: How long the cron's check looks again after the retry it made: the
#: order of a name takes seconds; the three minutes of a deploy are not
#: repeated.
SETTLE_S = 30


class CheckCertificatesExecutor(AbstractSSHExecutor):
    """Judge the certificates of some instances of one server."""

    _job_type = "check_certificates"
    # A job of the server: it reads no instance's stack.
    _waits_for_instance_jobs = False
    # As ``host_reboot_check``: a server that does not answer for a
    # moment is tried again; one that stays away leaves the instances
    # pending once the attempts run out (``on_abort``).
    _retry_on_connection_loss = True

    #: The clock and the pause of the wait, on the class so a test can
    #: run the three minutes in none.
    _clock = staticmethod(time.monotonic)
    _sleep = staticmethod(asyncio.sleep)

    #: What ``before_execute`` found, by instance id, for the hooks.
    _found = None
    #: The retry made, and what the authority said to wait for.
    _retried_at = None
    _retry_after = None

    def _payload(self):
        """Return the job's payload.

        :rtype: dict
        """
        return self.job.payload or {}

    def _instances(self):
        """Return the instances to check: still there and deployed here.

        An instance moved, archived or undeployed since the job was
        queued is left out; its state is the next deploy's to set.

        :rtype: cloud.instance
        """
        ids = [int(i) for i in self._payload().get("instance_ids") or ()]
        return self.env["cloud.instance"].sudo().browse(ids).exists().filtered(
            lambda inst: inst.active and inst.deployed
            and inst.host_id == self.job.host_id
        )

    def _cadata(self):
        """Return the extra authorities to trust for this server, or None.

        The staging roots for a server whose Traefik asks the staging
        authority (QA's); nothing for any other.

        :rtype: str | None
        """
        host = self.job.host_id.sudo()
        if check.asks_staging(host.traefik_yml):
            return check.staging_roots()
        return None

    async def _probe_all(self, names, cadata):
        """Judge every name at once, each in a thread.

        :param names: hostnames
        :param str cadata: extra authorities, or None
        :return: ``{name: Probe}``
        :rtype: dict
        """
        probes = await asyncio.gather(*(
            asyncio.to_thread(check.probe, name, cadata) for name in names
        ))
        return dict(zip(names, probes))

    async def _retry(self, transport):
        """Make the server's Traefik ask again for its names without one.

        :param transport: an open transport to the server
        :return: whether the document was written
        :rtype: bool
        """
        stamp = fields.Datetime.now().strftime("%Y%m%dT%H%M%S")
        result = await transport.run(check.retry_command(stamp))
        if result.exit_status != 0:
            self._sys(
                "⚠ Could not write the proxy's retry document "
                f"({check.RETRY_FILE}, exit {result.exit_status})."
            )
            return False
        self._retried_at = fields.Datetime.now()
        self._sys(
            "Made the proxy ask the certificate authority again for every "
            "name of this server still without a certificate."
        )
        return True

    async def _answers(self, transport, names):
        """Return the proxy's last ACME line for each of *names*.

        :param transport: an open transport to the server
        :param names: hostnames still without a valid certificate
        :return: ``{name: (rate_limited, retry_after, line)}``
        :rtype: dict
        """
        result = await transport.run(check.acme_log_command(names))
        lines = _redact_tokens(result.stdout or "").splitlines()
        return {
            name: check.read_answer([line for line in lines if name in line])
            for name in names
        }

    async def before_execute(self, transport):
        """Wait, ask again once, and keep what each instance's names show.

        With ``wait`` (a deploy's), up to ``WAIT_S``, asking again after
        ``RETRY_AT_S`` unless the payload says ``retry`` false (the
        instance was pending already). Without (the cron's), one look,
        and when a retry is allowed one more after ``SETTLE_S``.

        :param transport: an open transport to the server
        """
        host = self.job.host_id.sudo()
        wait = bool(self._payload().get("wait"))
        names_of = {
            inst.id: inst._certificate_names() for inst in self._instances()
        }
        # An instance whose names no longer ask the authority (its domain
        # changed since) has nothing pending.
        self._found = {inst_id: {"state": False} for inst_id in names_of}
        names = sorted(set(chain.from_iterable(names_of.values())))
        if not names:
            self._sys("No name of these instances asks the certificate authority.")
            return
        cadata = self._cadata()
        if cadata:
            self._sys(
                "This server asks Let's Encrypt's staging authority: its "
                "roots are trusted for this check."
            )
        self._sys(f"Checking the certificate of: {', '.join(names)}.")
        started = self._clock()
        deadline = started + (WAIT_S if wait else SETTLE_S)
        valid_at, probes, retried = {}, {}, False
        retry_allowed = self._payload().get("retry", True) and (
            host._certificate_retry_allowed(deploy=wait)
        )
        while True:
            pending = [n for n in names if n not in valid_at]
            found = await self._probe_all(pending, cadata)
            probes.update(found)
            for name, result in found.items():
                if result.state == "valid":
                    valid_at[name] = fields.Datetime.now()
                    self._sys(
                        f"✓ {name}: {result.detail} "
                        f"({int(self._clock() - started)} s)."
                    )
            if len(valid_at) == len(names):
                break
            elapsed = self._clock() - started
            if not retried and retry_allowed and (not wait or elapsed >= RETRY_AT_S):
                retried = await self._retry(transport) or True
            elif not wait and not retried:
                # Nothing allowed to make it come sooner: one look only.
                break
            if self._clock() >= deadline:
                break
            await self._sleep(POLL_S)
            self._check_cancel()
        missing = [n for n in names if n not in valid_at]
        answers = await self._answers(transport, missing) if missing else {}
        for inst_id, inst_names in names_of.items():
            if not inst_names:
                continue
            self._found[inst_id] = self._judge(
                inst_names, probes, valid_at, answers,
            )

    def _judge(self, names, probes, valid_at, answers):
        """Return the outcome of one instance from what its names showed.

        :param names: the instance's names
        :param dict probes: ``{name: Probe}``, the last of each
        :param dict valid_at: ``{name: datetime}`` of the names found valid
        :param dict answers: ``{name: (rate_limited, retry_after, line)}``
        :return: the ``outcome`` of ``cloud.instance._certificate_record``
        :rtype: dict
        """
        missing = [n for n in names if n not in valid_at]
        if not missing:
            return {
                "state": "valid", "names": names,
                "valid_at": max(valid_at[n] for n in names),
                "detail": "\n".join(f"{n}: {probes[n].detail}" for n in names),
            }
        lines, problem = [], "invalid"
        for name in missing:
            probe = probes.get(name)
            rate_limited, retry_after, line = answers.get(name, (False, None, ""))
            # Kept whatever refused: the limit on failed validations says
            # when to come back too.
            if retry_after and (
                not self._retry_after or retry_after > self._retry_after
            ):
                self._retry_after = retry_after
            if rate_limited:
                problem = "rate_limited"
            elif probe and probe.state == "unreachable" and problem != "rate_limited":
                problem = "unchecked"
            lines.append(f"{name}: {probe.detail if probe else 'not checked'}")
            if line:
                lines.append(f"{AUTHORITY_LINE}{line}")
        return {
            "state": "pending", "names": names, "missing": missing,
            "problem": problem, "detail": "\n".join(lines),
        }

    def get_commands(self):
        """Nothing to run: the check happens in ``before_execute``."""
        return []

    async def on_success(self, results):
        """Write each instance's outcome and raise or close its alerts.

        And on the server, when it was asked again, how many times so far,
        and until when the authority said not to: the next checks read
        them. The count starts over once no instance of the server waits
        for its certificate.
        """
        host = self.job.host_id.sudo()
        host_vals = {}
        if self._retried_at:
            host_vals["certificate_retry_at"] = self._retried_at
            host_vals["certificate_retries"] = host.certificate_retries + 1
        if self._retry_after:
            host_vals["certificate_retry_after"] = self._retry_after
        if host_vals:
            host.write(host_vals)
        instances = self.env["cloud.instance"].sudo().browse(
            list(self._found or {}),
        ).exists()
        for inst in instances:
            outcome = self._found[inst.id]
            inst._certificate_record(outcome)
            if not outcome["state"]:
                self._sys(f"'{inst.name}': no name to wait for.")
            elif outcome["state"] == "valid":
                seconds = inst.certificate_seconds
                slow = " — slower than usual" if seconds > SLOW_S else ""
                self._sys(
                    f"✓ '{inst.name}': valid certificate, {seconds} s after "
                    f"its deploy ended{slow}."
                )
            else:
                self._sys(
                    f"⚠ '{inst.name}': certificate pending "
                    f"({inst.certificate_problem}). Checked again every 30 "
                    "minutes and asked for again with growing pauses, up to "
                    "once a day."
                )
                for line in (outcome.get("detail") or "").splitlines():
                    self._sys(f"  {line}")
        if host.certificate_retries and not host._certificate_waiting():
            host.write({"certificate_retries": 0})

    async def on_failure(self, results, errors):
        """A check that failed leaves its instances pending, said."""
        for err in errors:
            self._sys(f"✗ {err}")
        self._unchecked("; ".join(errors))

    async def on_abort(self, exc):
        """A check that never ran (server unreachable) leaves them pending."""
        self._sys(f"✗ {type(exc).__name__}: {exc}")
        self._unchecked(f"{type(exc).__name__}: {exc}")

    def _unchecked(self, why):
        """Mark the job's instances pending because nothing could be judged.

        Only those not already valid: a later check that failed says
        nothing against a certificate already seen valid.

        :param str why: what kept the check from running
        """
        for inst in self._instances():
            if inst.certificate_state == "valid":
                continue
            inst._certificate_record({
                "state": "pending", "problem": "unchecked",
                "detail": f"The check could not run: {why}"[:1000],
            })
