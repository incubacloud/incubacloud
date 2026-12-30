import json
import re
import shlex
from contextlib import suppress
from datetime import datetime, timedelta
from datetime import timezone as tz
from operator import itemgetter

from odoo import fields as odoo_fields
from odoo.tools.translate import LazyTranslate

from . import _relay_oauth
from ._odoo_versions import health_probe
from .abstract_executor import NOT_ONEOFF, AbstractSSHExecutor
from .cloud_alert import alert_text

_lt = LazyTranslate(__name__)

# Alert thresholds
# 95 % for 30 min: a panel's Odoo plateaued at 87-92 % of its limit for
# days and raised the alert with nothing wrong (5-Nov-2026). See
# docs/architecture.md, "Memory an instance is deployed with".
_MEM_WARN_PCT = 95.0      # memory % that triggers a warning once sustained
_CPU_WARN_PCT = 90.0      # CPU %    that triggers a warning once sustained
_ERROR_GROUPS_WARN = 1    # number of distinct ERROR fingerprints since last check
_ERROR_LINES_HEAD = 1500  # cap raw log lines fetched (headers + context)
_ERROR_GROUPS_MAX = 10    # cap distinct fingerprints shipped in the payload
_ERROR_SAMPLE_PER_GRP = 3 # raw lines kept per fingerprint for the payload
_ERROR_CONTEXT_LINES = 60 # log lines captured after each ERROR header

# How long an ``instance_error_logs`` alert must go unseen before a
# clean cycle closes it. See ``_resolve_error_logs_when_quiet``.
_ERROR_QUIET_HOURS = 24

# Shape of the traceback stored per group. An Odoo traceback reaches
# the failing line through ``ir_cron`` → ``ir_actions`` → ``safe_eval``
# → the addon → the ORM: the frames at the top are the same in every
# cron failure, and the exception type and message — the only lines
# that say *what* broke — are the last ones. So trimming always eats
# the middle, and the tail is the last thing to go.
_ERROR_CONTEXT_HEAD = 6           # first lines kept: where it was called from
_ERROR_CONTEXT_TAIL = 14          # last lines kept: the exception itself
_ERROR_CONTEXT_LINE_CHARS = 300   # per-line cap before anything is stored
_ERROR_CONTEXT_MAX_LINES = 200    # accumulation guard for a log in a loop
_ERROR_CONTEXT_SKIPPED = '… %d line(s) skipped …'

#: One line per container of the stack's own — its service, its state,
#: and the state again with a running container's healthcheck verdict in
#: brackets, the three columns ``docker compose ps -a --format`` used to
#: give — and an empty one for a one-off (see ``NOT_ONEOFF``). From
#: compose 2.29 on, ``ps`` lists a one-off under its service's name: a
#: running ``odoo shell`` passed for a stopped odoo, and its own failing
#: healthcheck for an unhealthy one.
_STATE_FORMAT = (
    NOT_ONEOFF
    + '{{index .Config.Labels "com.docker.compose.service"}}\t'
    '{{.State.Status}}\t'
    '{{.State.Status}}'
    '{{if and .State.Running .State.Health}} ({{.State.Health.Status}}){{end}}'
    '{{end}}'
)

#: The ``http_health`` step's request, by the series' ``HEALTH_PROBES``.
#: ``-f`` fails it on any error status; ``version_info`` also has to give
#: Odoo's version, since an error of JSON-RPC is a 200. The same requests
#: as ``scripts/move_health_wait.sh``.
_HTTP_HEALTH = {
    'web-health': (
        "curl -sf --max-time 15 http://localhost:8069/web/health "
        "> /dev/null 2>&1"
    ),
    'version-info': (
        "curl -sf --max-time 15 -H 'Content-Type: application/json' "
        "--data '{\"jsonrpc\":\"2.0\",\"method\":\"call\",\"params\":{}}' "
        "http://localhost:8069/web/webclient/version_info "
        "2> /dev/null | grep -q '\"server_version\"'"
    ),
}

# ── Odoo log archive watchdog ─────────────────────────────────────────
# Odoo writes its log to ``logs/odoo.log`` on the host (see
# ``deploy_instance_executor._odoo_command``). The file has two silent
# failure modes, and an instance suffering either looks perfectly
# healthy from every other angle this probe measures.
_LOG_STDOUT_LEAK_LINES = 5          # Odoo lines still on stdout ⇒ fallback
_LOG_MAX_BYTES = 512 * 1024 * 1024  # a live log this big ⇒ nothing rotates it
_LOG_ARCHIVE_TAIL = 5000            # lines read back from the newest archive
_LOG_LIVE_TAIL = 20000              # lines read back from the live file
_LOG_SINCE_GRACE_MIN = 5            # clock-skew margin on the cutoff
# A job that stops the database on purpose leaves in the log the
# connections it cut, up to its very end: in alerts 3193, 3194, 3201,
# 3202 and 3203 (October 2026) the last of them was logged half a minute
# to a minute before the job's ``date_done``. The window never opens
# before that end plus this margin (``_stop_jobs_tail_end``), which
# absorbs a container clock running ahead of ours and the workers the
# job killed reconnecting as it ends. An error logged within it after
# such a job is not read.
_STOP_JOB_TAIL_MIN = 1

#: Odoo's own line prefix: date, time with fractional seconds, pid.
#: Used both to tell the probe's window apart and to spot Odoo output
#: that is still going to the container instead of the file.
_ODOO_LINE_GREP = (
    r'^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}[.,]\d+\s+\d+\s'
)

#: Keep the lines logged at or after ``c``, and the lines that follow
#: them without a timestamp of their own — a traceback belongs to the
#: header above it, so filtering it out by timestamp would throw away
#: exactly the context the alert exists to carry. Intervals are spelled
#: out because mawk (Debian's default awk) is the one reading this.
_AWK_SINCE_PROG = (
    "match($0, /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] "
    "[0-9][0-9]:[0-9][0-9]:[0-9][0-9]/) "
    "{ keep = (substr($0, RSTART, RLENGTH) >= c) } keep"
)

#: The live file, and only as a regular file. ``logs/`` belongs to the
#: container's uid and the probe runs on the host as the SSH user, so
#: a symlink put in its place from inside the container must not be
#: followed — by ``tail`` here nor by ``stat`` in the health reading.
_LIVE_LOG_IS_REGULAR = "[ -f logs/odoo.log ] && [ ! -L logs/odoo.log ]"

#: Newest archived day, chosen among regular files with logrotate's
#: shapes only — the same reason: ``ls -1t logs/odoo.log.*`` would
#: happily pick a planted link as "the newest" and ``zcat`` would read
#: whatever host file it points at into the error sample.
_NEWEST_ARCHIVE = (
    "find logs -maxdepth 1 -type f -regextype posix-extended "
    "-regex 'logs/odoo\\.log\\.[0-9]{4}-[0-9]{2}-[0-9]{2}(\\.gz)?' "
    "-printf '%T@ %p\\n' 2>/dev/null | sort -rn | head -1 | cut -d' ' -f2-"
)
_ERROR_CONTEXT_CHARS = 4000  # hard cap on the context stored per group

# Hysteresis: how many consecutive cycles must stay above the CPU
# threshold (and fail HTTP) before we surface the alert. With the cron
# firing every 5 min, a value of 2 means "the symptom was there twice in
# 10 min". Single-cycle spikes (deploys we missed gating on, GC pauses,
# transient bursts) are dropped on the floor.
_STREAK_REQUIRED = 2

# Workers recycled for memory. Odoo logs this line at INFO when a worker
# passes ``limit_memory_soft`` and is replaced after its request
# (``Worker.check_limits`` in ``odoo/service/server.py``). The panel's
# soft limit never goes below 640 MiB of virtual size and a worn worker
# measured 480-500 MB (5-Nov-2026): a few recycles a day are the limit
# doing its job, but more than ``_RECYCLE_WARN_PER_HOUR`` in an hour —
# one every five minutes — means the workers cross it as soon as they
# warm up, the floor is too low for that instance's work, and each
# request after a recycle starts on a cold worker. Silent until the
# review of 5-Nov-2026; see docs/architecture.md, "Memory an instance is
# deployed with". The digits in parentheses keep the probe's own command,
# echoed into a panel's log, from matching.
_RECYCLE_GREP = (
    r'odoo\.service\.server: Worker \(\d+\) virtual memory limit '
    r'\(\d+\) reached'
)
_RECYCLE_WINDOW_MIN = 60
_RECYCLE_WARN_PER_HOUR = 12

# Memory has a streak of its own: six cycles, 30 minutes. Odoo's memory
# rises in steps and stays up until its workers recycle, so a reading
# above the threshold for ten minutes says little; half an hour says the
# workers are not coming down. See docs/architecture.md.
_MEM_STREAK_REQUIRED = 6

# Job types that legitimately drive CPU / memory / log noise on the
# instance and would produce false-positive alerts if the health probe
# ran concurrently. When any of these has an *active* cloud.job pointing
# at the same instance, we skip the entire health pass — we still bump
# ``last_health_check`` so the schedule doesn't drift and the SPA shows
# a fresh timestamp.
_BLOCKING_JOB_TYPES = (
    'deploy_instance',
    'rebuild_instance',
    'full_setup',
    'restore_instance',
    # It stops Odoo while the database is replaced. Graded in that window,
    # the instance goes to ``error``, and an instance being revived back to
    # draft with its restore still running.
    'backup_restore',
)

