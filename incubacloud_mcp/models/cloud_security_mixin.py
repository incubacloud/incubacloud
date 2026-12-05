"""The panel's permission checks know when an agent is calling."""

from odoo import models

from .cloud_audit_log import agent_mark


class CloudSecurityMixin(models.AbstractModel):
    """An agent's call, through the MCP endpoint or the assistant."""

    _inherit = "cloud.security.mixin"

    def _acting_through_agent(self):
        """Return whether the current request runs an agent's call.

        Read as the audit reads it (:func:`agent_mark`): the mark the MCP
        endpoint and the assistant leave on the request, never a context
        key a panel user could send; without a request, the context.

        :rtype: bool
        """
        return bool(agent_mark(self.env)) or super()._acting_through_agent()
