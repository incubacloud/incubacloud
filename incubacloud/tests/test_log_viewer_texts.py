"""The log viewer's texts reach the .po files and come out in the user's language.

The viewer is a standalone page. Its markup is translated by QWeb, but only if
Odoo finds its terms: a doctype as the template's own text makes Odoo skip the
whole page, so the viewer stayed in English whatever the user's language. The
script's texts travel as a dictionary from the controller, keyed as the script
reads them.
"""
import pathlib
import re

from odoo.tests.common import TransactionCase
from odoo.tools.translate import xml_translate

from odoo.addons.incubacloud.controllers.main import CloudController

_PAGE = (
    pathlib.Path(__file__).resolve().parent.parent
    / "views" / "cloud_instance_logs.xml"
)


class TestLogViewerTexts(TransactionCase):

    def test_the_markup_terms_are_found_for_translation(self):
        body = re.search(r"<template[^>]*>(.*)</template>", _PAGE.read_text(), re.DOTALL)
        terms = []
        xml_translate(lambda term: terms.append(term) or term, f"<t>{body.group(1)}</t>")
        for term in ("Pick a day…", "Filter logs…", "⤓ Download", "▶ Live"):
            with self.subTest(term=term):
                self.assertIn(term, terms)

    def test_every_text_the_script_reads_is_sent(self):
        # The first argument of T(...), which may be a ternary of two keys.
        keys = {
            key
            for first in re.findall(r"\bT\(([^,)]*)", _PAGE.read_text())
            for key in re.findall(r"'(\w+)'", first)
        }
        self.assertIn("days_match_cut", keys)
        self.assertTrue(keys)
        self.assertLessEqual(keys, set(CloudController._log_viewer_texts(self.env)))

    def test_the_texts_come_in_the_users_language(self):
        self.env["res.lang"]._activate_lang("es_ES")
        env = self.env(context=self.env.context | {"lang": "es_ES"})
        texts = CloudController._log_viewer_texts(env)
        self.assertEqual(texts["live_off"], "▶ En vivo")
        self.assertEqual(texts["today_live"], "Hoy (en vivo)")
        self.assertEqual(texts["lines"], "{count} líneas")
