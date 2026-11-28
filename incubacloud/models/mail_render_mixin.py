"""Dates in the mail templates of IncubaCloud's modules: English writes
the month out."""
from odoo import api, models
from odoo.tools import get_lang

ENGLISH_DATE_FORMAT = 'd MMMM y'
OWN_MODULE_PREFIX = 'incubacloud'


class MailRenderMixin(models.AbstractModel):
    _inherit = 'mail.render.mixin'

    def _is_own_mail_template(self):
        """Whether ``self`` is a single mail template that one of
        IncubaCloud's modules ships (its external id is in a module
        named ``incubacloud*``).

        :return: True for such a template; False for any other record,
            template of another module or one without an external id.
        """
        if self._name != 'mail.template' or len(self) != 1:
            return False
        xmlid = self.get_external_id().get(self.id) or ''
        return xmlid.split('.')[0].startswith(OWN_MODULE_PREFIX)

    @api.model
    def _render_eval_context(self):
        """Evaluation context of every template, with ``format_date`` of
        the templates IncubaCloud's modules ship writing English dates
        out ("3 December 2026").

        The language's own pattern for English is month first
        (12/03/2026), which a reader in Europe takes for another day.
        Only a date asked for without a format, in an English language,
        changes: any other language keeps the pattern it has, and a
        format given in the template wins. The templates of Odoo and of
        other modules keep Odoo's ``format_date``: this module may be
        installed on a database that already runs.

        :return: the context of ``mail.render.mixin``, with
            ``format_date`` replaced when the template is ours.
        """
        context = super()._render_eval_context()
        if not self._is_own_mail_template():
            return context
        format_date = context['format_date']

        def format_date_unambiguous(date, date_format=False, lang_code=False):
            """``format_date`` of the template context, with the English
            long format when none is given."""
            if not date_format and get_lang(self.env, lang_code).code.startswith('en'):
                date_format = ENGLISH_DATE_FORMAT
            return format_date(date, date_format, lang_code)

        context['format_date'] = format_date_unambiguous
        return context
