"""Every email of this module goes out in the company layout.

The alerts, job notifications and the daily digest were bare HTML — the
digest with a green of one brand written into it — and the mail template
had no layout. They now share ``incubacloud.mail_layout``, which takes
logo, accent, name, website and contact address from the sending company
and names no brand of its own.
"""
import datetime
import re

from odoo.tests.common import TransactionCase, tagged

from ..mail_layout import MAIL_LAYOUT, wrap_in_mail_layout


@tagged('post_install', '-at_install')
class TestTheCompanyLayout(TransactionCase):

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.company.write({
            'email_secondary_color': '#13579b',
            'website': 'https://brand.example.com',
            'email': 'help@brand.example.com',
        })
        self.ICP = self.env['ir.config_parameter'].sudo()
        self.ICP.set_param('incubacloud.mail_logo_url', False)

    def _wrap(self, html='<p>The message itself</p>'):
        """The whole email around ``html``.

        :return: the rendered HTML, as a string.
        """
        return str(wrap_in_mail_layout(self.env, html))

    def test_the_message_is_inside_as_markup(self):
        email = self._wrap()
        self.assertIn('<p>The message itself</p>', email)
        self.assertNotIn('&lt;p&gt;', email)

    def test_harmful_markup_in_the_message_is_dropped(self):
        """Alert messages carry names from outside."""
        email = self._wrap('<p>Disk full</p><script>alert(1)</script>')
        self.assertIn('Disk full', email)
        self.assertNotIn('<script>', email)

    def test_the_accent_is_the_company_button_colour(self):
        self.assertIn('#13579b', self._wrap())

    def test_the_logo_is_this_database_by_default(self):
        self.assertIn(f'/logo.png?company={self.company.id}', self._wrap())

    def test_a_configured_logo_address_wins(self):
        """A database that sleeps cannot serve its own logo to a mail
        client; another address is configured instead."""
        self.ICP.set_param(
            'incubacloud.mail_logo_url', 'https://brand.example.com/logo.png',
        )
        email = self._wrap()
        self.assertIn('https://brand.example.com/logo.png', email)
        self.assertNotIn('/logo.png?company=', email)

    def test_the_footer_names_the_company(self):
        email = self._wrap()
        self.assertIn(self.company.name, email)
        self.assertIn('brand.example.com', email)
        self.assertIn('mailto:help@brand.example.com', email)

    def test_building_it_does_not_need_a_base_url(self):
        """It is built while an alert or a job is recorded; a database
        without ``web.base.url`` must not fail there. Links become
        absolute when ``mail.mail`` sends."""
        # The ORM refuses to delete the parameter; a database can still
        # lack it, as a freshly created test database does.
        self.env.cr.execute(
            "DELETE FROM ir_config_parameter WHERE key = 'web.base.url'",
        )
        self.env.registry.clear_cache()
        self.assertIn('The message itself', self._wrap())

    def test_it_gives_way_to_a_narrow_screen(self):
        """A phone is 390 pixels wide: both tables take the width they
        are given up to 600 pixels, never a fixed 600."""
        # What only Outlook reads, in its conditional comments, is apart.
        email = re.sub(r'<!--.*?-->', '', self._wrap(), flags=re.DOTALL)
        self.assertNotRegex(email, r'width="600"')
        tables = re.findall(r'<table[^>]*>', email)
        self.assertEqual(len(tables), 3)
        for table in tables:
            self.assertIn('width="100%"', table)
        for table in tables[1:]:
            self.assertIn('max-width: 600px', table)
            self.assertIn('width: 100%', table)

    def test_outlook_gets_a_600_pixel_table_around_each_card(self):
        """Classic Outlook ignores ``max-width``; a conditional comment
        only it reads fixes the width there. QWeb drops comments from a
        template, so they must come out as written."""
        email = self._wrap()
        self.assertEqual(email.count('<!--[if mso]><table'), 2)
        self.assertEqual(email.count('<!--[if mso]></td></tr></table><![endif]-->'), 2)
        self.assertEqual(email.count('width="600" align="center"'), 2)
        self.assertNotIn('&lt;!--', email)

    def test_a_long_link_breaks_instead_of_widening_the_email(self):
        """A URL without a space would push the card past a phone."""
        email = self._wrap('<p>https://example.com/%s</p>' % ('a' * 200))
        self.assertIn('overflow-wrap: anywhere', email)
        self.assertIn('word-break: break-word', email)

    def test_the_card_keeps_off_the_screen_edge(self):
        """A few pixels each side, so the card does not touch the edge."""
        self.assertIn('<td align="center" style="padding: 0 8px;">', self._wrap())

    def test_the_logo_shrinks_with_its_column(self):
        """The logo is never wider than its column."""
        email = self._wrap()
        img = re.search(r'<img[^>]*>', email).group(0)
        self.assertIn('max-width: 180px', img)
        self.assertIn('height: auto', img)

    def test_the_backup_quota_template_uses_it(self):
        template = self.env.ref('incubacloud.mail_template_backup_usage_alert')
        self.assertEqual(template.email_layout_xmlid, MAIL_LAYOUT)


