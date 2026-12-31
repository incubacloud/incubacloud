"""What the panel hands Ansible arrives as it was typed.

Everything of the inventory and of the extra vars is marked as data in one
place (``ansible_executor.as_data``): a password with braces, quotes, a
``#`` or spaces is that password, and a server's name is that name. And the
user of a server is the name of an account.
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from odoo.exceptions import ValidationError
from odoo.modules.module import get_module_path
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import BaseCase, TransactionCase

from odoo.addons.incubacloud.models import ansible_executor as ansible_executor_module
from odoo.addons.incubacloud.models.ansible_executor import AnsibleExecutor, as_data
from odoo.addons.incubacloud.models.host_probe_executor import HostProbeExecutor
from odoo.addons.incubacloud.tests._direct import make_host
from odoo.addons.incubacloud.tests.test_ansible_executor import (
    _LocalExecutor,
    _RunnerCase,
)
from odoo.addons.incubacloud.tests.test_observability_executors import (
    ObservabilityExecutorCase,
)

#: Texts a person may type, each with something YAML, JSON, a shell or a
#: template reads in its own way.
TYPED = [
    "{{ 6 * 7 }}",
    "a {% b",
    "{# c #}",
    ' "double" \'single\' #hash  two spaces ',
    "[1, 2]",
    '{"a": 1}',
    "yes",
    "42",
    "",
    "two\nlines\n",
    "ñ — €",
    "back\\slash",
]

#: The user of a server stored before its form was checked.
OLD_USER = "CORP\\jane {doe}"


def unmarked(value, path="$"):
    """Return where *value*, as Ansible is handed it, has a text not marked.

    :param value: the inventory or the extra vars, as written for Ansible
    :param str path: where *value* is, for the answer
    :return: the paths of the texts with no mark
    :rtype: list[str]
    """
    if isinstance(value, str):
        return [path]
    if isinstance(value, dict):
        if set(value) == {"__ansible_unsafe"}:
            return []
        return [
            found for key, item in value.items()
            for found in unmarked(item, f"{path}.{key}")
        ]
    if isinstance(value, (list, tuple)):
        return [
            found for index, item in enumerate(value)
            for found in unmarked(item, f"{path}[{index}]")
        ]
    return []


def ansible_executors(base=AnsibleExecutor):
    """Return the Ansible executors of every module loaded, tests' apart.

    :param base: the class whose subclasses are returned
    :rtype: list[type]
    """
    found = []
    for cls in base.__subclasses__():
        if ".tests." not in cls.__module__:
            found.append(cls)
        found.extend(c for c in ansible_executors(cls) if c not in found)
    return found


class TestAsData(BaseCase):
    """The mark, on each kind of value."""

    def test_every_text_is_marked_at_any_depth(self):
        """Texts are marked; numbers, booleans and None stay."""
        value = {"a": "x", "b": [1, "y", {"c": ("z", None, True, 1.5)}]}
        marked = as_data(value)
        self.assertEqual(marked, {
            "a": {"__ansible_unsafe": "x"},
            "b": [1, {"__ansible_unsafe": "y"}, {
                "c": [{"__ansible_unsafe": "z"}, None, True, 1.5],
            }],
        })
        self.assertEqual(unmarked(marked), [])
        self.assertEqual(unmarked(value), ["$.a", "$.b[1]", "$.b[2].c[0]"])

    def test_a_marked_text_stays_as_it_is(self):
        """The labels an executor marks itself are not marked twice."""
        marked = {"__ansible_unsafe": "x"}
        self.assertEqual(as_data({"a": marked}), {"a": marked})

    def test_what_is_not_plain_data_is_refused(self):
        """A record, a set or bytes fail the job, as they did."""
        for value in (b"x", {"a"}, object()):
            with self.subTest(value=value), self.assertRaises(TypeError):
                as_data({"a": [value]})


class TestEveryExecutorHandsData(ObservabilityExecutorCase):
    """Each Ansible executor of core, and of the modules installed with it."""

    def setUp(self):
        """A server with an instance, and texts of every kind in its fields."""
        super().setUp()
        if ansible_executor_module.ansible_runner is None:
            self.skipTest("ansible-runner is not installed")
        project = self.env["cloud.project"].create({"name": "Data"})
        instance = self.env["cloud.instance"].create({
            "name": "data", "project_id": project.id,
            "environment": "production", "host_id": self.host.id,
            "odoo_version": "19.0",
        })
        instance._transition("deploying")
        instance._transition("deployed")
        self.env.flush_all()
        # By SQL: a server stored before its user was checked.
        self.env.cr.execute(
            'UPDATE cloud_host SET "user" = %s, name = %s, '
            "known_hosts_key = %s WHERE id = %s",
            [OLD_USER, TYPED[3], "10.0.0.40 ssh-ed25519 AAAAC3Nz", self.host.id],
        )
        self.host.invalidate_recordset()

    def _handed(self, cls):
        """Return what an executor of *cls* hands Ansible.

        :return: the inventory and the extra vars, as written for Ansible
        :rtype: tuple
        """
        executor = self._make(cls)
        executor._host_record = self.host
        executor._attempt_started = None
        executor.job.payload = {}
        real = ansible_executor_module.ansible_runner
        runner = MagicMock(spec=real)
        runner.run.return_value = MagicMock(
            spec=real.Runner, rc=0, status="successful",
        )
        with (
            patch.object(ansible_executor_module, "ansible_runner", runner),
            tempfile.TemporaryDirectory() as root,
        ):
            executor._build_private_data_dir(root)
            executor._run_playbook(root)
            handed = runner.run.call_args.kwargs
            inventory = json.loads(Path(handed["inventory"]).read_text())
        return inventory, handed["extravars"]

    def test_every_executor_hands_its_values_as_data(self):
        """No text of the inventory nor of the extra vars goes unmarked."""
        executors = ansible_executors()
        self.assertGreaterEqual(len(executors), 8)
        for cls in executors:
            with self.subTest(executor=f"{cls.__module__}.{cls.__name__}"):
                inventory, extra = self._handed(cls)
                self.assertEqual(unmarked(inventory), [])
                self.assertEqual(unmarked(extra), [])
                [hostvars] = inventory["all"]["hosts"].values()
                self.assertEqual(
                    hostvars["ansible_user"], {"__ansible_unsafe": OLD_USER},
                )

    def test_an_executor_that_hands_a_text_itself_is_found(self):
        """The check above sees one that goes round the base's own call."""

        class _OwnRun(HostProbeExecutor):
            """Hands ansible-runner a text of its own."""

            _job_type = None

            def _run_playbook(self, root, semaphore_error=None):
                """Run without the base's marks."""
                ansible_executor_module.ansible_runner.run(
                    inventory=os.path.join(root, "inventory", "hosts.yml"),
                    extravars={"ic_name": self._host_record.name},
                )

        _inventory, extra = self._handed(_OwnRun)
        self.assertEqual(unmarked(extra), ["$.ic_name"])


