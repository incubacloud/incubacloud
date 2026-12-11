"""The commit each repository of an instance runs, read from its image.

Every image the panel builds holds the ``incubacloud-heads.txt`` that
``deploy.sh fetch-repos`` wrote next to the trees it downloaded: the build
copies both in the same layer (``COPY custom /opt/odoo/custom``). After the
step that puts an image in service — a deploy's «Start instance», a
rebuild's «Restart instance», a move's cutover — ``deploy.sh running-heads``
reads that file out of the image the ``odoo`` container was created from,
and the job's hook keeps it on the instance (``cloud.instance.running_heads``).

Neither the job's log nor the files on the server would do: the first says
what was downloaded, and after a refused boot test the second names the
image that was not applied. The rule the hooks follow: what is kept changes
only once the restart has begun, and from then on it is what was read after
it, or nothing.
"""
import re

from odoo import fields

#: The label of the step, in every flow that runs it. Its exit status is
#: never an error of the job (each flow's ``parse_results``).
LABEL_RUNNING_HEADS = "Read the running commits"

_HEAD_RE = re.compile(
    r"^\[incubacloud\] running head: ([A-Za-z0-9_][A-Za-z0-9_.-]*)"
    r" ([A-Za-z0-9._/+-]{1,200}) ([0-9a-f]{40}|[0-9a-f]{64})$",
    re.MULTILINE,
)
_COUNT_RE = re.compile(r"^\[incubacloud\] running heads: (\d+)$", re.MULTILINE)
_IMAGE_RE = re.compile(
    r"^\[incubacloud\] image of the odoo container: (sha256:[0-9a-f]{64})$",
    re.MULTILINE,
)


def parse_running_heads(stdout):
    """Return what ``deploy.sh running-heads`` read, or None.

    The reading counts only when it came whole: its last line gives the
    number of heads, and the lines before must be that many, one alias
    each.

    :param str stdout: the step's output
    :return: ``{"image": str, "heads": {alias: {"sha", "ref"}}}``, or None
        when the output holds no whole reading
    :rtype: dict | None
    """
    text = stdout or ""
    counts = _COUNT_RE.findall(text)
    if not counts:
        return None
    heads = {}
    for alias, ref, sha in _HEAD_RE.findall(text):
        if alias in heads:
            return None
        heads[alias] = {"sha": sha, "ref": ref}
    if int(counts[-1]) != len(heads):
        return None
    image = _IMAGE_RE.findall(text)
    return {"image": image[-1] if image else "", "heads": heads}


def commit_web_url(url, sha, gitlab=False):
    """Return the page of commit *sha* of the repository at *url*, or ''.

    GitHub: ``https://github.com/<owner>/<repo>/commit/<sha>``; a Git
    provider (GitLab): ``<its URL>/-/commit/<sha>``. Only for an https URL
    and a full commit, never with credentials in it.

    :param str url: the repository's URL, as a line stores it
    :param str sha: the commit
    :param bool gitlab: whether the repository is a Git provider's
    :rtype: str
    """
    base = (url or "").strip().rstrip("/").removesuffix(".git")
    if not base.startswith("https://") or "@" in base.split("/", 3)[2]:
        return ""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha or ""):
        return ""
    if gitlab:
        return f"{base}/-/commit/{sha}"
    if not base.startswith("https://github.com/"):
        return ""
    return f"{base}/commit/{sha}"


class RunningHeadsMixin:
    """Read and keep the commits an instance runs, for instance executors.

    Expects the executor API: ``_inst()``, ``job``, ``env``, ``run_script()``
    and ``_sys()``. The step is ``_running_heads_step``; the values for the
    write a hook already makes on the instance, ``_record_running_heads``.
    """

    def _running_heads_step(self, d):
        """Return the step that reads the commits the instance's image holds.

        Attached and never fatal: it reads one small file out of an image
        already on the host, and exits 0 whatever it found.

        :param str d: the instance's directory on its host
        :return: a ``get_commands`` step
        :rtype: tuple
        """
        return (
            LABEL_RUNNING_HEADS,
            self.run_script("deploy.sh", ["running-heads", d]),
        )

    def _running_heads_restart_label(self):
        """Return the step whose start changes what the instance runs, or None.

        None for a run that does not read the commits at all: what is kept
        then stays as it is, whatever ran.

        :rtype: str | None
        """
        return None

    def _restart_began(self, results):
        """Whether this job started the step that changes what runs.

        In *results*, or in the job's log ("Running: <label>", each
        attempt's), as ``_left_unapplied`` reads it.

        :param results: what the steps answered, or None
        :rtype: bool
        """
        label = self._running_heads_restart_label()
        if not label:
            return False
        if results and label in results:
            return True
        return bool(self.env["cloud.job.log.chunk"].sudo().search_count(
            [("job_id", "=", self.job.id), ("content", "=", f"Running: {label}")],
            limit=1,
        ))

    def _record_running_heads(self, results):
        """Return the values that keep what this run left running.

        For the write the calling hook already makes on the instance: no
        write of its own. The reading when the step answered whole; nothing
        kept (``False``) when the restart began and no whole reading came,
        as the instance may run another image than the one kept; and no
        value at all otherwise, as what runs did not change.

        :param results: what the steps answered, or None
        :return: ``{"running_heads": ...}`` or ``{}``
        :rtype: dict
        """
        inst = self._inst()
        if not inst or not self._running_heads_restart_label():
            return {}
        step = (results or {}).get(LABEL_RUNNING_HEADS)
        if step is not None:
            reading = parse_running_heads(step.get("stdout"))
            if reading is not None:
                record = inst._running_heads_record(reading, self.job)
                self._sys(
                    f"Running commits recorded: {len(record['heads'])}"
                    " repositories."
                )
                return {"running_heads": record}
        elif not self._restart_began(results):
            return {}
        if inst.running_heads:
            self._sys(
                "The running commits could not be read: the instance shows"
                " them as not recorded until its next rebuild."
            )
        return {"running_heads": False}

    @classmethod
    def _running_heads_job_codes(cls):
        """Return the job types that may change the commits an instance runs.

        Every registered executor that carries the step, layers' included:
        «Freeze» refuses while one of them is queued or running.

        :return: the ``cloud.job.type`` codes, sorted
        :rtype: list[str]
        """
        from .registry import executor_registry
        return sorted(
            code for code, executor in executor_registry.all().items()
            if issubclass(executor, RunningHeadsMixin)
        )


def running_heads_now():
    """Return the time a reading is kept with, as the record stores it.

    :rtype: str
    """
    return fields.Datetime.to_string(fields.Datetime.now())