# Odoo log line prefix: "2026-05-17 18:30:21,415 1 ERROR devel module.path: "
# We strip the timestamp+pid+db so identical errors at different times
# collapse into one fingerprint.
_LOG_PREFIX_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}\s\d{2}:\d{2}:\d{2}[.,]\d+\s+\d+\s+'
)
# Generic digit runs (record ids, durations, addresses) get masked
# so "Record 42 not found" and "Record 9123 not found" share a fingerprint.
# Greedy on any 1+ digit run — for log dedupe purposes single-digit
# codes are just as much noise as longer ones.
_DIGIT_RUN_RE = re.compile(r'\b\d+\b')
# Hex / pointer-like runs (object ids, memory addrs) — same treatment.
_HEX_RUN_RE = re.compile(r'\b0x[0-9a-fA-F]+\b')
_FINGERPRINT_MAX_LEN = 160
# Same anchor as the remote grep, applied on our side to tell an ERROR
# header from the traceback lines ``grep -A`` prints after it. Those
# carry no level field, which is exactly why the anchored grep used to
# drop them — and why an alert could never be diagnosed once the
# container had been recreated.
_ERROR_HEADER_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}[.,]\d+\s+\d+\s+'
    r'(ERROR|CRITICAL)\s'
)
# Any Odoo log record, at any level. ``grep -A`` keeps printing for a
# fixed number of lines after each ERROR header, so once the traceback
# is over what arrives is simply the next record — INFO more often than
# not. That is not context: filing it under the header spent the tail
# budget that exists to keep the exception itself.
_LOG_LINE_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}[.,]\d+\s+\d+\s+'
    r'(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s'
)
# Conflicts Odoo gets past by itself (20-dec-2026). Two transactions
# meeting on a row or a lock lose one of them to one of PostgreSQL's
# three concurrency errors, the ones Odoo runs a request or a job again
# for, up to five times (``PG_CONCURRENCY_EXCEPTIONS_TO_RETRY`` in
# ``odoo/service/model.py``). ``odoo.sql_db`` logs the losing query at
# ERROR, as ``bad query:`` with the query on the header line and
# ``ERROR: <PostgreSQL's message>`` under it, before anyone knows the
# next try goes through; and the bus's worker logs the traceback of a
# failed fetch, then fetches again. Each raised an alert nobody could act
# on: a panel's first steps (``cloud_first_step``), the registry's lock
# while modules install, the website visitor's upsert (alert 3195,
# October 2026), the request counters of the platform's production
# (alerts 3278, 3282, 3295, 3297). Those two records, ending on one of
# the three, are left out whatever the table. A request that runs out of
# tries fails under a header of its own (``odoo.http``, queue_job, a
# ``_logger.exception``), and code that swallows the conflict fails on
# its next query with another error; both stay incidents. So that two
# writers meeting all day long are not hidden either, the ones left out
# are counted (``_grade_concurrency_conflicts``).
_BAD_QUERY_HEADER = 'odoo.sql_db: bad query:'
_BUS_FETCH_HEADER = (
    'odoo.addons.bus.bus_dispatcher:', 'failed to fetch notifications',
)
#: PostgreSQL's messages for the three errors, as ``sql_db`` writes them
#: after ``ERROR:``: SerializationFailure (40001: "… concurrent update",
#: "… concurrent delete"), DeadlockDetected (40P01) and LockNotAvailable
#: (55P03: a lock timeout, or ``NOWAIT`` finding the lock taken).
_CONCURRENCY_MESSAGES = (
    'could not serialize access due to',
    'deadlock detected',
    'canceling statement due to lock timeout',
    'could not obtain lock',
)
#: The same three as a traceback names them.
_CONCURRENCY_RAISED_RE = re.compile(
    r'^psycopg2\.errors\.(?:SerializationFailure|DeadlockDetected'
    r'|LockNotAvailable)$'
)
#: An exception's line in a traceback: a dotted class name at the start
#: of the line, then its message. Frames are indented, and the lines a
#: PostgreSQL message carries after it (``DETAIL:``, ``HINT:``) have no
#: dot before their colon.
_RAISED_LINE_RE = re.compile(r'^[A-Za-z_]\w*(?:\.\w+)+(?=:|$)')
#: The table a logged query writes or reads first. The query is a bytes
#: repr, so its newlines are a literal ``\n``.
_QUERY_TABLE_RE = re.compile(
    r'\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|FROM)(?:\s|\\n)+"?(\w+)'
)
#: A log record's date and hour, and its full timestamp.
_LOG_STAMP_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})\s(\d{2}):\d{2}:\d{2}[.,]\d+')
# More conflicts left out than this in a day raise
# ``instance_concurrency_conflicts``, a warning. Odoo getting past one now
# and then is the retry doing its job; dozens a day say two writers keep
# meeting, and the message says where. Counted by the hour, over the
# last ``_CONCURRENCY_WINDOW_HOURS`` hours, on
# ``cloud.instance.concurrency_conflicts``.
_CONCURRENCY_WARN_PER_DAY = 20
_CONCURRENCY_WINDOW_HOURS = 24
_CONCURRENCY_TOP_SOURCES = 5   # sources named in the warning
# Odoo's web controller logs as ERROR a request for the ``.map`` of an
# asset that was not generated in debug mode. It comes from a browser
# with developer tools open (or a crawler) asking for a sourcemap, so it
# is neither a failure of the instance nor of its owner (alert seen in
# production, 9-nov-2026). Logger and message must both match: any other
# ERROR of that logger stays an incident.
_SOURCEMAP_NOISE_HEADER = (
    'odoo.addons.web.controllers.binary:',
    '.map should have been generated through debug assets',
)

#: A route in ``/proc/net/route``: its interface, then its destination
#: in hexadecimal. The header line starts with ``Iface``, which says the
#: file was read at all.
_ROUTE4_RE = re.compile(r'^(\S+)\t[0-9A-Fa-f]{8}\t', re.MULTILINE)
_ROUTE4_HEADER_RE = re.compile(r'^Iface\t', re.MULTILINE)
#: A route in ``/proc/net/ipv6_route``: its destination, eight more
#: hexadecimal fields, then its device.
_ROUTE6_RE = re.compile(
    r'^([0-9a-f]{32})(?: [0-9a-f]+){8} +(\S+)[ \t]*$', re.MULTILINE,
)
#: IPv6 destinations every interface that is up has, in any namespace:
#: link-local (fe80::/10) and multicast (ff00::/8).
_ROUTE6_LINK_ONLY = ('fe8', 'fe9', 'fea', 'feb', 'ff')
#: The exit status the ``gatekeeper_network`` command appends.
_ROUTES_RC_RE = re.compile(r'^rc=(\d+)$', re.MULTILINE)


# What the ``relay_delivery`` step keeps of ``postqueue -j``: per deferred
# message its age and why each recipient waits, without who wrote to
# whom; the oldest first, twenty at most. A recipient the server refused
# (``_relay_oauth.recipient_only``) is left out before the twenty are
# chosen, and a message with nothing else with it: old mail to a full
# mailbox must not push the relay's own failures out of the list. Runs
# with the relay's python3 (docker-mailserver ships it).
_RELAY_QUEUE_REDUCER = r"""
import json, re, sys, time
now = time.time()
address = re.compile(r"[^\s<>()\[\];:,\"]+@[^\s<>()\[\];:,\"]+")
msgs = []
deferred = 0
for line in sys.stdin:
    try:
        m = json.loads(line)
    except ValueError:
        continue
    if m.get("queue_name") != "deferred":
        continue
    deferred += 1
    reasons = sorted({
        address.sub("<address>", r.get("delay_reason") or "")[:300]
        for r in m.get("recipients") or []
        if not (r.get("delay_reason") or "").rstrip().endswith(%(rcpt)r)
    })
    if not reasons:
        continue
    msgs.append({"age": int(now - (m.get("arrival_time") or now)), "reasons": reasons})
msgs.sort(key=lambda m: -m["age"])
print(json.dumps({"deferred": deferred, "oldest": msgs[:20]}))
""" % {"rcpt": _relay_oauth.RECIPIENT_ONLY}
_RELAY_SECTION_RE = re.compile(r"^== (status|queue|sent|lifetime)$")
_RELAY_RC_RE = re.compile(r"^rc=(\d+)$", re.MULTILINE)
_QUEUE_LIFETIME_RE = re.compile(r"^(\d+)([smhdw]?)$")
_QUEUE_LIFETIME_UNITS = {
    "s": ("second", 1), "m": ("minute", 60), "h": ("hour", 3600),
    "d": ("day", 86400), "w": ("week", 604800),
}
#: How an alert names a time in each of those units, one or several.
_QUEUE_LIFETIME_NAMES = {
    "second": _lt("%s second"), "seconds": _lt("%s seconds"),
    "minute": _lt("%s minute"), "minutes": _lt("%s minutes"),
    "hour": _lt("%s hour"), "hours": _lt("%s hours"),
    "day": _lt("%s day"), "days": _lt("%s days"),
    "week": _lt("%s week"), "weeks": _lt("%s weeks"),
}


