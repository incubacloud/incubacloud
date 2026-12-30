"""A server the panel signs in to with a password is never hardened.

The recipe turns password logins off in sshd for every account: the panel
was left without a way into a server whose key it does not have, and
nobody else had one either (review of 30-dec-2026). Refused before
anything is queued, by whatever queues one, and again as the job starts.
"""
from unittest.mock import MagicMock, patch

from odoo import http
from odoo.exceptions import UserError
from odoo.http import Request
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.incubacloud.controllers import data_load
from odoo.addons.incubacloud.controllers._data_load import _routes_crud
from odoo.addons.incubacloud.models.abstract_executor import AbstractExecutor, JobRefused
from odoo.addons.incubacloud.models.cloud_host import CloudHost
from odoo.addons.incubacloud.models.cloud_job import CloudJob
from odoo.addons.incubacloud.models.host_hardening_executor import (
    HostHardeningExecutor,
)

_REFUSED = "turns password logins off"


@tagged("post_install", "-at_install")
class TestHardeningNeedsAKey(TransactionCase):

    def setUp(self):
        """A server with a password, another with a key, both reachable."""
        super().setUp()
        self.by_password = self._host("hnk-password", "198.51.100.71", "password")
        self.by_key = self._host("hnk-key", "198.51.100.72", "ssh_key")

    def _host(self, name, ip, login):
        """Create a server signed in to with *login*."""
        return self.env["cloud.host"].create({
            "name": name, "ip_address": ip, "user": "root",
            "login_type": login, "password": "s3cret-pass",
            "wildcard_domain": f"{name}.example.com",
        })

    def _jobs(self, host):
        """Return the codes of *host*'s jobs, oldest first."""
        return self.env["cloud.job"].sudo().search(
            [("host_id", "=", host.id)], order="id",
        ).mapped("job_type_id.code")

    def _route(self, method, **kwargs):
        """Call the panel's route *method* on this test's cursor."""
        request = MagicMock(spec=Request)
        request.env = self.env
        with (
            patch.object(data_load, "request", request),
            patch.object(_routes_crud, "request", request),
            # What the controller's own ``env`` reads.
            patch.object(http, "request", request),
            patch.object(
                _routes_crud, "client_ip", autospec=True, return_value="",
            ),
        ):
            return getattr(data_load.CloudDataLoadController(), method)(**kwargs)

    def test_the_queue_refuses_it(self):
        with self.assertRaisesRegex(UserError, _REFUSED):
            self.env["cloud.job"].enqueue(
                self.by_password.id, False, "host_hardening",
            )
        self.assertEqual(self._jobs(self.by_password), [])

    def test_a_chain_with_it_queues_nothing(self):
        """The server's preparation, and what a module queues by itself."""
        for codes in (
            ("host_hardening", "full_setup"), ("full_setup", "host_hardening"),
        ):
            with self.subTest(codes=codes), \
                    self.assertRaisesRegex(UserError, _REFUSED), \
                    self.env.cr.savepoint():
                self.env["cloud.job"].enqueue_chain([
                    {
                        "host_id": self.by_password.id, "instance_id": False,
                        "job_type_code": code,
                    }
                    for code in codes
                ])
        self.assertEqual(self._jobs(self.by_password), [])

    def test_its_retry_is_refused(self):
        job = self.env["cloud.job"].sudo().create({
            "name": "host_hardening", "host_id": self.by_password.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "host_hardening")], limit=1,
            ).id,
            "state": "failed",
        })
        with self.assertRaisesRegex(UserError, _REFUSED):
            job.retry_job()

    def test_the_dialog_s_route_refuses_it_saying_what_to_do(self):
        for chained in (False, True):
            with self.subTest(chained=chained):
                answer = self._route(
                    "cloud_apply_host_hardening",
                    host_id=self.by_password.id, chain_full_setup=chained,
                )
                self.assertFalse(answer["ok"])
                self.assertIn(_REFUSED, answer["error"])
                self.assertIn("Login type", answer["error"])
        self.assertEqual(self._jobs(self.by_password), [])

    def test_the_preflight_says_so_without_asking_the_server(self):
        """To the dialog, whose box it turns off, and to the agents, that
        do not ask the server."""
        self.by_password.sudo().known_hosts_key = (
            "198.51.100.71 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGFrZQ=="
        )
        for check_system in (False, True):
            with self.subTest(check_system=check_system), patch.object(
                CloudHost, "get_transport", autospec=True,
            ) as connect:
                answer = self._route(
                    "cloud_preflight_host_hardening",
                    host_id=self.by_password.id, check_system=check_system,
                )
                support = answer["hardening_support"]
                self.assertEqual(support["state"], "unsupported")
                self.assertIn(_REFUSED, support["reason"])
                connect.assert_not_called()

    def test_a_job_queued_before_does_not_touch_the_server(self):
        """The login may change to a password once the job is queued."""
        executor = object.__new__(HostHardeningExecutor)
        executor.job = MagicMock(spec=CloudJob)
        executor.job.host_id = self.by_password
        with patch.object(
            HostHardeningExecutor, "_write_system_direct", autospec=True,
        ) as said, patch.object(
            AbstractExecutor, "pre_run_checks", autospec=True,
        ) as others:
            with self.assertRaisesRegex(JobRefused, _REFUSED):
                executor.pre_run_checks()
            said.assert_called_once()
            others.assert_not_called()
            executor.job.host_id = self.by_key
            executor.pre_run_checks()
            others.assert_called_once()

    def test_a_server_with_a_key_is_hardened_as_before(self):
        answer = self._route(
            "cloud_preflight_host_hardening", host_id=self.by_key.id,
        )
        self.assertNotIn("hardening_support", answer)
        answer = self._route(
            "cloud_apply_host_hardening",
            host_id=self.by_key.id, chain_full_setup=True,
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self._jobs(self.by_key), ["host_hardening", "full_setup"])

    def test_full_setup_alone_still_runs_with_a_password(self):
        self.env["cloud.job"].enqueue(self.by_password.id, False, "full_setup")
        self.assertEqual(self._jobs(self.by_password), ["full_setup"])