class TestOneWayToAnsible(TransactionCase):
    """Every playbook runs through the base executor, which marks the data."""

    def test_only_the_base_executor_starts_ansible(self):
        """No other file of these modules runs a playbook by its own means."""
        starts = re.compile(
            r"\bimport ansible_runner\b|\bfrom ansible_runner\b"
            r"|[\"']ansible-playbook\b",
        )
        found = set()
        modules = {
            cls.__module__.split(".")[2] for cls in ansible_executors()
        } | {
            name for name in self.env.registry._init_modules
            if name.startswith("incubacloud")
        }
        for module in modules:
            root = Path(get_module_path(module))
            for path in root.rglob("*.py"):
                rel = path.relative_to(root)
                if "tests" in rel.parts:
                    continue
                if starts.search(path.read_text()):
                    found.add(f"{module}/{rel}")
        self.assertEqual(found, {
            "incubacloud/models/ansible_executor.py",
            "incubacloud/ansible_noshm.py",
        })


#: Writes what it was handed to a file, as each playbook reads it.
TYPED_PLAYBOOK = [{
    "name": "Say what was handed",
    "hosts": "all",
    "gather_facts": False,
    "tasks": [
        {"name": "Write them all", "ansible.builtin.copy": {
            "content": "{{ {'typed': typed, 'inside': inside} | to_json }}",
            "dest": "{{ out }}/all.json", "mode": "0600"}},
        {"name": "Write each", "ansible.builtin.copy": {
            "content": "{{ item }}", "dest": "{{ out }}/{{ ix }}",
            "mode": "0600"},
         "loop": "{{ typed }}", "loop_control": {"index_var": "ix"}},
        {"name": "Export one", "ansible.builtin.set_stats": {
            "aggregate": False,
            "data": {"ic_name": "{{ typed[0] }}", "ic_n": "{{ n }}"}}},
    ],
}]

