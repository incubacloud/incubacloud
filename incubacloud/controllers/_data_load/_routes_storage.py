"""The Storage card of an instance: its readings, and Measure now.

Mixed into ``CloudDataLoadController`` in ``data_load.py``. The readings
are the rows of ``cloud.instance.storage`` that the hidden job
``measure_storage`` stores; the names of tables and modules in them come
from the customer's database and are shown escaped.
"""

from odoo import _, http
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from ...models.cloud_instance_coverage import protection_on
from .._safe_error import safe_error_response
from ._helpers import _job_response


class StorageMixin:
    """Read an instance's storage readings and ask for a new one."""

    def _storage_instance(self, instance_id):
        """Return the instance asked about, or None when the caller cannot read it.

        An instance the caller cannot read is answered as one that does
        not exist.

        :param int instance_id: the instance asked about
        :rtype: cloud.instance | None
        """
        instance = request.env["cloud.instance"].browse(instance_id)
        try:
            if not instance.exists():
                return None
            instance.check_access("read")
        except AccessError:
            return None
        return instance

    @http.route(["/cloud/get_instance_storage"], type="jsonrpc", auth="user")
    def cloud_get_instance_storage(self, instance_id, window="90d", details=False):
        """Return the Storage card of an instance, for whoever can see it.

        :param int instance_id: the instance
        :param str window: ``90d`` or ``2y``, the window of ``series``
        :param bool details: whether ``latest`` carries ``tables`` and
            ``modules``, for the details panel
        :return: ``{"ok": True, "read_at", "window", "can_measure",
            "measure_blocked", "measuring", "stale", "latest", "series"}``,
            or ``{"ok": False, "error"}``
        :rtype: dict
        """
        instance = self._storage_instance(instance_id)
        if not instance:
            return {"ok": False, "error": _("Instance not found")}
        try:
            answer = instance._storage_answer(window, bool(details))
        except UserError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "read_at": instance._now_iso(), **answer}

    @http.route(["/cloud/measure_instance_storage"], type="jsonrpc", auth="user")
    def cloud_measure_instance_storage(self, instance_id):
        """Queue a reading of an instance's storage, from Consultant up.

        A reading that has not ended is answered instead of a second one.

        :param int instance_id: the instance
        :return: ``{"ok": True, "job_id", "state", …}`` as the routes that
            queue a job answer (``_job_response``), or ``{"ok": False,
            "error"}``
        :rtype: dict
        """
        self._sec()._check_can_deploy()
        instance = self._storage_instance(instance_id)
        if not instance:
            return {"ok": False, "error": _("Instance not found")}
        try:
            job_id = instance._measure_storage_now()
        except UserError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 — surfaced, not swallowed
            return safe_error_response(
                exc, _("Could not measure the storage of this instance"),
            )
        return {"ok": True, **_job_response(request.env, job_id)}

    @http.route(["/cloud/get_fit_to_installed"], type="jsonrpc", auth="user")
    def cloud_get_fit_to_installed(self, instance_id):
        """Return what Fit to installed proposes for an instance's lines.

        From Consultant up, who edits an instance's repositories. Read
        only: it reads no repository and queues nothing; when ``fresh`` is
        false the dialog asks ``/cloud/measure_instance_storage`` for a
        reading first, and applies what the person confirms through
        ``/cloud/save_instance``, which checks it.

        :param int instance_id: the instance
        :return: ``{"ok": True, "read_at", "measured_at", "fresh",
            "measuring", "measure_blocked", "lines", "unplaced_dependencies",
            "uncovered"}``; ``lines`` None while there is no reading of the
            modules. Or ``{"ok": False, "error"}``, also while the
            protection of the installed modules is off (``protection_on``)
        :rtype: dict
        """
        self._sec()._check_cloud_group("group_cloud_consultant")
        instance = self._storage_instance(instance_id)
        if not instance:
            return {"ok": False, "error": _("Instance not found")}
        if not protection_on(request.env):
            return {"ok": False, "error": _(
                "Fit to installed is off in this panel, as is the protection "
                "of the installed modules."
            )}
        return {
            "ok": True,
            "read_at": instance._now_iso(),
            **instance._fit_to_installed_answer(),
        }
