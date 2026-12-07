"""The first steps card's calls (``models/cloud_first_step.py``).

What the card shows the signed-in user, whether they closed it, and
«Create my Odoo», which makes what is missing of their first Odoo. A
layer inherits the controller to add its own calls.
"""
from odoo import http
from odoo.exceptions import AccessError, UserError
from odoo.http import request


class FirstSteps(http.Controller):
    """``/cloud/first_steps``, closing or opening the card again, and «Create my Odoo»."""

    @http.route(
        "/cloud/first_steps", type="jsonrpc", auth="user", methods=["POST"],
    )
    def cloud_first_steps(self):
        """Return what the first steps card shows the signed-in user.

        :return: ``cloud.first.steps._state``: ``{enabled: False}`` without
            the Manager role or with the steps off
        :rtype: dict
        """
        return request.env["cloud.first.steps"]._state(request.env.user)

    @http.route(
        "/cloud/first_steps/set_hidden", type="jsonrpc", auth="user",
        methods=["POST"],
    )
    def cloud_first_steps_set_hidden(self, hidden):
        """Close the card for the signed-in user, or open it again.

        :param bool hidden: close it
        :return: the card's state after the change, ``{enabled: False}``
            where the user does not get the card
        :rtype: dict
        """
        Steps = request.env["cloud.first.steps"]
        user = request.env.user
        if not Steps._enabled() or not user.has_group("incubacloud.group_cloud_manager"):
            return {"enabled": False}
        Steps._set_display(user, bool(hidden))
        return Steps._state(user)

    @http.route(
        "/cloud/first_steps/create_odoo", type="jsonrpc", auth="user",
        methods=["POST"],
    )
    def cloud_first_steps_create_odoo(self, name=None, odoo_version=None, **_ignored):
        """Make what is missing of the project, its production and its deploy.

        The route is where the transaction ends: one savepoint holds the
        whole of ``cloud.first.steps._create_my_odoo``, what a layer adds
        included, so a refusal leaves neither project nor production nor
        job. Only *name* and *odoo_version* are read; any other parameter
        is ignored, a ``context`` among them. A ``ConcurrencyError``, a
        serialization failure or an integrity error is not caught: Odoo
        repeats the whole request, or undoes it.

        :param str name: the new project's name, when there is no project
        :param str odoo_version: its series
        :return: ``{ok: True, state}``; ``{ok: False, error, field, state}``
            when refused, ``field`` being ``name``, ``odoo_version`` or
            None; ``{ok: False}`` alone without the Manager role, with the
            first steps off or on an ``AccessError``
        :rtype: dict
        """
        Steps = request.env["cloud.first.steps"]
        user = request.env.user
        if not Steps._enabled() or not user.has_group("incubacloud.group_cloud_manager"):
            return {"ok": False}
        try:
            with request.env.cr.savepoint():
                Steps._create_my_odoo(name=name, odoo_version=odoo_version)
        except AccessError:
            return {"ok": False}
        except UserError as error:
            return {
                "ok": False,
                "error": str(error),
                "field": getattr(error, "first_steps_field", None),
                "state": Steps._state(user),
            }
        return {"ok": True, "state": Steps._state(user)}