#: Stands in for sshpass: keeps the password it is given, then runs ssh.
SSHPASS = """\
#!{python}
import os
import sys

if len(sys.argv) > 1:
    with open({password!r}, "wb") as fh:
        fh.write(os.read(int(sys.argv[1][2:]), 4096))
    os.execvp(sys.argv[2], sys.argv[2:])
"""

#: Stands in for ssh: keeps its arguments and connects nowhere.
SSH = """\
#!{python}
import json
import sys

with open({arguments!r}, "w") as fh:
    json.dump(sys.argv[1:], fh)
sys.stderr.write("ssh: connect to host: Connection refused")
sys.exit(255)
"""


class TestTypedValuesArrive(_RunnerCase):
    """The real ansible-core of the panel, on the panel's own server."""

    def test_a_playbook_reads_each_text_as_typed(self):
        """Texts, lists and dicts of the extra vars, and the facts back."""
        out = os.path.join(self.root, "out")
        Path(out).mkdir()
        executor = self._make_executor(_LocalExecutor)
        executor._facts = {}
        executor.get_extra_vars = lambda: {
            "typed": TYPED, "inside": {"a": [TYPED[0]]}, "n": 5, "out": out,
        }
        executor._build_private_data_dir(self.root)
        with open(os.path.join(self.root, "project", "playbooks", "ic_typed.yml"), "w") as fh:
            yaml.safe_dump(TYPED_PLAYBOOK, fh, sort_keys=False)
        executor._playbook = "playbooks/ic_typed.yml"
        outcome = executor._run_playbook(self.root)
        self.assertEqual(outcome, (0, "successful"), self._log(executor))
        self.assertEqual(
            json.loads(Path(out, "all.json").read_text()),
            {"typed": TYPED, "inside": {"a": [TYPED[0]]}},
        )
        self.assertEqual(
            [Path(out, str(i)).read_text() for i in range(len(TYPED))], TYPED,
        )
        self.assertEqual(executor.playbook_facts()["ic_name"], TYPED[0])
        self.assertEqual(int(executor.playbook_facts()["ic_n"]), 5)

    def _login(self, user, password):
        """Run the ping of a password host and return the login ssh was given.

        :return: ssh's arguments and the password handed to sshpass
        :rtype: tuple
        """
        self.host.login_type = "password"
        self.host.user = user
        self.host.password = password
        kept = tempfile.mkdtemp(dir=self.root)
        files = {
            "python": sys.executable,
            "password": os.path.join(kept, "password"),
            "arguments": os.path.join(kept, "arguments"),
        }
        for name, text in (("sshpass", SSHPASS), ("ssh", SSH)):
            path = Path(kept, name)
            path.write_text(text.format(**files))
            path.chmod(0o755)
        root = tempfile.mkdtemp(dir=self.root)
        executor = self._make_executor()
        executor._build_private_data_dir(root)
        with patch.dict(os.environ, {"PATH": f"{kept}:{os.environ['PATH']}"}):
            executor._run_playbook(root)
        self.assertTrue(
            Path(files["arguments"]).exists(), self._log(executor),
        )
        return (
            json.loads(Path(files["arguments"]).read_text()),
            Path(files["password"]).read_text(),
        )

    def test_ssh_is_given_the_user_and_the_password_as_typed(self):
        """Passwords with braces, quotes, a # or spaces, and a plain one."""
        for password in (
            "plain", "42", TYPED[0], TYPED[1], TYPED[3], '{b}"#\' {{ x }} ',
        ):
            with self.subTest(password=password):
                arguments, given = self._login("cloud", password)
                self.assertEqual(given, password + "\n")
                self.assertIn('User="cloud"', arguments)
                self.assertIn("Port=2222", arguments)
                self.assertIn("10.0.0.9", arguments)
                self.assertIn("StrictHostKeyChecking=yes", arguments)
        # A server stored before its user was checked keeps it as it is.
        arguments, _given = self._login(OLD_USER, "plain")
        self.assertIn(f'User="{OLD_USER}"', arguments)


