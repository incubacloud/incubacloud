"""Whether a server can be hardened, asked before its preparation.

The dialog that prepares a server (hardening, then Full Setup) turns its
"Harden the server" box off, with the reason, on a system the recipe
does not admit or a login without root or passwordless sudo. The
recipe's own preflight asks the same, and these tests pin that both
read the same list and judge alike, and what the panel says when the
server cannot be asked.

The server is stood in for at ``CloudHost.get_transport``, with a
``MagicMock(spec=SSHTransport)`` answering what each test says.
"""
import contextlib
import os
import subprocess
from unittest.mock import MagicMock, patch

from odoo.tests.common import TransactionCase
from odoo.tools import file_open

from odoo.addons.incubacloud.models import _hardening_support as support
from odoo.addons.incubacloud.models.cloud_host import CloudHost, HostKeyChanged
from odoo.addons.incubacloud.models.transport import CommandResult, SSHTransport

_PLAYBOOK = "incubacloud/ansible/playbooks/host_hardening.yml"


def _probe_output(system="", version="", name="", priv="root"):
    """Return what the probe command prints for such a server."""
    return f"id={system}\nversion={version}\nname={name}\npriv={priv}"


class TestAdmittedSystems(TransactionCase):
    """The systems admitted are the playbook's, read from it."""

    def test_the_list_is_the_playbooks(self):
        with file_open(_PLAYBOOK) as f:
            ubuntu, debian = support.admitted_systems(f.read())
        self.assertEqual(ubuntu, ("22.04", "24.04", "26.04"))
        self.assertEqual(debian, 12)

    def test_each_system_is_judged_as_the_preflight_does(self):
        ubuntu, debian = ("22.04", "24.04", "26.04"), 12
        cases = [
            (("ubuntu", "24.04"), True),
            (("ubuntu", "26.04"), True),
            (("ubuntu", "25.10"), False),
            (("ubuntu", "20.04"), False),
            (("debian", "12"), True),
            (("debian", "13"), True),
            (("debian", "11"), False),
            # Testing and sid name no version.
            (("debian", ""), False),
            (("linuxmint", "22"), False),
            (("", ""), False),
        ]
        for (system, version), admitted in cases:
            with self.subTest(system=system, version=version):
                said = support.parse_probe(_probe_output(system, version))
                self.assertEqual(
                    support.system_admitted(said, ubuntu, debian), admitted,
                )

    def test_the_command_runs_in_a_real_shell_and_is_read_back(self):
        """The probe, run by ``sh`` as the server runs it, prints what
        :func:`parse_probe` reads: this machine's own system and login."""
        out = subprocess.run(
            ["sh", "-c", support.PROBE_COMMAND],
            capture_output=True, text=True, timeout=20, check=True,
        ).stdout
        said = support.parse_probe(out)
        release = {}
        with contextlib.suppress(OSError), open("/etc/os-release") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep:
                    release[key] = value.strip('"')
        self.assertEqual(said["id"], release.get("ID", ""))
        self.assertEqual(said["version"], release.get("VERSION_ID", ""))
        self.assertEqual(said["name"], release.get("PRETTY_NAME", ""))
        if os.geteuid() == 0:
            self.assertEqual(said["priv"], "root")
        else:
            self.assertIn(said["priv"], ("sudo", "none"))

    def test_the_output_is_read_line_by_line(self):
        said = support.parse_probe(
            "id=debian\nversion=13\nname=Debian GNU/Linux 13 (trixie)\n"
            "priv=sudo\nnoise without a sign"
        )
        self.assertEqual(said, {
            "id": "debian",
            "version": "13",
            "name": "Debian GNU/Linux 13 (trixie)",
            "priv": "sudo",
        })


class TestHardeningSupport(TransactionCase):
    """``cloud.host._hardening_support``: the server asked, and its answer."""

    def setUp(self):
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "support-host",
            "ip_address": "198.51.100.40",
            "user": "admin",
            "wildcard_domain": "support.test",
        })

    @contextlib.contextmanager
    def _server(self, stdout="", error=None):
        """Stand in for the server: it prints *stdout*, or fails with *error*.

        :return: the transport, to read what it was asked
        """
        transport = MagicMock(spec=SSHTransport)

        async def _run(command, timeout=None):
            """Answer the probe, or fail as the connection would."""
            if error is not None:
                raise error
            return CommandResult(stdout=stdout, exit_status=0)

        transport.run.side_effect = _run

        @contextlib.asynccontextmanager
        async def _connect(_host):
            yield transport

        with patch.object(
            CloudHost, "get_transport", autospec=True, side_effect=_connect,
        ):
            yield transport

    def test_a_supported_system_with_sudo_is_supported(self):
        output = _probe_output("ubuntu", "24.04", "Ubuntu 24.04.3 LTS", "sudo")
        with self._server(output) as transport:
            answer = self.host._hardening_support()
        self.assertEqual(answer, {
            "state": "supported", "system": "Ubuntu 24.04.3 LTS", "reason": "",
        })
        transport.run.assert_called_once()
        self.assertEqual(
            transport.run.call_args.args[0], support.PROBE_COMMAND,
        )

    def test_another_system_is_refused_with_its_name(self):
        output = _probe_output("almalinux", "9.4", "AlmaLinux 9.4", "root")
        with self._server(output):
            answer = self.host._hardening_support()
        self.assertEqual(answer["state"], "unsupported")
        self.assertEqual(answer["system"], "AlmaLinux 9.4")
        self.assertIn("AlmaLinux 9.4", answer["reason"])
        self.assertIn("Ubuntu 22.04/24.04/26.04", answer["reason"])
        self.assertIn("Debian 12", answer["reason"])

    def test_a_login_without_root_or_sudo_is_refused(self):
        output = _probe_output("debian", "13", "Debian GNU/Linux 13", "none")
        with self._server(output):
            answer = self.host._hardening_support()
        self.assertEqual(answer["state"], "unsupported")
        self.assertIn("passwordless sudo", answer["reason"])
        self.assertIn("(admin)", answer["reason"])

    def test_a_server_that_cannot_be_asked_is_unknown(self):
        with self._server(error=OSError("Connection refused")):
            answer = self.host._hardening_support()
        self.assertEqual(answer["state"], "unknown")
        self.assertIn("Connection refused", answer["reason"])

    def test_a_server_presenting_another_key_is_said_so(self):
        """The probe's connection refused for another key than the trusted
        one, which it revokes (``get_transport``): the dialog goes back to
        the trust step, which ``key_refused`` tells the route."""
        with self._server(error=HostKeyChanged("another key")):
            answer = self.host._hardening_support()
        self.assertEqual(
            answer, {"state": "key_refused", "system": "", "reason": ""},
        )
