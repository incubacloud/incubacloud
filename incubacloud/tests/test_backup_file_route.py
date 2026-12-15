"""``/cloud/job/<id>/backup_file/<generation>``: check, audit, redirect.

A backup the instance's server serves (the setting Backup downloads, mode
``server``, 10-dec-2026) leaves the panel as a 302 to that server's
address, which carries the credential, only after the one check of every
way out (``backup_delivery.authorized_backup_file``). The route opens no
connection to the server.
"""
import pathlib
import re
from datetime import timedelta
from unittest.mock import patch

import asyncssh

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import HttpCase

from ..models.backup_delivery import backup_file_path, download_token


@tagged("post_install", "-at_install")
class TestTheBackupFileRoute(HttpCase):
    """A developer of the project, a finished download its instance's
    server serves, and the users the route refuses."""

    def setUp(self):
        """The users, the project, the job and its served file."""
        super().setUp()
        groups = "base.group_user,incubacloud.group_cloud_developer"
        self.dev = new_test_user(
            self.env, login="served-dev", password="served-dev-pw", groups=groups,
        )
        self.stakeholder = new_test_user(
            self.env, login="served-sh", password="served-sh-pw",
            groups="base.group_user,incubacloud.group_cloud_user",
        )
        host = self.env["cloud.host"].create({
            "name": "served", "ip_address": "10.0.0.87",
            "user": "ubuntu", "wildcard_domain": "served.example.com",
        })
        project = self.env["cloud.project"].create({
            "name": "Served", "member_ids": [(4, self.dev.id), (4, self.stakeholder.id)],
        })
        self.instance = self.env["cloud.instance"].create({
            "name": "served-staging", "project_id": project.id,
            "environment": "staging", "host_id": host.id, "state": "deployed",
        })
        self.domain = self.env["cloud.instance.domain"].create({
            "instance_id": self.instance.id, "hostname": "shop.example.com",
        })
        self.job = self.env["cloud.job"].sudo().create({
            "name": "backup_download", "host_id": host.id,
            "instance_id": self.instance.id, "state": "done",
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "backup_download")], limit=1,
            ).id,
        })
        self.generation = "ab" * 16
        self.served = self.env["ir.attachment"].sudo().create({
            "name": "served-staging-backup.zip", "type": "url",
            "url": backup_file_path(self.job.id, self.generation),
            "description": "shop.example.com",
            "mimetype": "application/zip",
            "res_model": "cloud.job", "res_id": self.job.id,
        })
        self.token = download_token(self.env, self.job.id, self.generation)
        connect = patch.object(asyncssh, "connect", autospec=True)
        self.ssh = connect.start()
        self.addCleanup(connect.stop)

    def _get(self, generation=None, login="served-dev", job=None, method="GET"):
        """Ask for the served file as *login*, without following redirects.

        :rtype: requests.Response
        """
        self.env.flush_all()
        if login:
            self.authenticate(login, f"{login}-pw")
        path = backup_file_path((job or self.job).id, generation or self.generation)
        # Odoo 18's url_open has no method: a HEAD is asked with head=True.
        return self.url_open(path, allow_redirects=False, head=method == "HEAD")

    def _audits(self):
        """The audit rows of the job."""
        return self.env["cloud.audit.log"].sudo().search([
            ("job_id", "=", self.job.id),
            ("action", "=", "Backup download link opened"),
        ])

    def test_a_developer_is_sent_to_the_server(self):
        response = self._get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"],
            f"https://shop.example.com/.incubacloud/dl/{self.generation[:16]}/"
            f"{self.token}/archive.zip",
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        (audit,) = self._audits()
        self.assertEqual(
            (audit.user_id, audit.instance_id, audit.details),
            (self.dev, self.instance, "served-staging-backup.zip"),
        )
        self.assertNotIn(self.token, audit.details or "")
        self.assertNotIn(self.token, response.text)
        job = self.env["cloud.job"].with_user(self.dev).browse(self.job.id)
        self.assertNotIn(self.token, str(job._format()))
        self.ssh.assert_not_called()

    def test_without_a_session_it_asks_to_sign_in(self):
        response = self._get(login=None)
        self.assertIn(response.status_code, (302, 303))
        self.assertIn("/web/login", response.headers["Location"])
        self.assertFalse(self._audits())

    def test_every_refusal_is_a_page_that_does_not_exist(self):
        cases = {
            "below Developer": {"login": "served-sh"},
            "another generation": {"generation": "cd" * 16},
        }
        for case, kwargs in cases.items():
            with self.subTest(case=case):
                self.assertEqual(self._get(**kwargs).status_code, 404)
        self.job.state = "started"
        self.assertEqual(self._get().status_code, 404)
        self.job.state = "done"
        self.job.job_type_id = self.env["cloud.job.type"].search(
            [("code", "=", "rebuild_instance")], limit=1,
        )
        self.assertEqual(self._get().status_code, 404)
        self.assertFalse(self._audits())
        self.ssh.assert_not_called()

    def test_a_file_the_panel_keeps_has_no_generation(self):
        self.served.unlink()
        self.env["ir.attachment"].sudo().create({
            "name": "kept.zip", "raw": b"PK",
            "url": backup_file_path(self.job.id, self.generation),
            "res_model": "cloud.job", "res_id": self.job.id,
        })
        self.assertEqual(self._get().status_code, 404)

    def test_a_user_who_lost_the_role_gets_404(self):
        self.dev.groups_id = [(3, self.env.ref("incubacloud.group_cloud_developer").id)]
        self.env.flush_all()
        self.assertEqual(self._get().status_code, 404)

    def test_past_two_hours_it_has_expired(self):
        """Before the hourly cleanup removed it: 410, saying so."""
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(hours=2, minutes=1), self.served.id),
        )
        response = self._get()
        self.assertEqual(response.status_code, 410)
        self.assertIn("This download has expired.", response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertFalse(self._audits())

    def test_the_expired_page_is_a_page_of_the_panel(self):
        """Language, title, heading, the sentence, a way back, the panel's
        fonts and no other asset: in the user's language."""
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(hours=2, minutes=1), self.served.id),
        )
        response = self._get()
        self.assertEqual(response.status_code, 410)
        page = response.text
        self.assertIn('<html lang="en-US">', page)
        self.assertIn("<title>Download expired</title>", page)
        self.assertIn("<h1>Download expired</h1>", page)
        self.assertIn("This download has expired.", page)
        self.assertIn('<a href="/cloud">Back to the panel</a>', page)
        self.assertIn("Hanken Grotesk", page)
        self.assertIn("#f3f7f4", page)
        self.assertEqual(
            re.findall(r'(?:href|src)="([^"]+)"', page),
            [
                "/incubacloud/static/src/img/icon-solid.svg",
                "/incubacloud/static/fonts/fonts.css",
                "/cloud",
            ],
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.env["res.lang"]._activate_lang("es_ES")
        self.dev.lang = "es_ES"
        spanish = self._get().text
        self.assertIn('<html lang="es-ES">', spanish)
        self.assertIn("<h1>Descarga caducada</h1>", spanish)
        self.assertIn('<a href="/cloud">Volver al panel</a>', spanish)

    def test_the_download_button_forces_a_download_only_for_the_panel_s_file(self):
        """``download`` on the link to the route made the browser save the
        expired page as ``<generation>.html``: only ``/web/content``, which
        forces the download by its header, carries it; the route opens in
        its own tab, which shows the 410 page when the link expired."""
        template = (
            pathlib.Path(__file__).resolve().parent.parent / "static" / "src"
            / "components" / "instance_detail" / "instance_detail.xml"
        ).read_text()
        start = template.index('t-att-href="job.download_url"')
        link = template[start:template.index("</a>", start)]
        self.assertNotIn('download=""', link)
        self.assertIn(
            't-att-download="job.download_url.startsWith(\'/web/content\')"', link,
        )
        self.assertIn("? false : '_blank'", link)
        self.assertIn("? false : 'noopener noreferrer'", link)

    def test_a_head_is_refused(self):
        self.assertEqual(self._get(method="HEAD").status_code, 405)
        self.assertFalse(self._audits())

    def test_the_jobs_list_and_web_content_lead_to_the_route(self):
        """The job's download and ``/web/content`` of the attachment both
        go through the route, which checks."""
        job = self.env["cloud.job"].with_user(self.dev).browse(self.job.id)
        self.assertEqual(job._format()[0]["download_url"], self.served.url)
        self.authenticate("served-dev", "served-dev-pw")
        response = self.url_open(
            f"/web/content/{self.served.id}?download=true", allow_redirects=False,
        )
        self.assertIn(response.status_code, (301, 302, 303))
        self.assertTrue(response.headers["Location"].endswith(self.served.url))

    def test_an_odd_generation_is_a_page_that_does_not_exist(self):
        """Not one the panel makes: 404, never an error of the server."""
        self.env["ir.attachment"].sudo().create({
            "name": "odd.zip", "type": "url",
            "url": backup_file_path(self.job.id, "not-a-generation"),
            "description": "shop.example.com",
            "res_model": "cloud.job", "res_id": self.job.id,
        })
        self.assertEqual(self._get(generation="not-a-generation").status_code, 404)
        self.assertFalse(self._audits())

    def test_the_jobs_list_links_only_the_route_of_a_delivery(self):
        """Another attachment of type ``url``, newer, gets no link: its
        address never reaches one, and ``/web/content`` refuses it."""
        for url in (
            "javascript:alert(document.cookie)",
            "https://elsewhere.example.com/backup.zip",
            backup_file_path(self.job.id, "not-a-generation"),
            backup_file_path(self.job.id + 1, self.generation),
        ):
            with self.subTest(url=url):
                other = self.env["ir.attachment"].sudo().create({
                    "name": "other.zip", "type": "url", "url": url,
                    "description": "shop.example.com",
                    "res_model": "cloud.job", "res_id": self.job.id,
                })
                job = self.env["cloud.job"].with_user(self.dev).browse(self.job.id)
                self.assertIsNone(job._format()[0]["download_url"])
                self.authenticate("served-dev", "served-dev-pw")
                response = self.url_open(
                    f"/web/content/{other.id}?download=true", allow_redirects=False,
                )
                self.assertEqual(response.status_code, 404)
                other.unlink()

    def test_a_domain_the_instance_no_longer_has_is_404_both_ways(self):
        """The route and ``/web/content`` refuse a delivery whose domain
        left the instance: nothing points at a name someone else may own."""
        self.domain.unlink()
        self.assertEqual(self._get().status_code, 404)
        response = self.url_open(
            f"/web/content/{self.served.id}?download=true", allow_redirects=False,
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self._audits())

    def test_an_instance_moved_to_another_server_is_404_both_ways(self):
        """Downloaded, then moved: the domain now points at the new
        server, which never had that file server, so the route and
        ``/web/content`` refuse the delivery instead of sending the
        address and its credential there."""
        other = self.env["cloud.host"].create({
            "name": "served-new", "ip_address": "10.0.0.88",
            "user": "ubuntu", "wildcard_domain": "served-new.example.com",
        })
        self.instance.sudo().write({"host_id": other.id})
        self.assertEqual(self._get().status_code, 404)
        response = self.url_open(
            f"/web/content/{self.served.id}?download=true", allow_redirects=False,
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(self._audits())

    def test_only_the_panel_writes_the_address_of_a_job_s_file(self):
        """A Developer, who may write the job, may not create nor change
        an attachment of type ``url`` of it."""
        attachments = self.env["ir.attachment"].with_user(self.dev)
        with self.assertRaises(AccessError):
            attachments.create({
                "name": "x.zip", "type": "url",
                "url": "javascript:alert(document.cookie)",
                "res_model": "cloud.job", "res_id": self.job.id,
            })
        with self.assertRaises(AccessError):
            self.served.with_user(self.dev).write({"description": "elsewhere.example.com"})
        binary = self.env["ir.attachment"].sudo().create({
            "name": "notes.txt", "raw": b"notes",
            "res_model": "cloud.job", "res_id": self.job.id,
        })
        with self.assertRaises(AccessError):
            binary.with_user(self.dev).write({"type": "url", "url": "javascript:alert(1)"})
        self.assertEqual(self.served.description, "shop.example.com")

    def test_web_content_of_an_expired_one_says_it_expired(self):
        """Odoo's address of the attachment leads to the route, which
        answers 410, as it does before the hourly cleanup removes it."""
        self.env.cr.execute(
            "UPDATE ir_attachment SET create_date = %s WHERE id = %s",
            (fields.Datetime.now() - timedelta(hours=2, minutes=1), self.served.id),
        )
        self.authenticate("served-dev", "served-dev-pw")
        response = self.url_open(
            f"/web/content/{self.served.id}?download=true", allow_redirects=False,
        )
        self.assertIn(response.status_code, (301, 302, 303))
        self.assertTrue(response.headers["Location"].endswith(self.served.url))
        self.assertEqual(self._get().status_code, 410)