class TestServerUserName(TransactionCase):
    """The user of a server is the name of an account."""

    REFUSED = (
        "two words", "-first", "a{b}", 'a"b', "a;b", "a/b", "a:b",
        "a@b", "ñu", "a\nb", "a\n", " root", "a" * 33,
    )

    def test_names_of_accounts_are_taken(self):
        """Those the cloud images and the distributions use, and longer ones."""
        host = make_host(self.env, "names", "192.0.2.61")
        for name in (
            "root", "ubuntu", "ec2-user", "azureuser", "john.doe", "Admin_1",
            "_svc", "1st", "a" * 32,
        ):
            with self.subTest(name=name):
                host.write({"user": name})
                self.assertEqual(host.user, name)

    def test_other_texts_are_refused(self):
        """On a new server and on one that changes its user."""
        host = make_host(self.env, "names", "192.0.2.61")
        for name in self.REFUSED:
            with self.subTest(name=name, op="write"), \
                    self.assertRaises(ValidationError):
                host.write({"user": name})
            with self.subTest(name=name, op="create"), \
                    self.assertRaises(ValidationError):
                make_host(self.env, "other", "192.0.2.62", user=name)
        self.assertEqual(host.user, "root")

    def test_a_server_stored_with_another_name_is_still_saved(self):
        """Its other fields change, its user sent back unchanged included."""
        host = make_host(self.env, "names", "192.0.2.61")
        self.env.flush_all()
        self.env.cr.execute(
            'UPDATE cloud_host SET "user" = %s WHERE id = %s',
            [OLD_USER, host.id],
        )
        host.invalidate_recordset()
        host.write({"description": "kept", "port": 2222})
        host.write({"user": OLD_USER, "port": 2223})
        self.assertEqual((host.user, host.port), (OLD_USER, 2223))
        with self.assertRaises(ValidationError):
            host.write({"user": "CORP\\john doe"})
        host.write({"user": "jane"})
        self.assertEqual(host.user, "jane")


@tagged("post_install", "-at_install")
class TestServerUserRoutes(HttpCase):
    """The same through the panel's pages, as its Administrator."""

    def setUp(self):
        """Sign in as an Administrator of the panel."""
        super().setUp()
        manager = new_test_user(
            self.env, login="user_name_manager",
            groups="base.group_user,incubacloud.group_cloud_manager",
        )
        self.assertFalse(manager.has_group("base.group_system"))
        self.authenticate(manager.login, manager.login)

    def _post(self, route, **params):
        """Return the JSON-RPC answer of *route* to the signed-in user."""
        answer = self.url_open(
            route,
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1, "params": params,
            }),
            headers={"Content-Type": "application/json"},
        ).json()
        self.env.invalidate_all()
        return answer

    def _new_host(self, user):
        """Add a server with *user* from its form.

        :return: the route's answer
        :rtype: dict
        """
        key = self._post("/cloud/generate_host_key")["result"]["sealed_key"]
        return self._post("/cloud/create_host", vals={
            "name": "user-name", "ip_address": "192.0.2.63", "port": 22,
            "user": user, "login_type": "ssh_key", "generated_key": key,
            "wildcard_domain": "user-name.example.com",
        })

    def test_the_form_adds_and_saves_a_server(self):
        """A name of an account is taken, another text refused, both ways."""
        refused = self._new_host("two {words}")
        self.assertIn(
            "is not a valid user name", refused["error"]["data"]["message"],
        )
        self.assertFalse(
            self.env["cloud.host"].search([("name", "=", "user-name")]),
        )
        host = self.env["cloud.host"].browse(
            self._new_host("ubuntu")["result"]["id"],
        )
        self.assertEqual(host.user, "ubuntu")
        refused = self._post(
            "/cloud/save_host", host_id=host.id, vals={"user": "two {words}"},
        )
        self.assertIn(
            "is not a valid user name", refused["error"]["data"]["message"],
        )
        saved = self._post(
            "/cloud/save_host", host_id=host.id,
            vals={"user": "ubuntu", "description": "saved"},
        )
        self.assertEqual(saved["result"], {"ok": True})
        self.assertEqual((host.user, host.description), ("ubuntu", "saved"))

    def test_the_form_saves_a_server_stored_with_another_address(self):
        """Its address, sent back as it was, does not keep it from being saved."""
        host = self.env["cloud.host"].browse(
            self._new_host("ubuntu")["result"]["id"],
        )
        self.env.cr.execute(
            "UPDATE cloud_host SET ip_address = %s WHERE id = %s",
            ["fe80::1%eth0", host.id],
        )
        self.env.invalidate_all()
        saved = self._post(
            "/cloud/save_host", host_id=host.id,
            vals={"ip_address": "fe80::1%eth0", "description": "saved"},
        )
        self.assertEqual(saved.get("result"), {"ok": True}, saved)
        self.assertEqual(host.description, "saved")
        refused = self._post(
            "/cloud/save_host", host_id=host.id,
            vals={"ip_address": "fe80::2%eth0"},
        )
        self.assertIn(
            "is not an IP address or a host name",
            refused["error"]["data"]["message"],
        )