@tagged('post_install', '-at_install')
class TestTheJobEmailUsesIt(TransactionCase):
    """Post-install, like the alert tests: creating a user needs every
    module's partner columns, ``account``'s among them."""

    def test_a_job_email_goes_out_in_the_layout(self):
        # A module on top may configure another logo address; this test
        # starts from the default one, as TestTheCompanyLayout does.
        self.env['ir.config_parameter'].sudo().set_param(
            'incubacloud.mail_logo_url', False,
        )
        self.env.company.email_secondary_color = '#13579b'
        user = self.env['res.users'].create({
            'name': 'job-layout', 'login': 'job-layout',
            'email': 'job-layout@example.com',
            'groups_id': [
                (4, self.env.ref('base.group_user').id),
                (4, self.env.ref('incubacloud.group_cloud_project_manager').id),
            ],
            'cloud_notification_level': 'all',
        })
        host = self.env['cloud.host'].create({
            'name': 'job-layout-host', 'ip_address': '10.0.0.61',
            'user': 'ubuntu', 'wildcard_domain': 'job-layout.example.com',
        })
        job_type = self.env['cloud.job.type'].search(
            [('code', '=', 'host_hardening')], limit=1,
        )
        job = self.env['cloud.job'].create({
            'host_id': host.id, 'job_type_id': job_type.id,
        })
        self.env['cloud.job']._notify_by_email(job, 'failed')
        mail = self.env['mail.mail'].sudo().search([
            ('email_to', '=', user.email),
            ('subject', 'like', '[IncubaCloud] Job%'),
        ])
        self.assertEqual(len(mail), 1)
        self.assertIn('#13579b', mail.body_html)
        self.assertIn('/logo.png?company=', mail.body_html)


@tagged('post_install', '-at_install')
class TestDatesInTemplates(TransactionCase):
    """``format_date`` in a mail template of ours: English writes the
    month out, so a reader in Europe cannot take 03/04/2026 for another
    day. A template of another module keeps Odoo's."""

    def setUp(self):
        super().setUp()
        self.env['res.lang']._activate_lang('es_ES')
        self.partner = self.env.user.partner_id

    def _render(self, lang, expression, module='incubacloud_extra',
                field='subject'):
        """``expression`` rendered by a template shipped by ``module``,
        in ``lang``.

        :param str field: ``subject`` (inline template) or ``body_html``
            (QWeb).
        :return: the rendered text.
        """
        template = self.env['mail.template'].create({
            'name': 'dates-%s' % module, 'model_id': self.env.ref(
                'base.model_res_partner').id,
            'subject': '{{ %s }}' % expression,
            'body_html': '<p t-out="%s"/>' % expression,
        })
        self.env['ir.model.data'].create({
            'name': 'dates_probe_%s' % template.id, 'module': module,
            'model': 'mail.template', 'res_id': template.id,
        })
        rendered = template._render_field(
            field, [self.partner.id], set_lang=lang,
        )[self.partner.id]
        return re.sub(r'</?p>', '', str(rendered)) if field == 'body_html' \
            else rendered

    def test_english_writes_the_month_out(self):
        """English dates read "3 December 2026"."""
        self.assertEqual(
            self._render('en_US', 'format_date(datetime.date(2026, 12, 3))'),
            '3 December 2026',
        )

    def test_a_date_as_text_is_written_out_too(self):
        """A date given as text is formatted the same way."""
        self.assertEqual(
            self._render('en_US', "format_date('2026-12-03')"),
            '3 December 2026',
        )

    def test_the_body_of_a_template_is_written_out_too(self):
        """The body is QWeb, the subject an inline template."""
        self.assertEqual(
            self._render(
                'en_US', 'format_date(datetime.date(2026, 12, 3))',
                field='body_html',
            ),
            '3 December 2026',
        )

    def test_the_core_module_templates_too(self):
        """The core module's own templates are ours as well."""
        self.assertEqual(
            self._render(
                'en_US', 'format_date(datetime.date(2026, 12, 3))',
                module='incubacloud',
            ),
            '3 December 2026',
        )

    def test_spanish_stays_as_the_language_has_it(self):
        """Spanish keeps the language's day/month/year."""
        self.assertEqual(
            self._render('es_ES', 'format_date(datetime.date(2026, 12, 3))'),
            '03/12/2026',
        )

    def test_a_format_asked_for_wins(self):
        """A format given in the template is used as it is."""
        self.assertEqual(
            self._render(
                'en_US',
                "format_date(datetime.date(2026, 12, 3), 'yyyy-MM-dd')",
            ),
            '2026-12-03',
        )

    def test_the_language_asked_for_decides(self):
        """``lang_code`` picks the pattern, not the template's language."""
        self.assertEqual(
            self._render(
                'en_US',
                "format_date(datetime.date(2026, 12, 3), lang_code='es_ES')",
            ),
            '03/12/2026',
        )
        self.assertEqual(
            self._render(
                'es_ES',
                "format_date(datetime.date(2026, 12, 3), lang_code='en_US')",
            ),
            '3 December 2026',
        )

    def test_a_template_of_another_module_keeps_odoos_date(self):
        """The module may sit on a database whose invoices and quotes
        already go out: they keep the language's own pattern."""
        for module in ('sale', 'account'):
            self.assertEqual(
                self._render(
                    'en_US', 'format_date(datetime.date(2026, 12, 3))',
                    module=module,
                ),
                '12/03/2026',
                module,
            )

    def test_a_render_without_a_template_keeps_odoos_date(self):
        """Rendering that is not a template of ours is Odoo's own."""
        context = self.env['mail.render.mixin'].with_context(
            lang='en_US',
        )._render_eval_context()
        self.assertEqual(
            context['format_date'](datetime.date(2026, 12, 3)), '12/03/2026',
        )
