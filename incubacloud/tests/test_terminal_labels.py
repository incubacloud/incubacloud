"""The web terminals' status bar is written in the user's language.

Both terminal pages share one script that names every state of the
session in a bar. The script cannot translate: the page hands it the
texts, written by the server in the language of the user.
"""
import json
import re

from odoo.addons.incubacloud.controllers._terminal_labels import terminal_labels
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestTerminalLabels(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['res.lang']._activate_lang('es_ES')
        self.es = self.env(context=self.env.context | {'lang': 'es_ES'})

    def test_every_state_of_the_bar_is_spanish_for_a_spanish_user(self):
        labels = terminal_labels(self.es)
        self.assertEqual(
            labels['waiting_ssh'], 'Esperando a que arranque el SSH del servidor…')
        self.assertEqual(labels['establishing'], 'Estableciendo la conexión SSH…')
        self.assertEqual(labels['badge_connected'], 'Conectado')
        self.assertEqual(labels['badge_closed'], 'Cerrado')
        self.assertEqual(labels['badge_paused'], 'En pausa')
        self.assertEqual(labels['session_closed'], 'Sesión cerrada.')
        english = terminal_labels(self.env(context=self.env.context | {'lang': 'en_US'}))
        for key, text in labels.items():
            if key in ('badge_error', 'error'):
                continue
            self.assertNotEqual(text, english[key], key)

    def test_the_figures_stay_placeholders_for_the_script(self):
        labels = terminal_labels(self.es)
        self.assertIn('{n}', labels['badge_idle'])
        self.assertIn('{n}', labels['closing_in'])
        self.assertIn('{n}', labels['lost_note'])
        self.assertIn('{err}', labels['error'])
        self.assertIn('{n}', labels['input_refused_why'])
        self.assertIn('{err}', labels['input_refused_why'])

    def test_the_script_carries_the_labels_as_json(self):
        labels = terminal_labels(self.es)
        html = self.env['ir.qweb']._render('incubacloud.terminal_client_script', {
            'csrf_token': 'x', 'session_info': {}, 'session_id': 's',
            'base_path': '/cloud/terminal/', 'cursor_color': '#fff',
            'json': json, 'labels': labels,
        })
        found = re.search(r'var LABELS\s*=\s*(\{.*?\});', str(html), re.DOTALL)
        self.assertTrue(found)
        self.assertEqual(json.loads(found.group(1)), labels)
