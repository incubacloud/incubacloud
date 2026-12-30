from odoo import fields
from odoo.tools.translate import LazyTranslate

from .abstract_executor import AbstractSSHExecutor

_lt = LazyTranslate(__name__)

DISK_CRITICAL_THRESHOLD = 95  # % — mark host degraded and raise alert above this


class HostMetricsExecutor(AbstractSSHExecutor):
    """Collects static server specs (CPU cores, total RAM) and disk health.

    Runs silently in the background — stdout is suppressed, only a single
    system summary line is written to the job log.

    Can be triggered from the cron (every 5 min) or after any other job
    that may have altered disk state (e.g. a deployment).
    """

    _job_type = "host_metrics"
    # A job of the host: no instance to wait for.
    _waits_for_instance_jobs = False

    # Retry transient connection failures (host briefly unreachable) rather
    # than failing on the first blip; only alert if the host is still
    # unreachable after the last attempt. See AbstractExecutor.
    _retry_on_connection_loss = True
    # A probe: a server's restart neither holds it nor waits for it.
    _reboot_probe = True

    # Seconds after which a metrics-derived reading is considered stale
    # and the SSH fallback runs anyway. Comfortably above the 5-minute
    # cron so one skipped tick does not resurrect the SSH job.
    _METRICS_FRESH_SECONDS = 900

    def _metrics_cover_this_host(self):
        """True when node_exporter already supplies these figures.

        Retirement of the SSH telemetry (Fase 4 / A9), done the safe way:
        instead of deleting the job, it becomes a no-op while metrics are
        actually flowing — which is what frees the ``root.bg`` channel
        that would not survive ~100 targets. If the metrics stack is off,
        or its readings go stale, the SSH path resumes on its own. No
        window exists where nobody is collecting.
        """
        settings = self.env["cloud.settings"].sudo()._get_system()
        if not settings.metrics_enabled:
            return False
        host = self.job.host_id
        # ``metrics_last_seen``, not ``last_probed``: the latter is also
        # written by THIS job, so reading it made the fallback look at its
        # own footprint, conclude metrics were fresh and skip itself. With
        # agents that were never really installed, that degraded the
        # fallback from every 5 minutes to roughly every 15, oscillating —
        # precisely when it was the only thing collecting.
        if not host.metrics_last_seen:
            return False
        age = (fields.Datetime.now() - host.metrics_last_seen).total_seconds()
        return age <= self._METRICS_FRESH_SECONDS

    def get_commands(self):
        if self._metrics_cover_this_host():
            self._sys(
                "Host specs are being collected from metrics; skipping the "
                "SSH probe."
            )
            # Consumed by parse_results/on_success: with no commands the
            # readings would all parse as 0 and overwrite the good values
            # the metrics cron just wrote.
            self._skipped = True
            return []
        return [
            ("cpu_cores",    "nproc"),
            ("ram_total_gb", "free -b | awk '/^Mem:/ {printf \"%.1f\", $2/1073741824}'"),
            ("disk_usage",   "df / | awk 'NR==2 {gsub(/%/,\"\",$5); print $5}'"),
            ("disk_free_gb", "df -B1 / | awk 'NR==2 {printf \"%.1f\", $4/1073741824}'"),
        ]

    async def before_execute(self, transport):
        self._sys("Collecting host specs...")

    # Suppress raw command output — these are just numbers, not for display
    async def on_stdout(self, line):
        pass

    async def on_stderr(self, line):
        pass

    def parse_results(self, results):
        if getattr(self, "_skipped", False):
            return []
        self._cpu_cores    = int(self._safe_float(results.get("cpu_cores",    {}).get("stdout", "")))
        self._ram_total_gb =     self._safe_float(results.get("ram_total_gb", {}).get("stdout", ""))
        self._disk_usage   =     self._safe_float(results.get("disk_usage",   {}).get("stdout", ""))
        self._disk_free_gb =     self._safe_float(results.get("disk_free_gb", {}).get("stdout", ""))
        return []  # informational — never fails

    async def on_success(self, results):
        host = self.job.host_id
        if getattr(self, "_skipped", False):
            # Nothing was probed: the metrics cron owns these fields right
            # now. Writing here would overwrite good readings with zeros,
            # and the disk-critical branch below would then "resolve" a
            # real alert because it saw 0% used.
            return
        # We just ran commands over SSH, so the host is reachable: clear any
        # stale host-unreachable alert left by a previous outage.
        self._resolve_alert('host_unreachable')
        host.sudo().write({
            'cpu_cores':    self._cpu_cores,
            'ram_total_gb': self._ram_total_gb,
            'disk_usage':   self._disk_usage,
            'disk_free_gb': self._disk_free_gb,
            'last_probed':  fields.Datetime.now(),
        })

        if self._disk_usage >= DISK_CRITICAL_THRESHOLD:
            # Escalate to degraded only if currently compatible
            if host.status == 'compatible':
                host.sudo().write({'status': 'degraded'})
            self._alert(
                'disk_critical',
                _lt(
                    "Disk at %(pct)s%% — only %(free).1f GB free",
                    pct=int(self._disk_usage), free=self._disk_free_gb,
                ),
                level='critical',
            )
            self._sys(
                f"⚠ Disk critical: {int(self._disk_usage)}% used, "
                f"{self._disk_free_gb:.1f} GB free"
            )
            # A large disk this full may still have the room the Check
            # asks for: its low-disk alert must not wait for the usage
            # to drop.
            host._settle_check_disk_verdict()
        else:
            self._resolve_alert('disk_critical')
            host._settle_check_disk_verdict()
            # Restore to compatible only if we were the ones who degraded
            # it: not while the Check's own reason for it is open.
            if host.status == 'degraded' and not host._check_keeps_degraded():
                host.sudo().write({'status': 'compatible'})
            self._sys(
                f"✓ {self._cpu_cores} cores · "
                f"{self._ram_total_gb:.1f} GB RAM · "
                f"{int(self._disk_usage)}% disk "
                f"({self._disk_free_gb:.1f} GB free)"
            )



    def _safe_float(self, raw, default=0.0):
        try:
            return float((raw or '').strip())
        except (ValueError, TypeError):
            return default