class InstanceHealthExecutor(AbstractSSHExecutor):
    """Checks the health of a deployed doodba instance.

    Checks performed:
    1. Container state — is the ``odoo`` container running?
    2. HTTP health — does Odoo respond on port 8069? (exec inside container)
    3. CPU / memory snapshot — one ``docker stats --no-stream`` reading.
       Combined with a per-instance streak counter, an alert is only
       raised after ``_STREAK_REQUIRED`` consecutive cycles above the
       threshold for CPU and ``_MEM_STREAK_REQUIRED`` for memory —
       single-cycle spikes are intentionally ignored.
    4. Error logs — fetch up to ``_ERROR_LINES_HEAD`` ERROR lines since
       the last check and dedupe them into fingerprint groups. The
       alert payload carries the groups so the operator does not need
       to SSH into the host to see *which* errors fired.
    5. Under a gatekeeper (template v10) — is ``odoo`` in the network
       of the gatekeeper running now, that is, has it a route through an
       interface other than its loopback? Graded with the HTTP check,
       which runs inside odoo's network and cannot tell.
    6. Memory recycles — how many workers Odoo replaced for passing
       ``limit_memory_soft`` in the last hour; more than
       ``_RECYCLE_WARN_PER_HOUR`` raises ``instance_memory_recycling``.
    7. A production's mail relay — whether it delivers to its server:
       the mail its queue defers and why, its OAuth2 token, and the last
       mail it delivered (``_grade_relay``). A failure raises
       ``smtp_relay_failing``, which only a delivery resolves.

    Skipped entirely when an intrusive job (deploy / rebuild / restore /
    full setup) is in flight on the same instance, or a host job that
    stops the instances of its host is in flight there: those jobs are
    the only ones that legitimately drive resource usage and log noise
    above the thresholds, so probing during them is pure noise. Once
    one of them has ended, the error window opens after its end
    (``_stop_jobs_tail_end``).

    State writes on ``cloud.instance``:
    - Container down  → ``running=False``, ``status='error'``
    - Up + issues     → ``running=True``,  ``status='warning'`` or ``'error'``
    - All clear       → ``running=True``,  ``status='ok'``

    Instance-scoped alert codes: ``instance_down``, ``instance_unresponsive``,
    ``instance_high_cpu``, ``instance_high_memory``, ``instance_error_logs``,
    ``instance_memory_recycling``, ``instance_concurrency_conflicts``,
    ``smtp_relay_failing``.
    """

    _job_type = "instance_health"

    # Retry transient connection failures (host briefly unreachable) rather
    # than failing on the first blip; only alert if the host is still
    # unreachable after the last attempt. See AbstractExecutor.
    _retry_on_connection_loss = True
    # A probe: a server's restart neither holds it nor waits for it; it
    # skips its pass while the restart runs (``host_reboot`` is one of
    # ``cloud.job._get_health_blocking_host_job_types``).
    _reboot_probe = True
    # Nor does it wait for the instance's jobs: it skips its pass while one
    # that disturbs the instance runs (``_blocking_job_types``), and a
    # probe held back would leave the instance's state stale.
    _waits_for_instance_jobs = False

    # Class attribute so layered modules can extend the blocking set
    # with their own intrusive job types (e.g. their own deploy and
    # rebuild flows) without touching this module.
    _blocking_job_types = _BLOCKING_JOB_TYPES

    # While the check runs (``run``) its log is held in memory, until it
    # ends (``_log_settled``). A cycle that passed (``_verdict``, see
    # ``_pass``) and reported nothing through ``_inst_alert`` — no alert,
    # not even the suspicion of one (``_alerted``) — keeps only its
    # verdict: the readings are on the instance already. Written in full
    # every five minutes for every instance, those logs were 83% of the
    # panel's job log rows (19-oct-2026). Any other cycle keeps its whole
    # log, a job refused before it ran included: nothing is held then.
    _log_settled = True
    _verdict = None
    _alerted = False

    # What ``parse_results`` read of the network odoo runs in under a
    # gatekeeper (see ``_parse_gatekeeper_network``); None when not read.
    _gatekeeper_network = None

    # What ``parse_results`` read of the relay (``_parse_relay_delivery``):
    # None when the step did not run.
    _relay_delivery = None

    # Whether the pass was skipped for a host job alone (see
    # ``_is_blocked_by_active_job``): the skip then leaves the streaks
    # and the alerts as they were.
    _skipped_for_host_job = False

    # ── Helpers ────────────────────────────────────────────────────────────

    def _inst(self):
        return self.job.instance_id

    def _state_only(self):
        """Whether this probe only reads what the instance is now.

        Asked for by ``cloud.instance._refresh_state_now`` when something
        has just acted on the instance: it reads its containers and
        whether Odoo answers, and writes what the panel shows of them
        (``service_states``, ``running``). It leaves the streaks, the
        alerts, ``status`` and ``last_health_check`` to the cycle of
        ``cron_instance_health``: their hysteresis counts cycles five
        minutes apart, and a probe right after a restart or between two
        commands is not one of them.

        :returns: True for a probe whose payload asks for ``state_only``
        """
        return bool((self.job.payload or {}).get('state_only'))

    def _is_blocked_by_active_job(self):
        """True iff another active job on the same instance would make
        the resource snapshot meaningless (deploy/rebuild/etc.), or a
        host job on its host that stops it (``_stopping_jobs_domain``).

        Notes in ``_skipped_for_host_job`` whether only a host job blocks
        it: such a job (the backup of a whole host, say) stops the
        instance for a while and changes nothing in it, so what the
        streaks measured and the alerts say still stands. A job of the
        instance's own replaces it.
        """
        inst = self._inst()
        if not inst:
            return False
        Job = self.env['cloud.job']
        # Running, not waiting: a rebuild queued behind another job has
        # touched nothing yet, and must not silence the instance's health.
        running = [
            ('state', 'in', Job._running_states),
            *self._stopping_jobs_domain(),
        ]
        if not Job.search_count(running):
            return False
        self._skipped_for_host_job = not Job.search_count(
            [*running, ('instance_id', '=', inst.id)],
        )
        return True

    def _stopping_jobs_domain(self):
        """Return the domain of the jobs that stop this instance on purpose.

        Its own jobs of the probe's list (``_blocking_job_types``) or of
        an addon's (``cloud.job._get_health_blocking_job_types``), and
        the host jobs of its host that an addon lists
        (``cloud.job._get_health_blocking_host_job_types``) — a backup
        that copies every instance of the host, say. This probe's own
        job is left out.

        :return: a ``cloud.job`` domain, in any state
        :rtype: list
        """
        inst = self._inst()
        Job = self.env['cloud.job']
        codes = set(self._blocking_job_types) | Job._get_health_blocking_job_types()
        domain = [
            ('instance_id', '=', inst.id),
            ('job_type_id.code', 'in', list(codes)),
        ]
        host_codes = Job._get_health_blocking_host_job_types()
        if host_codes:
            domain = [
                '|', '&', *domain,
                '&', '&',
                ('host_id', '=', inst.host_id.id),
                ('instance_id', '=', False),
                ('job_type_id.code', 'in', list(host_codes)),
            ]
        return [('id', '!=', self.job.id), *domain]

    def _stop_jobs_tail_end(self, after):
        """Return when the log stops holding the tail of a stopping job.

        A job that stops the instance's database on purpose
        (``_stopping_jobs_domain``) cuts every connection Odoo holds, and
        Odoo logs each one as an ERROR: the job runner retrying, the cron
        worker exiting, the server refused while ``db`` shuts down. The
        probe skips its pass while the job runs, but the first one after
        it read from the previous check, less the clock-skew grace, and
        found them all (alerts 3193, 3194, 3202 and 3203 after a rebuild,
        3201 during the backup of the instance's host; October 2026).
        Only a job that ended ``done`` has a ``date_done``; a failed one
        moves nothing, and has an alert of its own.

        :param datetime after: where the window would start otherwise
        :return: the ``date_done`` of the last such job plus
            ``_STOP_JOB_TAIL_MIN``, when that is later than *after*;
            None otherwise
        :rtype: datetime or None
        """
        tail = timedelta(minutes=_STOP_JOB_TAIL_MIN)
        last = self.env['cloud.job'].search(
            [('date_done', '>', after - tail), *self._stopping_jobs_domain()],
            order='date_done desc',
            limit=1,
        )
        return last.date_done + tail if last else None

    def _odoo_stop_is_expected(self):
        """Whether a stopped-but-present ``odoo`` container is normal.

        Core has no concept of scheduled sleep, so this is always
        False and a stopped ``odoo`` keeps raising ``instance_down``.
        Layered modules override it for an app they stop on purpose
        while its companions stay up. Only consulted when the container
        *exists*: a missing container is never expected and always
        alerts.
        """
        return False

    def _stack_stop_is_expected(self):
        """Whether this instance's whole stack being stopped is normal.

        Always False in core: it knows of no legitimate reason for every
        container of a deployed instance to be down, so a stopped stack
        is an incident. A layer that parks instances on purpose — stops
        them whole and means to leave them that way — overrides this.

        Wider than :meth:`_odoo_stop_is_expected`, which excuses only
        ``odoo`` and keeps grading the companions because they must stay
        up while it sleeps; here nothing is meant to be running, so
        nothing is graded. Consulted under the same condition: only when
        the ``odoo`` container exists, since a missing one is never
        expected.
        """
        return False

    # ── AbstractSSHExecutor interface ─────────────────────────────────────

    def run(self):
        """Run the check holding its log until it ends (``_async_entry``).

        :returns: what ``AbstractExecutor.run`` returns
        """
        self._log_settled = False
        return super().run()

    async def _async_entry(self):
        """Run the check, then let its held log through.

        :raises Exception: whatever the check raised; a check that
            raised has no verdict, so its log is kept whole
        """
        try:
            await super()._async_entry()
        except BaseException:
            self._verdict = None
            raise
        finally:
            self._log_settled = True

    def _flush_logs(self):
        """Write the log once the check has ended, whole unless it passed.

        Nothing is written while the check runs. A cycle that passed
        without raising an alert keeps only its verdict; any other keeps
        every line.

        :returns: number of ``cloud.job.log.chunk`` rows created
        """
        if not self._log_settled:
            return 0
        if self._verdict and not self._alerted:
            self._log_buffer[:] = [(self._verdict, 'system')]
        return super()._flush_logs()

    def _pass(self, verdict):
        """Close a cycle that found nothing, with *verdict* as its last line.

        :param str verdict: the line that says how the instance was found;
            the only one its log keeps unless an alert was raised
        """
        self._sys(verdict)
        self._verdict = verdict

    async def before_execute(self, transport):
        inst = self._inst()
        self._sys(f"Checking health of '{inst.name}'…")
        self._skipped = self._is_blocked_by_active_job()

    def _error_lines_command(self, d, since, cutoff):
        """Return the command that samples ERROR lines for this cycle.

        Reads the log file on the host — the copy that survives a
        rebuild, which is what makes the sample still explain an error
        an hour after the container that raised it was replaced — and
        falls back to the container's output for an instance that has
        not been rebuilt since file logging shipped.

        The newest archive is read alongside the live file because
        rotation happens at midnight and this window straddles it once
        a day; both are bounded so a runaway log cannot blow up the
        parse. Only regular files are read: ``logs/`` is writable from
        inside the container, and a symlink planted there would
        otherwise be followed on the host by this very command.

        Container output is read without compose's ``odoo-1  |``
        prefix. The parser on our side is anchored to the start of the
        line on purpose — that is what keeps asyncssh's echo of this
        very command from being harvested as an error — so a prefixed
        header matched nothing and the fallback yielded no groups at
        all.

        :param str d: remote instance directory
        :param str since: ``docker compose logs --since`` value (fallback)
        :param str cutoff: ``YYYY-MM-DD HH:MM:SS`` lower bound for the file
        :return: the shell command
        """
        awk_since = (
            f'awk -v c={shlex.quote(cutoff)} {shlex.quote(_AWK_SINCE_PROG)}'
        )
        grep = (
            "grep -aP "
            "'" + _ODOO_LINE_GREP.replace("^", "\\b").replace("\\s$", "")
            + "(\\x1b\\[[0-9;]+m)*(ERROR|CRITICAL)(\\x1b\\[[0-9;]+m)*\\s' "
            f"-A {_ERROR_CONTEXT_LINES}"
        )
        return (
            f"cd {d} && "
            f"{{ if {_LIVE_LOG_IS_REGULAR}; then "
            f"{{ {_NEWEST_ARCHIVE} "
            f"| xargs -r zcat -f 2>/dev/null | tail -n {_LOG_ARCHIVE_TAIL}; "
            f"tail -n {_LOG_LIVE_TAIL} logs/odoo.log 2>/dev/null; }} "
            f"| {awk_since}; "
            f"else docker compose logs --no-color --no-log-prefix "
            f"--since '{since}' odoo 2>&1; "
            f"fi; }} "
            f"| {grep} "
            f"| sed -E 's/\\x1b\\[[0-9;]*m//g' "
            f"| head -{_ERROR_LINES_HEAD} || true"
        )

    def _memory_recycles_command(self, d, cutoff):
        """Return the command that counts the workers recycled for memory.

        Counts Odoo's ``Worker (…) virtual memory limit (…) reached``
        lines logged at or after *cutoff*, from the same sources as the
        ERROR scrape (:meth:`_error_lines_command`): the live file and
        the newest archive, regular files only, or the container's
        output for an instance not rebuilt since file logging shipped.

        :param str d: remote instance directory
        :param str cutoff: ``YYYY-MM-DD HH:MM:SS`` lower bound, an hour
            back (``_RECYCLE_WINDOW_MIN``)
        :return: the shell command; it prints one number
        """
        awk_since = (
            f'awk -v c={shlex.quote(cutoff)} {shlex.quote(_AWK_SINCE_PROG)}'
        )
        return (
            f"cd {d} && "
            f"{{ if {_LIVE_LOG_IS_REGULAR}; then "
            f"{{ {_NEWEST_ARCHIVE} "
            f"| xargs -r zcat -f 2>/dev/null | tail -n {_LOG_ARCHIVE_TAIL}; "
            f"tail -n {_LOG_LIVE_TAIL} logs/odoo.log 2>/dev/null; }} "
            f"| {awk_since}; "
            f"else docker compose logs --no-color --no-log-prefix "
            f"--since {_RECYCLE_WINDOW_MIN}m odoo 2>&1; "
            f"fi; }} "
            f"| grep -acP {shlex.quote(_RECYCLE_GREP)} || true"
        )

    def _log_health_command(self, d):
        """Return the command that reports the state of the log archive.

        Three readings in one round trip: whether the instance has the
        log mount at all, how big the live file is, and how many Odoo
        lines still reach the container's output — which is where Odoo
        goes when it cannot write to the file. That count is taken
        without compose's line prefix: the pattern is anchored so that
        only a real Odoo record counts, and every line came prefixed.

        :param str d: remote instance directory
        :return: the shell command
        """
        return (
            f"cd {d} && "
            f"if [ -d logs ]; then "
            f"printf 'dir:1\\n'; "
            f"printf 'size:%s\\n' "
            f"\"$({{ {_LIVE_LOG_IS_REGULAR} && stat -c %s logs/odoo.log; }} "
            f"2>/dev/null || echo 0)\"; "
            f"printf 'stdout:%s\\n' "
            f"\"$(docker compose logs --no-color --no-log-prefix "
            f"--since 30m --tail 500 odoo "
            f"2>/dev/null | grep -acP '{_ODOO_LINE_GREP}' || true)\"; "
            f"else printf 'dir:0\\n'; fi"
        )

    def get_commands(self):
        # If we are skipping this cycle, run a single cheap no-op so the
        # executor still produces results to traverse. Keeping the shape
        # of ``get_commands`` non-empty avoids special-casing the
        # AbstractSSHExecutor loop.
        if getattr(self, '_skipped', False):
            return [("noop", "true")]

        inst = self._inst()
        d = self._inst_dir(inst)

        lhc = inst.last_health_check
        if lhc:
            since = lhc.replace(tzinfo=tz.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            window_start = lhc
        else:
            since = "10m"
            window_start = odoo_fields.Datetime.now() - timedelta(minutes=10)
        # The file has no ``--since``: its lines are filtered by the
        # timestamp Odoo wrote, which is the container's clock. A few
        # minutes of grace absorb the skew between it and ours; the
        # cost of overlapping is a repeated alert (they are upserted by
        # code), the cost of undershooting would be a missed error.
        cutoff_at = window_start - timedelta(minutes=_LOG_SINCE_GRACE_MIN)
        # Neither reaches back into a job that stopped the database on
        # purpose: up to its end the log holds the connections it cut.
        tail_end = self._stop_jobs_tail_end(cutoff_at)
        if tail_end:
            cutoff_at = tail_end
            if tail_end > window_start:
                since = tail_end.replace(tzinfo=tz.utc).strftime(
                    '%Y-%m-%dT%H:%M:%SZ',
                )
        cutoff = cutoff_at.strftime('%Y-%m-%d %H:%M:%S')
        # The recycles are a rate: always the last hour, whatever the
        # window of the errors.
        recycle_cutoff = (
            odoo_fields.Datetime.now() - timedelta(minutes=_RECYCLE_WINDOW_MIN)
        ).strftime('%Y-%m-%d %H:%M:%S')

        commands = [
            # 1. Container state. ``-a`` includes stopped containers so
            #    a present-but-exited service (a Sablier-slept instance)
            #    can be told apart from a *missing* one (pruned or never
            #    created) — the two demand opposite reactions. The third
            #    column carries the healthcheck's verdict
            #    ("running (unhealthy)"). One-off containers print
            #    nothing (``_STATE_FORMAT``).
            (
                "container_state",
                f"cd {d} && {{ ids=$(docker compose ps -a -q) && "
                f'{{ [ -z "$ids" ] || docker inspect -f '
                f"{shlex.quote(_STATE_FORMAT)} $ids; }}; }} 2>&1",
            ),
            # 2. CPU / memory — single non-streaming snapshot (~1.5 s).
            # `docker stats --no-stream` already computes CPU% from two
            # internal samples taken ~1 s apart, so we get an instantaneous
            # but real CPU reading without the cost (and false positives)
            # of holding the SSH channel open for 20 s.
            (
                "cpu_mem_snapshot",
                f"CTNR=$(cd {d} && docker compose ps -q odoo 2>/dev/null | head -1) && "
                f"[ -n \"$CTNR\" ] && "
                f"docker stats --no-stream "
                f"--format '{{{{.CPUPerc}}}}\t{{{{.MemPerc}}}}' \"$CTNR\" 2>/dev/null | "
                f"sed 's/%//g' | "
                f"awk -F'\\t' "
                f"'{{gsub(/[^0-9.]/,\"\",$1);gsub(/[^0-9.]/,\"\",$2);"
                f"printf \"%.1f\\t%.1f\\n\",$1+0,$2+0}}' "
                f"|| echo '0.0\t0.0'",
            ),
            # 3. HTTP health — curl inside the odoo container, at Odoo's
            # own port, with what the series answers (``_HTTP_HEALTH``).
            (
                "http_health",
                f"cd {d} && "
                f"docker compose exec -T odoo "
                f"{_HTTP_HEALTH[health_probe(inst.odoo_version)]}"
                f"; echo \"exit:$?\"",
            ),
            # 4. ERROR lines in odoo logs since last check — raw sample,
            # capped to _ERROR_LINES_HEAD so a runaway log loop can't
            # blow up parsing memory. Dedupe happens in parse_results.
            # ``-A`` carries the traceback that follows each header:
            # those lines have no level field of their own, so without
            # it the payload kept the headline and nothing to diagnose
            # it with once the container had been recreated.
            # The grep is anchored to the Odoo log-level field (after the
            # "<date> <time> <pid>" prefix) so substrings of the word ERROR
            # inside INFO/DEBUG lines — notably asyncssh logging the very
            # command we run here — do not generate self-referential
            # false positives. The trailing sed strips ANSI color codes
            # that Odoo injects around the level keyword so samples stored
            # in the alert payload render as plain text.
            (
                "error_lines",
                self._error_lines_command(d, since, cutoff),
            ),
            # 5. State of the archive itself. Its two failure modes are
            #    invisible to every other reading above: Odoo falling
            #    back to the container's output (the mount is not
            #    writable) and a log nothing ever rotates.
            (
                "log_health",
                self._log_health_command(d),
            ),
            # 6. Workers recycled for memory in the last hour.
            (
                "memory_recycles",
                self._memory_recycles_command(d, recycle_cutoff),
            ),
        ] + (
            # 7. Which network odoo runs in, for a stack whose network
            #    is the gatekeeper's. No other stack reads it.
            [("gatekeeper_network", self._gatekeeper_network_command(d))]
            if 'gatekeeper' in inst.expected_services() else []
        ) + (
            # 8. Whether a production's relay delivers to its server.
            [("relay_delivery", self._relay_delivery_command(d, inst))]
            if self._relay_probed(inst) else []
        )
        if self._state_only():
            # The containers and whether Odoo answers: what the panel
            # shows of the instance, and all a state-only probe writes.
            return [
                (name, command) for name, command in commands
                if name in ("container_state", "http_health")
            ]
        return commands

    def _gatekeeper_network_command(self, d):
        """Return the command that reads the routes ``odoo`` has.

        Odoo's own ``/proc/net/route`` and, where IPv6 is on,
        ``/proc/net/ipv6_route``: procfs is mounted in every container
        and readable by any user, and the files show the namespace of the
        process reading them, which ``docker compose exec`` puts in
        odoo's. The exec gets 30 seconds. An ``rc=`` line follows with its
        exit status, so the step itself ends with 0 and a stopped odoo
        leaves no failed step in the log.

        :param str d: remote instance directory
        :return: the shell command
        """
        read = (
            "cat /proc/net/route && "
            "{ cat /proc/net/ipv6_route 2>/dev/null || true; }"
        )
        return (
            f"cd {d} && {{ timeout 30 docker compose exec -T odoo "
            f'sh -c {shlex.quote(read)}; echo "rc=$?"; }}'
        )

    @staticmethod
    def _relay_probed(inst):
        """Whether the probe reads this instance's relay.

        A production's ``smtp`` is the relay; a staging's is a mail
        catcher, and an instance without a relay host has none.

        :param inst: the ``cloud.instance``
        :rtype: bool
        """
        return (
            inst.environment == 'production'
            and 'smtp' in inst.expected_services()
        )

    def _relay_delivery_command(self, d, inst):
        """Return the command that reads whether the relay delivers.

        Inside the ``smtp`` container, in sections: the OAuth2 renewer's
        state (``ic-relay-oauth status``; nothing on an image without
        it), the deferred mail reduced by :data:`_RELAY_QUEUE_REDUCER`,
        the time of the last mail delivered to the relay host in
        ``mail.log`` (the time only; the host matched without regard to
        case, as typed and as Postfix logs it may differ), and how long
        Postfix keeps a deferred mail (``maximal_queue_lifetime``). The
        exec gets 30 seconds and an ``rc=`` line follows, as for the
        gatekeeper's network: a stopped ``smtp`` leaves no failed step, and
        ``instance_service_smtp_down`` speaks for it.

        :param str d: remote instance directory
        :param inst: the ``cloud.instance``
        :return: the shell command
        """
        host = inst.smtp_relay_host or ""
        sent = shlex.quote(f"relay={host}[")
        read = (
            "echo '== status'; "
            "if command -v ic-relay-oauth >/dev/null 2>&1; then "
            "ic-relay-oauth status 2>/dev/null; fi; "
            "echo '== queue'; "
            "postqueue -j 2>/dev/null | python3 -c "
            f"{shlex.quote(_RELAY_QUEUE_REDUCER)}; "
            "echo '== sent'; "
            f"grep -aiF {sent} /var/log/mail/mail.log 2>/dev/null"
            " | grep -aF ', status=sent ' | tail -n 1 | cut -d' ' -f1; "
            "echo '== lifetime'; "
            "postconf -h maximal_queue_lifetime 2>/dev/null"
        )
        return (
            f"cd {d} && {{ timeout 30 docker compose exec -T smtp "
            f'sh -c {shlex.quote(read)}; echo "rc=$?"; }}'
        )

    @staticmethod
    def _parse_relay_delivery(step):
        """Turn the ``relay_delivery`` reading into a dict, or None.

        :param dict step: the step's result, or None when it did not run
        :return: None when the step did not run; ``{'read': False}`` when
            the relay could not be read (its container stopped, the exec
            timed out); else ``read``, ``status`` (the renewer's dict or
            None), ``queue`` (``deferred`` and ``oldest``), ``sent_at``
            (naive UTC datetime or None) and ``lifetime`` (seconds or
            None)
        :rtype: dict or None
        """
        if step is None:
            return None
        out = step.get('stdout') or ''
        if _RELAY_RC_RE.findall(out)[-1:] != ['0']:
            return {'read': False}
        sections = {}
        current = None
        for line in out.splitlines():
            match = _RELAY_SECTION_RE.match(line.strip())
            if match:
                current = match.group(1)
                sections[current] = []
            elif current and not line.startswith('rc='):
                sections[current].append(line.strip())
        if 'queue' not in sections:
            return {'read': False}

        def _json(name):
            for line in reversed(sections.get(name) or []):
                with suppress(ValueError):
                    value = json.loads(line)
                    if isinstance(value, dict):
                        return value
            return None

        queue = _json('queue') or {'deferred': 0, 'oldest': []}
        sent_at = None
        for line in sections.get('sent') or []:
            with suppress(ValueError):
                stamp = datetime.fromisoformat(line)
                if stamp.tzinfo is not None:
                    stamp = stamp.astimezone(tz.utc).replace(tzinfo=None)
                sent_at = stamp
        lifetime = None
        for line in sections.get('lifetime') or []:
            match = _QUEUE_LIFETIME_RE.match(line)
            if match:
                unit = _QUEUE_LIFETIME_UNITS[match.group(2) or 'd']
                lifetime = int(match.group(1)) * unit[1]
        return {
            'read': True,
            'status': _json('status'),
            'queue': queue,
            'sent_at': sent_at,
            'lifetime': lifetime,
        }

    def parse_results(self, results):
        # Skipped pass: nothing to parse, on_success just stamps the timestamp.
        if getattr(self, '_skipped', False):
            return []

        # 1. Container state — collect *every* service so the per-service
        #    alerts below can compare against ``expected_services()``.
        #    ``self._container_running`` keeps its narrower meaning
        #    (specifically: is ``odoo`` up?) because it gates the HTTP
        #    health check and the ``instance_down`` alert downstream.
        state_out = results.get("container_state", {}).get("stdout", "")
        self._service_states = {}
        # Running services whose healthcheck says they are not doing
        # their job (see ``_grade_egress_filter``).
        self._unhealthy_services = set()
        for line in state_out.splitlines():
            parts = line.strip().split('\t')
            if len(parts) >= 2:
                svc = parts[0].strip()
                if not svc:
                    continue
                state = parts[1].strip().lower()
                # One-offs print an empty line and never get here, but a
                # service may still have several containers of its own
                # (scaled, or one being replaced). A running container
                # always wins: the service is up no matter how many
                # stopped ones sit beside it.
                if self._service_states.get(svc) != 'running':
                    self._service_states[svc] = state
                if (
                    state == 'running'
                    and len(parts) >= 3
                    and '(unhealthy)' in parts[2]
                ):
                    self._unhealthy_services.add(svc)
        self._container_running = (
            self._service_states.get('odoo') == 'running'
        )

        # 2. CPU / memory snapshot
        cm_out = results.get("cpu_mem_snapshot", {}).get("stdout", "0.0\t0.0").strip()
        self._cpu_current = 0.0
        self._mem_current = 0.0
        parts = cm_out.split('\t')
        if len(parts) >= 2:
            with suppress(ValueError):
                self._cpu_current = float(parts[0].strip())
                self._mem_current = float(parts[1].strip())

        # 3. HTTP health
        http_out = results.get("http_health", {}).get("stdout", "").strip()
        self._http_ok = "exit:0" in http_out

        # 4. ERROR lines → fingerprint groups
        err_out = results.get("error_lines", {}).get("stdout", "")
        self._error_groups = self._dedupe_error_lines(err_out)
        self._error_total = sum(g['count'] for g in self._error_groups)

        # 5. Log archive state. Absent for a probe that predates the
        #    reading (one already in flight during an upgrade), which
        #    must grade nothing rather than guess.
        self._log_health = self._parse_log_health(
            results.get("log_health", {}).get("stdout", ""),
        )

        # 6. Workers recycled for memory in the last hour; None when the
        #    reading is absent (a probe already in flight during an
        #    upgrade) or unreadable, which grades nothing.
        self._memory_recycles = None
        recycles_out = results.get("memory_recycles", {}).get("stdout", "")
        with suppress(ValueError, IndexError):
            self._memory_recycles = int(recycles_out.split()[-1])

        # 7. Whether odoo runs in the gatekeeper's network of now.
        self._gatekeeper_network = self._parse_gatekeeper_network(
            results.get("gatekeeper_network"),
        )

        # 8. Whether the relay delivers to its server.
        self._relay_delivery = self._parse_relay_delivery(
            results.get("relay_delivery"),
        )

        return []  # never hard-fail the job — report via status/alerts

    def _parse_gatekeeper_network(self, step):
        """Tell whether ``odoo`` is in the network of the gatekeeper of now.

        The gatekeeper owns the network namespace odoo runs in and gets
        a new one every time it starts — restarted, recreated, started
        again by an ``up`` — while a running odoo stays in the one it
        joined (Docker 29, Compose 5). Its own curl, which is where the
        HTTP check asks, still answers there, while Traefik reaches the
        gatekeeper's new namespace and every visitor gets a 502. That
        namespace loses Docker's interfaces and every route through
        them, but not the rest: a bridge the gatekeeper made, the tunnels
        the kernel adds to each new namespace, and the IPv6 link-local
        and multicast routes of those that are up. So odoo is in the
        right network when it has another route through an interface
        other than ``lo``.

        :param dict step: the ``gatekeeper_network`` result, or None when
            the stack has no gatekeeper
        :return: ``'joined'``; ``'detached'``; ``'gatekeeper_down'`` when
            the gatekeeper is not running, which nothing reaches odoo
            without; ``'unchecked'`` when odoo's routes could not be
            read; or None when there is nothing to grade (no gatekeeper,
            or odoo not running: ``instance_down`` speaks for that)
        :rtype: str or None
        """
        if step is None or not self._container_running:
            return None
        if self._service_states.get('gatekeeper') != 'running':
            return 'gatekeeper_down'
        out = step.get('stdout') or ''
        read = _ROUTES_RC_RE.findall(out)[-1:] == ['0']
        if not read or not _ROUTE4_HEADER_RE.search(out):
            return 'unchecked'
        routed = set(_ROUTE4_RE.findall(out)) | {
            device for destination, device in _ROUTE6_RE.findall(out)
            if not destination.startswith(_ROUTE6_LINK_ONLY)
        }
        return 'joined' if routed - {'lo'} else 'detached'

    # ── Log archive health ────────────────────────────────────────────────

    def _parse_log_health(self, raw):
        """Turn the ``log_health`` reading into a dict, or None.

        :param str raw: ``dir:…/size:…/stdout:…`` lines from the host
        :return: ``{'dir': bool, 'size': int, 'stdout': int}`` or None
            when the command did not run (nothing to grade).
        """
        if not raw or 'dir:' not in raw:
            return None
        health = {'dir': False, 'size': 0, 'stdout': 0}
        for line in raw.splitlines():
            key, _sep, value = line.strip().partition(':')
            if key not in health:
                continue
            with suppress(ValueError):
                number = int(value.strip() or 0)
                health[key] = bool(number) if key == 'dir' else number
        return health

    def _grade_log_health(self, inst):
        """Alert on the two silent failures of the log archive.

        *fallback* — the mount is there but Odoo's output is still
        coming out of the container, so nothing is being archived and
        the next rebuild will take the history with it. *rotation
        stalled* — the live file grew past any sane daily size, so
        logrotate is not running and the disk is filling up: the very
        thing the archive was supposed to bound.
        """
        health = getattr(self, '_log_health', None)
        if not health or not health['dir']:
            # Nothing to grade: an instance not rebuilt since file
            # logging shipped keeps its capped container output.
            self._resolve_inst_alert('instance_logs_unhealthy')
            return
        if health['stdout'] >= _LOG_STDOUT_LEAK_LINES:
            self._inst_alert(
                'instance_logs_unhealthy',
                _lt(
                    "Odoo on '%(name)s' is logging to the container instead of "
                    "logs/odoo.log, so nothing is archived and its next rebuild "
                    "will discard the history. Check that logs/ exists and belongs "
                    "to uid 1000.",
                    name=inst.name,
                ),
                level='warning',
                payload={
                    'reason': 'fallback',
                    'stdout_lines': health['stdout'],
                },
            )
            self._sys(
                "⚠ Odoo is logging to the container, not to logs/odoo.log."
            )
        elif health['size'] > _LOG_MAX_BYTES:
            self._inst_alert(
                'instance_logs_unhealthy',
                _lt(
                    "logs/odoo.log on '%(name)s' is %(size)s MB: nothing is "
                    "rotating it. Check logrotate on the host "
                    "(/etc/logrotate.d/incubacloud-*).",
                    name=inst.name, size=health['size'] // (1024 * 1024),
                ),
                level='warning',
                payload={
                    'reason': 'rotation_stalled',
                    'size': health['size'],
                },
            )
            self._sys("⚠ logs/odoo.log is not being rotated.")
        else:
            self._resolve_inst_alert('instance_logs_unhealthy')

    def _grade_memory_recycles(self, inst):
        """Say when Odoo's workers are recycled for memory too often.

        More than ``_RECYCLE_WARN_PER_HOUR`` in the last hour raises
        ``instance_memory_recycling``, a warning that leaves the
        instance's status alone: the instance works, and recycling is
        the soft limit doing its job, only too often. Fewer closes it.
        A reading that is missing grades nothing.

        :param inst: the ``cloud.instance`` being probed
        """
        recycles = getattr(self, '_memory_recycles', None)
        if recycles is None:
            return
        if recycles <= _RECYCLE_WARN_PER_HOUR:
            self._resolve_inst_alert('instance_memory_recycling')
            return
        self._inst_alert(
            'instance_memory_recycling',
            _lt(
                "Odoo on '%(name)s' recycled %(recycles)s worker(s) for memory "
                "in the last hour (more than %(limit)s): its "
                "workers pass limit_memory_soft soon after they start. Raise "
                "the Odoo memory limit in Resources, or set limit_memory_soft "
                "in its configuration.",
                name=inst.name, recycles=recycles,
                limit=_RECYCLE_WARN_PER_HOUR,
            ),
            level='warning',
            payload={'recycles_last_hour': recycles},
        )
        self._sys(f"⚠ {recycles} worker(s) recycled for memory in the last hour.")

    def _grade_concurrency_conflicts(self, inst):
        """Say when Odoo had to get past too many conflicts in a day.

        The conflicts this cycle left out of ``instance_error_logs``
        (``self._concurrency_seen``) are added to the instance's count,
        by the hour of the record and its source, and the hours older
        than ``_CONCURRENCY_WINDOW_HOURS`` are dropped. Each window of
        the log reaches a few minutes back into the one before
        (``_LOG_SINCE_GRACE_MIN``), so a record no later than the newest
        one counted before is not counted again. More than
        ``_CONCURRENCY_WARN_PER_DAY`` raises (or refreshes, while new
        ones keep coming) ``instance_concurrency_conflicts``, a warning
        that leaves the instance's status alone and names the sources
        seen most; it closes like ``instance_error_logs``, after a day
        without being raised.

        :param inst: the ``cloud.instance`` being probed
        """
        stored = inst.concurrency_conflicts or {}
        last = stored.get('last') or ''
        hours = {
            hour: dict(sources)
            for hour, sources in (stored.get('hours') or {}).items()
        }
        newest = last
        fresh = 0
        for header, source in self._concurrency_seen:
            match = _LOG_STAMP_RE.match(header)
            if not match:
                continue
            stamp = match.group(0).replace('.', ',')
            if stamp <= last:
                continue
            sources = hours.setdefault(f'{match.group(1)} {match.group(2)}', {})
            sources[source] = sources.get(source, 0) + 1
            newest = max(newest, stamp)
            fresh += 1
        oldest = (
            odoo_fields.Datetime.now()
            - timedelta(hours=_CONCURRENCY_WINDOW_HOURS)
        ).strftime('%Y-%m-%d %H')
        hours = {hour: sources for hour, sources in hours.items() if hour > oldest}
        state = {'last': newest, 'hours': hours} if hours else False
        if state != (inst.concurrency_conflicts or False):
            inst.write({'concurrency_conflicts': state})
        by_source = {}
        for sources in hours.values():
            for source, count in sources.items():
                by_source[source] = by_source.get(source, 0) + count
        total = sum(by_source.values())
        if not fresh or total <= _CONCURRENCY_WARN_PER_DAY:
            self._resolve_error_logs_when_quiet('instance_concurrency_conflicts')
            return
        top = sorted(by_source.items(), key=itemgetter(1), reverse=True)[
            :_CONCURRENCY_TOP_SOURCES
        ]
        self._inst_alert(
            'instance_concurrency_conflicts',
            _lt(
                "Odoo on '%(name)s' got past %(total)s concurrency conflicts "
                "in the last %(hours)s h by trying again (more than "
                "%(limit)s): two writers keep meeting. Most seen: %(top)s.",
                name=inst.name, total=total, hours=_CONCURRENCY_WINDOW_HOURS,
                limit=_CONCURRENCY_WARN_PER_DAY,
                top=", ".join(f"{source} ×{count}" for source, count in top),
            ),
            level='warning',
            payload={
                'conflicts_last_day': total,
                'sources': [
                    {'source': source, 'count': count} for source, count in top
                ],
            },
        )
        self._sys(
            f"⚠ {total} concurrency conflicts Odoo tried again in the last "
            f"{_CONCURRENCY_WINDOW_HOURS} h."
        )

    # ── Error log dedupe ──────────────────────────────────────────────────

    def _fingerprint(self, line):
        """Collapse an Odoo log line into a fingerprint that ignores
        timestamps, PIDs, numeric ids and pointer-like runs so that
        identical errors with different metadata group together.
        """
        stripped = _LOG_PREFIX_RE.sub('', line.strip())
        stripped = _HEX_RUN_RE.sub('<HEX>', stripped)
        stripped = _DIGIT_RUN_RE.sub('<N>', stripped)
        return stripped[:_FINGERPRINT_MAX_LEN]

    def _append_context(self, group, line):
        """Store one traceback line under its ERROR group.

        Only the first occurrence of a fingerprint contributes context —
        every repeat carries the same stack. Lines are kept as they come
        and the group is compacted once it closes; the guard here is
        only against a log stuck in a loop, and even that drops from the
        middle, because the end of a traceback is the part worth having.
        """
        if group['count'] > 1:
            return
        group['context'].append(line[:_ERROR_CONTEXT_LINE_CHARS])
        if len(group['context']) > _ERROR_CONTEXT_MAX_LINES:
            del group['context'][_ERROR_CONTEXT_HEAD]
            group['skipped'] += 1

    def _compact_context(self, group):
        """Reduce a group's context to head + marker + tail, in place.

        Called once the whole blob is parsed, so the tail is known. The
        alert that hid a fleet-wide cron failure for a week stored the
        first twenty-five lines of its traceback and stopped one frame
        short of the ``AccessError`` that named the field — every line it did
        keep was boilerplate shared by every cron failure there is.

        Both budgets (lines and characters) are spent from the middle
        outwards: the head goes first, then the oldest tail lines, and
        the very last line survives everything.
        """
        skipped = group.pop('skipped', 0)
        head = group['context'][:_ERROR_CONTEXT_HEAD]
        tail = group['context'][_ERROR_CONTEXT_HEAD:]
        if len(tail) > _ERROR_CONTEXT_TAIL:
            skipped += len(tail) - _ERROR_CONTEXT_TAIL
            tail = tail[-_ERROR_CONTEXT_TAIL:]

        def _stored_size():
            marker = len(_ERROR_CONTEXT_SKIPPED % skipped) if skipped else 0
            return (
                sum(len(line) for line in head)
                + sum(len(line) for line in tail)
                + marker
            )

        while _stored_size() > _ERROR_CONTEXT_CHARS and head:
            head.pop()
            skipped += 1
        while _stored_size() > _ERROR_CONTEXT_CHARS and len(tail) > 1:
            tail.pop(0)
            skipped += 1
        group['context'] = head + (
            [_ERROR_CONTEXT_SKIPPED % skipped] if skipped else []
        ) + tail

    def _dedupe_error_lines(self, raw):
        """Turn a blob of raw log lines into an ordered list of groups:
        ``[{'fingerprint', 'count', 'samples', 'context'}, ...]``, sorted
        by count descending, capped to ``_ERROR_GROUPS_MAX``.

        The blob interleaves ERROR headers with the traceback lines
        ``grep -A`` printed after each one, so headers are recognised by
        ``_ERROR_HEADER_RE`` and anything else is filed as context of the
        header above it. ``count`` therefore still counts ERROR lines,
        not log lines. Blocks are separated by grep's own ``--`` marker,
        which closes the context of whatever preceded it — and so does
        the next log record of any level (``_LOG_LINE_RE``): ``grep -A``
        counts lines, not frames, so what follows a traceback is what
        happened next, not what explains it. A record
        ``_error_block_is_expected`` knows is left out before grouping;
        a conflict Odoo retries (``_concurrency_conflict``) is also kept,
        as its header and source, in ``self._concurrency_seen`` for
        ``_grade_concurrency_conflicts``.
        """
        self._concurrency_seen = []
        blocks = []  # [header, context lines], in log order
        block = None
        for line in raw.splitlines():
            line = line.rstrip()
            if not line or line == '--':
                block = None
                continue
            if not _ERROR_HEADER_RE.match(line):
                if _LOG_LINE_RE.match(line):
                    # The next record: the traceback above ended here.
                    block = None
                elif block is not None:
                    block[1].append(line)
                continue
            block = [line, []]
            blocks.append(block)
        groups = {}
        order = []
        for header, context in blocks:
            fp = self._fingerprint(header)
            if not fp:
                continue
            conflict = self._concurrency_conflict(header, context)
            if conflict:
                self._concurrency_seen.append((header, conflict))
                continue
            if self._error_block_is_expected(header, context):
                continue
            if fp not in groups:
                groups[fp] = {
                    'fingerprint': fp,
                    'count': 0,
                    'samples': [],
                    'context': [],
                    'skipped': 0,
                }
                order.append(fp)
            grp = groups[fp]
            grp['count'] += 1
            if len(grp['samples']) < _ERROR_SAMPLE_PER_GRP:
                grp['samples'].append(header[:512])
            for line in context:
                self._append_context(grp, line)
        ordered = sorted(
            (groups[fp] for fp in order),
            key=itemgetter('count'),
            reverse=True,
        )
        shipped = ordered[:_ERROR_GROUPS_MAX]
        for group in shipped:
            self._compact_context(group)
        return shipped

    def _error_block_is_expected(self, header, context):
        """Whether one ERROR record is known not to be an incident.

        Asked for every record, with its whole traceback, before records
        are grouped, ranked and capped: one left out does not count and
        frees its group's place for an incident. One record at a time,
        because a group mixes records — every job queue_job fails logs
        the same header. Core knows only of what Odoo does by itself,
        which nobody running the instance can act on: a conflict it
        retries (``_concurrency_conflict``) and a browser's request for a
        sourcemap Odoo did not generate (``_SOURCEMAP_NOISE_HEADER``). A
        layer that knows the instance better extends it, asking super first.

        :param str header: the ERROR line
        :param list context: the lines logged under it, uncompacted
        :rtype: bool
        """
        if all(marker in header for marker in _SOURCEMAP_NOISE_HEADER):
            return True
        return bool(self._concurrency_conflict(header, context))

    def _concurrency_conflict(self, header, context):
        """Where a conflict Odoo gets past by itself was logged, if it is one.

        Two records only, ending on one of PostgreSQL's three concurrency
        errors: ``sql_db``'s ``bad query:`` with PostgreSQL's message
        under it, and the bus's ``failed to fetch notifications`` whose
        traceback raised one of them. Anything else is not one, the
        conflict in its traceback or not (see ``_BAD_QUERY_HEADER``).

        :param str header: the ERROR line
        :param list context: the lines logged under it, uncompacted
        :return: its source for the count — ``bad query on <table>``
            (``bad query`` when no table is read), or the bus's — or
            ``None`` when the record is not such a conflict
        :rtype: str | None
        """
        if _BAD_QUERY_HEADER in header:
            if not any(
                line.startswith('ERROR:')
                and any(message in line for message in _CONCURRENCY_MESSAGES)
                for line in context
            ):
                return None
            table = _QUERY_TABLE_RE.search(header)
            return f'bad query on {table.group(1)}' if table else 'bad query'
        if all(marker in header for marker in _BUS_FETCH_HEADER):
            raised = [
                match.group(0)
                for match in map(_RAISED_LINE_RE.match, context) if match
            ]
            if raised and _CONCURRENCY_RAISED_RE.match(raised[-1]):
                return 'bus: failed to fetch notifications'
        return None

    # ── Outcome ───────────────────────────────────────────────────────────

    async def on_success(self, results):
        inst = self._inst()

        if self._state_only():
            self._record_state(inst)
            return

        # We just ran commands over SSH, so the host is reachable: clear any
        # stale host-unreachable alert left by a previous outage.
        self._resolve_alert('host_unreachable')

        # Always stamp the timestamp so the schedule visibly advances
        # even when the cycle is a no-op (skipped).
        inst.write({'last_health_check': odoo_fields.Datetime.now()})

        if getattr(self, '_skipped', False):
            # Reset streaks too: a fresh deploy/rebuild typically wipes
            # the previous baseline, so resuming from streak=1 next
            # cycle would be misleading. A host job alone wipes nothing:
            # an Odoo that did not answer before it still has to answer
            # after it, and its alert stays open until it does.
            if not self._skipped_for_host_job:
                inst.write({
                    'cpu_over_threshold_streak': 0,
                    'mem_over_threshold_streak': 0,
                    'http_fail_streak': 0,
                })
                self._resolve_inst_alert('instance_unresponsive')
            self._pass(
                "Skipped — an intrusive job (deploy / rebuild / restore, "
                "or one on its host that stops it) is currently running. "
                "Resource and log readings would be meaningless."
            )
            return

        # The log archive is about files on the host, not about the
        # container: grade it before any branch that returns early, so
        # a sleeping or stopped instance is graded too.
        self._grade_log_health(inst)
        # The relay neither: it delivers or not while odoo sleeps.
        self._grade_relay(inst)

        # Keep what the container listing said, rather than only
        # alerting on it and dropping it. Every branch below returns at
        # some point, so this is stamped before any of them: the panel
        # paints one dot per service from it, and a stopped ``db`` next
        # to a running ``odoo`` used to be invisible there — both dots
        # came from the single ``running`` flag.
        inst.write({'service_states': self._service_states})

        # Who owns ``running``. Both this probe and the metrics cron can
        # tell whether an instance is up, and with observability on they
        # would otherwise both write the flag on their own schedules —
        # agreeing most of the time and flapping whenever they briefly
        # did not. Metrics win while their readings are fresh; this probe
        # keeps doing everything else (HTTP, log scraping) and takes the
        # flag back by itself the moment they go stale. One exception
        # below: an odoo seen running and answering is running.
        owns_running = not inst._liveness_covered_by_metrics()

        if not self._container_running:
            odoo_present = 'odoo' in self._service_states
            if odoo_present and self._stack_stop_is_expected():
                # Parked on purpose, companions included: nothing here
                # is meant to run, so there is nothing to grade. Grading
                # it anyway kept a critical "down" alert standing for as
                # long as the instance stayed parked, next to a warning
                # for whichever companion the probe caught mid-stop.
                vals = {
                    'status': 'ok',
                    'cpu_over_threshold_streak': 0,
                    'mem_over_threshold_streak': 0,
                    'http_fail_streak': 0,
                }
                if owns_running:
                    vals['running'] = False
                inst.write(vals)
                self._resolve_inst_alert('instance_down')
                self._resolve_inst_alert('instance_unresponsive')
                self._resolve_service_alerts(inst)
                self._pass(f"✓ '{inst.name}' is stopped on purpose.")
                return
            if odoo_present and self._odoo_stop_is_expected():
                # Present but stopped, and the stop is scheduled (e.g.
                # Sablier sleep): not an incident. ``running=False`` is
                # still written — downstream hooks read it to track the
                # sleep/wake cycle — but status stays green and no
                # alert fires. A layer that stops only ``odoo`` keeps
                # its companions running, so they are still graded
                # below.
                vals = {
                    'cpu_over_threshold_streak': 0,
                    'mem_over_threshold_streak': 0,
                    'http_fail_streak': 0,
                }
                if owns_running:
                    vals['running'] = False
                inst.write(vals)
                self._resolve_inst_alert('instance_down')
                # A stopped container cannot be "not answering on 8069":
                # the HTTP track only means anything while odoo is up.
                # Without this the probe that caught an instance mid-wake
                # left a *critical* alert standing for as long as the
                # instance then slept — measured at ten hours on an
                # instance that was behaving exactly as designed.
                self._resolve_inst_alert('instance_unresponsive')
                issues = []
                self._check_other_services(inst, issues)
                inst.write({'status': 'warning' if issues else 'ok'})
                asleep = f"✓ '{inst.name}' is asleep (expected)."
                if issues:
                    self._sys(asleep)
                else:
                    self._pass(asleep)
                return
            vals = {
                'status': 'error',
                'cpu_over_threshold_streak': 0,
                'mem_over_threshold_streak': 0,
                'http_fail_streak': 0,
            }
            if owns_running:
                vals['running'] = False
            inst.write(vals)
            # ``instance_down`` is the incident here, and it is already
            # critical. Leaving ``instance_unresponsive`` standing too
            # would report one outage twice, with the weaker of the two
            # descriptions surviving the longest.
            self._resolve_inst_alert('instance_unresponsive')
            if odoo_present:
                message = _lt(
                    "Container 'odoo' is not running on '%(name)s'.",
                    name=inst.name,
                )
                log = f"✗ Container down — '{inst.name}' is not running."
            else:
                # No container at all — not even a stopped one. This is
                # how a pruned stack presents itself; say so instead of
                # the generic "not running" that once cost a log dig.
                message = _lt(
                    "Container 'odoo' is missing on '%(name)s' (pruned, or "
                    "never created).",
                    name=inst.name,
                )
                log = f"✗ Container missing — '{inst.name}' has no odoo container."
            self._inst_alert('instance_down', message, level='critical')
            self._sys(log)
            return

        # Container is up — resolve down alert if it existed
        self._resolve_inst_alert('instance_down')
        # Odoo running and answering is direct evidence, fresher than
        # any scrape, so it is written even while the metrics own the
        # flag: their reading can lag it, and on 22-oct-2026 (QA) a
        # production that answered read "Stopped", without its Connect
        # button, for four minutes after a backup. Not answering yet is
        # how every boot looks, so that alone stays theirs to call, and
        # so does a stopped odoo (above).
        if owns_running or (self._http_ok and not inst.running):
            inst.write({'running': True})

        issues = []

        self._grade_reachability(inst, issues)

        # Memory — with hysteresis
        mem_over = self._mem_current >= _MEM_WARN_PCT
        new_mem_streak = (inst.mem_over_threshold_streak + 1) if mem_over else 0
        inst.write({'mem_over_threshold_streak': new_mem_streak})
        if mem_over and new_mem_streak >= _MEM_STREAK_REQUIRED:
            issues.append(f'mem:{self._mem_current:.0f}%')
            self._inst_alert(
                'instance_high_memory',
                _lt(
                    "Memory at %(pct).0f%% on '%(name)s' for "
                    "%(checks)s consecutive checks (threshold "
                    "%(limit).0f%%).",
                    pct=self._mem_current, name=inst.name,
                    checks=new_mem_streak, limit=_MEM_WARN_PCT,
                ),
                level='warning',
            )
            self._sys(
                f"⚠ Memory: {self._mem_current:.0f}% "
                f"(streak {new_mem_streak}/{_MEM_STREAK_REQUIRED})"
            )
        elif not mem_over:
            self._resolve_inst_alert('instance_high_memory')

        self._grade_memory_recycles(inst)

        # CPU — with hysteresis
        cpu_over = self._cpu_current >= _CPU_WARN_PCT
        new_cpu_streak = (inst.cpu_over_threshold_streak + 1) if cpu_over else 0
        inst.write({'cpu_over_threshold_streak': new_cpu_streak})
        if cpu_over and new_cpu_streak >= _STREAK_REQUIRED:
            issues.append(f'cpu:{self._cpu_current:.0f}%')
            self._inst_alert(
                'instance_high_cpu',
                _lt(
                    "CPU at %(pct).0f%% on '%(name)s' for "
                    "%(checks)s consecutive checks (threshold "
                    "%(limit).0f%%).",
                    pct=self._cpu_current, name=inst.name,
                    checks=new_cpu_streak, limit=_CPU_WARN_PCT,
                ),
                level='warning',
            )
            self._sys(
                f"⚠ CPU: {self._cpu_current:.0f}% "
                f"(streak {new_cpu_streak}/{_STREAK_REQUIRED})"
            )
        elif not cpu_over:
            self._resolve_inst_alert('instance_high_cpu')

        self._check_other_services(inst, issues)

        # Error logs — dedupe groups + payload
        if len(self._error_groups) >= _ERROR_GROUPS_WARN:
            issues.append(f'errors:{self._error_total}')
            top = self._error_groups[0]
            top_sample = (top['samples'][0] if top['samples'] else top['fingerprint'])
            self._inst_alert(
                'instance_error_logs',
                _lt(
                    "%(lines)s ERROR line(s) in %(groups)s group(s) on "
                    "'%(name)s'. Top: %(sample)s",
                    lines=self._error_total, groups=len(self._error_groups),
                    name=inst.name, sample=top_sample[:200],
                ),
                level='warning',
                payload=self._error_groups,
            )
            self._sys(
                f"⚠ {self._error_total} ERROR lines in logs "
                f"({len(self._error_groups)} unique group(s))."
            )
        else:
            self._resolve_error_logs_when_quiet()
        self._grade_concurrency_conflicts(inst)

        # Derive overall status
        if 'unresponsive' in issues:
            inst.write({'status': 'error'})
        elif issues:
            inst.write({'status': 'warning'})
        else:
            inst.write({'status': 'ok'})
            # The only line a passing cycle keeps, so a reading it could
            # not make is said here.
            unchecked = (
                " · gatekeeper network not checked"
                if self._gatekeeper_network == 'unchecked' else ""
            )
            self._pass(
                f"✓ '{inst.name}' healthy — "
                f"CPU {self._cpu_current:.0f}% · Mem {self._mem_current:.0f}%"
                f"{unchecked}"
            )

    def _record_state(self, inst):
        """Write what a state-only probe read; grade nothing.

        ``service_states`` always, and ``running`` under the rule of the
        full cycle: this probe owns it while the metrics are stale, and
        an Odoo seen running and answering is running either way. No
        streak, new alert, suspicion, ``status`` nor ``last_health_check``
        is written (``_state_only``); only an open ``instance_down`` is
        resolved once the container is seen running. Skipped like the full cycle while
        a job that stops the instance runs.

        :param inst: the ``cloud.instance`` probed
        """
        if getattr(self, '_skipped', False):
            self._pass(
                "Skipped — a job that stops the instance is running; its "
                "state is read when it ends."
            )
            return
        inst.write({'service_states': self._service_states})
        owns_running = not inst._liveness_covered_by_metrics()
        if not self._container_running:
            if owns_running:
                inst.write({'running': False})
            self._pass(f"State read: '{inst.name}' is not running.")
            return
        if owns_running or (self._http_ok and not inst.running):
            inst.write({'running': True})
        # A container seen running ends the outage ``instance_down`` told
        # of; resolving has no hysteresis, and without this the alert
        # stayed open until the next full cycle.
        self._resolve_inst_alert('instance_down')
        self._pass(
            f"State read: '{inst.name}' is running"
            + ("." if self._http_ok else ", Odoo not answering yet.")
        )

    def _grade_reachability(self, inst, issues):
        """Grade whether visitors reach Odoo; append to *issues* while not.

        Two readings say they do not: Odoo failing its HTTP check, and —
        under a gatekeeper — odoo outside the network of the gatekeeper
        running now, or that gatekeeper not running, which that check
        cannot see because it runs inside odoo's network (see
        ``_parse_gatekeeper_network``). Either one counts towards
        ``http_fail_streak``, and the second probe in a row raises
        ``instance_unresponsive``, critical. When odoo's network could not
        be read and the HTTP check passed, nothing is known either way:
        the streak and the alert stay as the last probe left them, and so
        does the verdict.

        :param inst: the ``cloud.instance`` probed
        :param list issues: the probe's issues
        """
        network = self._gatekeeper_network
        if network == 'unchecked':
            self._sys(
                "⚠ Not checked: whether odoo runs in the network of the "
                "gatekeeper running now (its routes could not be read)."
            )
            if self._http_ok:
                if inst.http_fail_streak:
                    issues.append('unresponsive')
                return
        cut_off = network in ('detached', 'gatekeeper_down')
        if self._http_ok and not cut_off:
            inst.write({'http_fail_streak': 0})
            self._resolve_inst_alert('instance_unresponsive')
            return
        # With hysteresis, exactly like CPU and memory. A container that
        # is up but not yet listening is what every single boot looks
        # like from out here (curl exits 7 or 56), and an instance put to sleep
        # boots several times a day: Sablier wakes them, and a core release
        # rebuilds them. Alerting on the first failed probe made "Odoo
        # is starting" indistinguishable from "Odoo is down", at critical
        # severity. A restart caught midway, likewise, leaves odoo outside
        # its gatekeeper's network for a few seconds.
        streak = inst.http_fail_streak + 1
        inst.write({'http_fail_streak': streak})
        issues.append('unresponsive')
        progress = f"(streak {streak}/{_STREAK_REQUIRED})."
        if network == 'gatekeeper_down':
            message = _lt(
                "Odoo on '%(name)s' cannot be reached: its gatekeeper is not "
                "running (%(count)s consecutive checks). Restart the "
                "instance.",
                name=inst.name, count=streak,
            )
            line = (
                f"✗ The gatekeeper is not running — nothing reaches odoo "
                f"{progress}"
            )
        elif cut_off:
            message = _lt(
                "Odoo on '%(name)s' is not in the network of its current "
                "gatekeeper, so nothing reaches it and its visitors get an "
                "error page (%(count)s consecutive checks). Restart the "
                "instance.",
                name=inst.name, count=streak,
            )
            line = (
                "✗ Odoo is not in the network of the gatekeeper running "
                f"now — nothing reaches it {progress}"
            )
        else:
            message = _lt(
                "Odoo HTTP health check failed on '%(name)s' for %(count)s "
                "consecutive checks (port 8069 not responding).",
                name=inst.name, count=streak,
            )
            line = (
                f"✗ HTTP health check failed — Odoo not responding {progress}"
            )
        self._sys(line)
        if streak >= _STREAK_REQUIRED:
            self._inst_alert(
                'instance_unresponsive', message, level='critical',
            )

    def _check_other_services(self, inst, issues):
        """Grade every expected non-``odoo`` service; append to *issues*.

        Alerts on any expected service that is not ``running``.
        ``odoo`` is intentionally excluded because it has its own
        end-to-end track (``instance_down`` for the container,
        ``instance_unresponsive`` for HTTP) which carries the right
        severity (``critical``). Backup, db, smtp going sideways is a
        ``warning`` — the instance keeps serving traffic — but stays
        visible so the operator does not learn about a 2-day-old broken
        backup container from a failed cron. Also runs while ``odoo``
        alone is expected to be stopped: its companions are meant to be
        up then, and are graded.
        """
        expected_other = set(inst.expected_services()) - {'odoo'}
        all_known = expected_other | {
            svc for svc in self._service_states
            if svc != 'odoo'
        }
        for svc in sorted(all_known):
            code = f'instance_service_{svc}_down'
            if svc not in expected_other:
                # Service runs on the host but the instance doesn't
                # actually need it (e.g. backup container left over
                # from a change of its services). Drop any stale alert and
                # move on — we don't grade what we don't expect.
                self._resolve_inst_alert(code)
                continue
            observed = self._service_states.get(svc)
            if observed != 'running':
                issues.append(f'{svc}:{observed or "missing"}')
                self._inst_alert(
                    code,
                    _lt(
                        "Container '%(service)s' is %(state)s on '%(name)s'.",
                        service=svc, state=observed or _lt("missing"), name=inst.name,
                    ),
                    level='warning',
                    payload={'service': svc, 'state': observed or 'missing'},
                )
                self._sys(
                    f"⚠ Service '{svc}' is {observed or 'missing'}."
                )
            else:
                self._resolve_inst_alert(code)
        self._grade_egress_filter(inst, issues)

    def _grade_relay(self, inst):
        """Grade whether a production's relay delivers to its server.

        A failure is mail the relay's queue defers for a cause of the
        relay's (``_relay_oauth.classify_reason``: connection, DNS, TLS,
        credentials refused, the OAuth2 token, a sender refused, Amavis)
        once Postfix has tried it again (``_relay_oauth.RETRIED_SECONDS``),
        mail deferred longer than ``_relay_oauth.STUCK_MINUTES`` for any
        other reason, or an OAuth2 renewer that has no token left
        (``_relay_oauth.token_failure``). A server refusing one recipient
        is not one. Two probes in a row raise ``smtp_relay_failing``,
        critical (its ``cloud.alert.policy``).

        Only a delivery resolves it: a mail delivered to the relay host
        after the last time a failure was seen (the alert's
        ``last_raised_at``, which every sighting stamps), read in
        ``mail.log``, or a test mail that went out. A delivery older than
        that last failure says nothing of the relay now. A clean queue
        and a token ``ok`` do not: the most likely misconfiguration
        (Exchange refusing a good token) gives both, and the test mail
        removes what it could not send.

        No reading (a relay that could not be read; ``smtp`` stopped)
        changes nothing. An instance whose relay is gone has its alert
        resolved.

        :param inst: the ``cloud.instance`` probed
        """
        code = _relay_oauth.ALERT_CODE
        reading = self._relay_delivery
        if reading is None:
            if not self._relay_probed(inst):
                self._resolve_inst_alert(code)
            return
        if not reading.get('read'):
            return
        oauth = inst._relay_oauth_renders()
        host = inst.smtp_relay_host
        now = odoo_fields.Datetime.now()
        failure = (
            _relay_oauth.token_failure(
                reading.get('status'), now.replace(tzinfo=tz.utc).timestamp(),
            ) if oauth else None
        ) or self._relay_queue_failure(reading.get('queue') or {}, oauth, host)
        vals = {'smtp_relay_checked_at': now}
        with self._durable_env() as env:
            instance = env['cloud.instance'].browse(inst.id)
            Alert = env['cloud.alert']
            if failure:
                cause, message = failure
                note = self._relay_queue_lifetime_note(reading)
                if note:
                    message = alert_text("%s %s", message, note)
                self._alerted = True
                alert = Alert.raise_alert(
                    code, message, level='critical', instance=instance,
                    job=env['cloud.job'].browse(self.job.id),
                    payload={'cause': cause},
                )
                self._sys(f"✗ Mail relay: {self.env._(message)}")
                if alert:
                    vals.update({
                        'smtp_relay_state': 'failing',
                        'smtp_relay_error': Alert._in_panel_language(message)[:500],
                    })
            else:
                alert = Alert.search(
                    Alert._dedup_domain(code, instance=instance), limit=1,
                )
                sent_at = reading.get('sent_at')
                last_failure = alert.last_raised_at or alert.create_date
                if alert and sent_at and sent_at > last_failure:
                    Alert.resolve_alert(code, instance=instance)
                    alert = Alert.browse()
                elif not alert:
                    # A clean reading ends a suspicion that never became
                    # an alert, as ``resolve_alert`` would.
                    env['cloud.alert.suspicion']._forget(code, None, instance)
                if not alert and sent_at:
                    vals.update({
                        'smtp_relay_state': 'ok', 'smtp_relay_error': False,
                    })
        # On the hook's cursor, which already wrote this row
        # (``last_health_check``): a durable one would wait for its lock.
        inst.sudo().write(vals)

    @staticmethod
    def _relay_queue_failure(queue, oauth, host):
        """Name the relay's failure in its deferred mail, or None.

        Only a message Postfix has tried again counts
        (``_relay_oauth.RETRIED_SECONDS``): one deferral by a passing
        glitch, seen by two probes before the next try, is not a relay
        that does not deliver.

        :param dict queue: ``deferred`` and ``oldest`` (the reducer's)
        :param bool oauth: whether the relay signs in with OAuth2
        :param str host: the relay host
        :returns: ``(cause, message)`` or None
        :rtype: tuple or None
        """
        oldest = [m for m in queue.get('oldest') or [] if isinstance(m, dict)]
        for message in oldest:
            # A message deferred once may leave at Postfix's next try.
            if (message.get('age') or 0) < _relay_oauth.RETRIED_SECONDS:
                continue
            for reason in message.get('reasons') or []:
                found = _relay_oauth.classify_reason(reason, oauth, host)
                if found:
                    return found
        stuck_after = _relay_oauth.STUCK_MINUTES * 60
        for message in oldest:
            reasons = [
                r for r in message.get('reasons') or []
                if not _relay_oauth.recipient_only(r)
            ]
            if reasons and (message.get('age') or 0) >= stuck_after:
                return ('stuck', _lt(
                    "Mail has waited in the relay's queue for more than "
                    "%(minutes)s minutes without reaching %(host)s: %(reason)s",
                    minutes=_relay_oauth.STUCK_MINUTES,
                    host=host or _lt("its server"), reason=reasons[0][:200],
                ))
        return None

    @staticmethod
    def _relay_queue_lifetime_note(reading):
        """Say how long deferred mail waits, from Postfix's own setting.

        :param dict reading: the relay's reading
        :returns: a sentence, a lazy text, or None
        :rtype: odoo.tools.translate.LazyGettext | None
        """
        seconds = reading.get('lifetime')
        if not seconds:
            return None
        for name, size in sorted(
            _QUEUE_LIFETIME_UNITS.values(), key=itemgetter(1), reverse=True,
        ):
            if seconds % size == 0:
                count = seconds // size
                return _lt(
                    "Mail waits in the relay's queue for up to %(time)s, then "
                    "goes back to its sender.",
                    time=alert_text(
                        _QUEUE_LIFETIME_NAMES[name if count == 1 else f"{name}s"],
                        count,
                    ),
                )
        return None

    def _grade_egress_filter(self, inst, issues):
        """Alert, critical, while a staging's egress filter is not in force.

        ``odoo_net_setup`` points odoo's default route at the allowlist
        proxy once, when the sidecar starts, and its healthcheck tells
        whether the route odoo has is still that one. The listing reads
        ``running`` either way: a restart that started odoo after the
        sidecar left a customer's staging, a copy of their
        production, on the open internet with every light green
        (2026-10-08). Graded only while odoo runs; a stopped odoo
        reaches nothing.

        :param inst: the ``cloud.instance`` probed.
        :param list issues: the probe's issues, appended to on alert.
        """
        code = 'instance_egress_filter_lost'
        expected = inst.expected_services()
        unhealthy = getattr(self, '_unhealthy_services', ())
        if not (
            self._container_running
            and (
                ('odoo_net_setup' in expected and 'odoo_net_setup' in unhealthy)
                or ('gatekeeper' in expected and 'gatekeeper' in unhealthy)
            )
        ):
            self._resolve_inst_alert(code)
            return
        issues.append('egress_filter:lost')
        if 'gatekeeper' in expected:
            # Template v10: the filter is the namespace odoo runs in, so
            # nothing opens up; an unhealthy gatekeeper (its sync loop
            # gone, its allowed set empty) is a staging that reaches
            # nothing it is allowed to, which its users notice first.
            message = _lt(
                "The egress filter of '%(name)s' is not working: its "
                "'gatekeeper' container is unhealthy, so odoo reaches "
                "nothing on the internet, allowed or not. Restart the "
                "instance.",
                name=inst.name,
            )
            self._sys("✗ Egress filter not working: 'gatekeeper' is unhealthy.")
        else:
            message = _lt(
                "The egress filter of '%(name)s' is not in force: odoo "
                "reaches the internet without its allowlist. Restart "
                "its 'odoo_net_setup' container.",
                name=inst.name,
            )
            self._sys("✗ Egress filter not in force: 'odoo_net_setup' is unhealthy.")
        self._inst_alert(code, message, level='critical')

    def _resolve_service_alerts(self, inst):
        """Dismiss every per-service container alert of *inst*.

        Covers the services :meth:`_check_other_services` grades — the
        expected ones and any seen on the host — so whatever that method
        could have raised, this can close.
        """
        services = set(inst.expected_services()) | set(self._service_states)
        for svc in sorted(services - {'odoo'}):
            self._resolve_inst_alert(f'instance_service_{svc}_down')
        self._resolve_inst_alert('instance_egress_filter_lost')

    # ── Instance-scoped alert helpers ─────────────────────────────────────

    def _inst_alert(self, code, message, level='warning', payload=None):
        """Raise (or refresh) the instance-scoped alert for *code*.

        Delegates to ``cloud.alert.raise_alert`` rather than repeating
        the dedup rule: this used to be a second search-then-create,
        which is exactly how two copies of one recipe drift apart — and
        this copy was the one missing the unique-index savepoint. The
        private cursor stays, for the same reason ``_alert`` has one:
        an alert about a failure must survive the rollback of the
        transaction that failed.
        """
        self._alerted = True
        inst = self._inst()
        with self._durable_env() as env:
            env['cloud.alert'].raise_alert(
                code, message, level=level,
                instance=env['cloud.instance'].browse(inst.id),
                job=env['cloud.job'].browse(self.job.id),
                payload=payload,
            )

    def _resolve_error_logs_when_quiet(self, code='instance_error_logs'):
        """Dismiss ``instance_error_logs`` only after a full quiet day.

        Or *code*, another alert about what the log already said
        (``instance_concurrency_conflicts``), closed the same way.

        Every other alert this probe raises describes a condition it can
        read right now, so a clean cycle is genuinely the end of it.
        This one describes something that already happened, and the
        window is only the few minutes since the last check: an error
        that fires every six hours raised an alert that the very next
        cycle dismissed, notifying on-call twice about something nobody
        could act on in between, and leaving the panel — which filters
        to active by default — showing nothing at all. That is how a
        cron stayed broken across a whole fleet of panels for a week.

        ``create_date`` is the fallback for rows written before
        ``last_raised_at`` existed; without it every alert open at
        deploy time would stay open for ever.
        """
        inst = self._inst()
        cutoff = odoo_fields.Datetime.now() - timedelta(
            hours=_ERROR_QUIET_HOURS,
        )
        with self._durable_env() as env:
            instance = env['cloud.instance'].browse(inst.id)
            Alert = env['cloud.alert']
            alert = Alert.search(
                Alert._dedup_domain(code, instance=instance),
                limit=1,
            )
            if not alert:
                return
            last_seen = alert.last_raised_at or alert.create_date
            if last_seen and last_seen > cutoff:
                return
            Alert.resolve_alert(code, instance=instance)

    def _resolve_inst_alert(self, code):
        """Dismiss the active instance-scoped alert for *code*.

        Goes through ``resolve_alert`` so the closure reaches the
        on-call channels too: a hand-rolled ``write`` dismissed the row
        silently, leaving every incident that had toasted Telegram
        looking permanently open there.
        """
        inst = self._inst()
        with self._durable_env() as env:
            env['cloud.alert'].resolve_alert(
                code, instance=env['cloud.instance'].browse(inst.id),
            )
