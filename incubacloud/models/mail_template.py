"""The methods of a mail template that only the server's code calls."""
from odoo import api, models


class MailTemplate(models.Model):
    """Marks as internal what no page of Odoo's nor of the panel's calls."""

    _inherit = "mail.template"

    @api.private
    def send_mail(self, res_id, force_send=False, raise_exception=False,
                  email_values=None, email_layout_xmlid=False):
        """Make the mail of one record, as Odoo does.

        :param int res_id: the record the template is rendered on
        :param bool force_send: send it now instead of from the queue
        :param bool raise_exception: raise when sending it now fails
        :param dict email_values: values written over the template's
        :param str email_layout_xmlid: the layout around the body
        :return: the id of the ``mail.mail`` made
        :rtype: int
        """
        return super().send_mail(
            res_id, force_send=force_send, raise_exception=raise_exception,
            email_values=email_values, email_layout_xmlid=email_layout_xmlid,
        )

    @api.private
    def send_mail_batch(self, res_ids, force_send=False, raise_exception=False,
                        email_values=None, email_layout_xmlid=False):
        """Make the mails of several records, as Odoo does.

        :param list res_ids: the records the template is rendered on
        :param bool force_send: send them now instead of from the queue
        :param bool raise_exception: raise when sending them now fails
        :param dict email_values: values written over the template's
        :param str email_layout_xmlid: the layout around the body
        :return: the ``mail.mail`` records made
        """
        return super().send_mail_batch(
            res_ids, force_send=force_send, raise_exception=raise_exception,
            email_values=email_values, email_layout_xmlid=email_layout_xmlid,
        )
