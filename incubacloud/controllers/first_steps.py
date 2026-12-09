"""The first steps card's calls (``models/cloud_first_step.py``).

What the card shows the signed-in user, whether they closed it, and
«Create my Odoo», which makes what is missing of their first Odoo. A
layer inherits the controller to add its own calls.
"""
import logging
from contextlib import suppress

from odoo import http
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http import request

_logger = logging.getLogger(__name__)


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
    def cloud_first_steps_create_odoo(self, name=None, odoo_version=None,
                                      project_id=None, instance_id=None, **_ignored):
        """Make what is missing of the project, its production and its deploy.

        The route is where the transaction ends: one savepoint holds the
        whole of ``cloud.first.steps._create_my_odoo``, what a layer adds
        included, and the card's state that follows, so a refusal leaves
        neither project nor production nor job. Only *name*,
        *odoo_version* and the ids of what the card showed are read; any
        other parameter is ignored, a
        ``context`` among them (Odoo 19 hands it to the endpoint as one
        more argument; the environment keeps the session's). A refusal
        says the panel's own words (``_create_odoo_refusal``); the card's
        state goes with it unless reading it is denied. A
        ``ConcurrencyError``, a serialization failure or an integrity
        error is not caught: Odoo repeats the whole request, or undoes it.

        :param str name: the new project's name, when there is no project
        :param str odoo_version: its series
        :param project_id: the project the card showed, False for none
        :param instance_id: the production the card showed, False for none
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
                Steps._create_my_odoo(
                    name=name, odoo_version=odoo_version,
                    project_id=project_id, instance_id=instance_id,
                )
                state = Steps._state(user)
        except AccessError:
            return {"ok": False}
        except UserError as error:
            answer = {"ok": False, **self._create_odoo_refusal(error)}
            # Without the card's state when it cannot be read: the refusal is said.
            with suppress(AccessError):
                answer["state"] = Steps._state(user)
            return answer
        return {"ok": True, "state": state}

    @staticmethod
    def _create_odoo_refusal(error):
        """The words and the field the browser gets for a refused «Create my Odoo».

        Said as raised: the panel's own refusals, a ``UserError`` itself
        (no server ready, the destination, the quota, a deploy already
        waiting...), and an error of the form's fields (one carrying
        ``first_steps_field``). Any other kind, a constraint's
        ``ValidationError``, a ``MissingError`` or a ``RedirectWarning``,
        may name a record or a detail of the database: a generic refusal,
        the error logged. A ``ValidationError`` comes back the same on
        every try: its refusal leads to creating it step by step, whose
        forms say what to change, instead of asking to try again.

        :param error: the ``UserError`` caught
        :return: ``{error, field}``
        :rtype: dict
        """
        field = getattr(error, "first_steps_field", None)
        if field or type(error) is UserError:
            return {"error": str(error), "field": field}
        _logger.warning("First steps: Create my Odoo refused: %s", error)
        if isinstance(error, ValidationError):
            return {
                "error": request.env._(
                    "Your Odoo could not be created with these settings. Create "
                    "it step by step from Projects to see what to change."
                ),
                "field": None,
            }
        return {
            "error": request.env._("Your Odoo could not be created. Try again in a moment."),
            "field": None,
        }
