"""What the panel's roles may write, call and read, compared with what is declared.

Every module that gives a write permission, has a method that a page, a
view or a client calls, or a field that looks like a secret and is not Odoo's
administrator's alone, lists it in its ``tests/_declared_access.py``. The
tests run in core and in the modules built on it, over every module
installed, so what any of them opens without declaring it fails wherever the
suites run.
"""
import functools
import importlib.util
import inspect
import json
import pathlib
import re

from lxml import etree

from odoo import models
from odoo.exceptions import AccessError
from odoo.modules.module import get_module_path
from odoo.service.model import get_public_method
from odoo.tests import new_test_user

from odoo.addons.incubacloud.models.encrypted_char import EncryptedFieldMixin

from ._direct import make_host

#: The panel's roles, from the least to the most.
ROLE_GROUPS = (
    "incubacloud.group_cloud_user",
    "incubacloud.group_cloud_consultant",
    "incubacloud.group_cloud_project_manager",
    "incubacloud.group_cloud_developer",
    "incubacloud.group_cloud_manager",
)


#: An id no record has: whoever may not call a method learns it before that.
NOBODY = 2 ** 31 - 1

#: ``orm.call("model", "method"``, as the pages write it.
_JS_CALL = re.compile(r"""\.call\(\s*["']([\w.]+)["']\s*,\s*["'](\w+)["']""")


#: What a secret, or a copy that may hold one, is called.
_SECRET_NAME = re.compile(
    r"(^|_)(password|passwd|passphrase|secret|token|key|pat|pem|auth|cred"
    r"|creds|credential|credentials|payload|snapshot|webhook|heartbeat)(_|$)",
)
#: A digest, an identifier or a label of one, which is not the secret.
_NOT_THE_SECRET = re.compile(r"_(hash|fingerprint|id|type|label)$")

#: The group of what no role of the panel reads.
SYSTEM = "base.group_system"


@functools.cache
def _declared_file(module):
    """Return the ``tests/_declared_access.py`` of *module*, or None.

    Read from its file, not imported as a package: that would load the
    whole suite of the module.

    :param str module: technical name
    """
    path = get_module_path(module, display_warning=False)
    try:
        spec = importlib.util.spec_from_file_location(
            f"_declared_access_{module}", f"{path}/tests/_declared_access.py",
        )
        declared = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(declared)
    except FileNotFoundError:
        return None
    return declared


def declared_grants(module):
    """Return the permissions *module* declares, or nothing.

    :param str module: technical name
    :rtype: dict
    """
    return getattr(_declared_file(module), "GRANTS", {})


def product_modules(env):
    """Return the product's modules installed: by their name or their file.

    :rtype: list
    """
    installed = env["ir.module.module"].sudo().search([
        ("state", "in", ("installed", "to upgrade")),
    ]).mapped("name")
    return sorted(
        name for name in installed
        if name.startswith("incubacloud") or _declared_file(name)
    )


def declared_calls(env, modules=None):
    """Return the methods *modules* declare as callable.

    :param list modules: technical names; every one installed when None
    :return: ``{(model, method): (group, why)}``
    :rtype: dict
    """
    return {
        key: value
        for module in modules or product_modules(env)
        for key, value in getattr(_declared_file(module), "CALLABLE", {}).items()
    }


def declared_readable(env):
    """Return who reads the secret-looking fields that are not the system's.

    :return: ``{(model, field): (group, why)}``; the group is ``""`` for
        whoever reads the record
    :rtype: dict
    """
    return {
        key: value
        for module in product_modules(env)
        for key, value in getattr(_declared_file(module), "READABLE", {}).items()
    }


def secret_fields(env):
    """Return the fields of the product's modules that look like a secret.

    Every encrypted one, and those whose name says so.

    :return: ``{(model, field): group}``; the group is ``""`` for a field
        whoever reads the record reads
    :rtype: dict
    """
    modules = set(product_modules(env))
    return {
        (name, field.name): field.groups or ""
        for name, model in env.registry.items()
        if not model._abstract
        for field in model._fields.values()
        if field._module in modules
        and (
            isinstance(field, EncryptedFieldMixin)
            or field.type in ("char", "text", "html", "json", "binary")
            and _SECRET_NAME.search(field.name)
            and not _NOT_THE_SECRET.search(field.name)
        )
    }


def product_methods(env):
    """Return the methods with a public name the product's modules define.

    An override of a method every model has (``create``, ``write``...) is the
    ORM's, under its access rules, and is left out.

    :return: a set of ``(model, method)``
    :rtype: set
    """
    packages = tuple(f"odoo.addons.{module}." for module in product_modules(env))
    return {
        (name, attribute)
        for name, model in env.registry.items()
        for klass in model.mro()
        if (klass.__module__ or "").startswith(packages)
        for attribute, value in vars(klass).items()
        if inspect.isfunction(value)
        and not attribute.startswith("_")
        and not hasattr(models.BaseModel, attribute)
    }


def is_callable(env, model, method):
    """Whether a remote call reaches *method* of *model*, whoever asks.

    :rtype: bool
    """
    try:
        get_public_method(env[model], method)
    except AccessError:
        return False
    return True


def page_calls(module):
    """Return the ``(model, method)`` the scripts of *module* call.

    :param str module: technical name
    :rtype: set
    """
    sources = pathlib.Path(get_module_path(module), "static", "src")
    return {
        call
        for script in sources.rglob("*.js")
        for call in _JS_CALL.findall(script.read_text())
    }


def button_calls(env, module):
    """Return the ``(model, method)`` the buttons of *module*'s views call.

    :param str module: technical name
    :rtype: set
    """
    ids = env["ir.model.data"].sudo().search([
        ("module", "=", module), ("model", "=", "ir.ui.view"),
    ]).mapped("res_id")
    found = set()
    for view in env["ir.ui.view"].sudo().browse(ids).exists():
        if view.model not in env:
            continue
        for button in etree.fromstring(view.arch_db).iter("button"):
            if button.get("type") != "object" or not button.get("name"):
                continue
            model = env[view.model]
            # A list inside a form is another model's; a field that only
            # says where an inherited view goes is not a list.
            for field in reversed(list(button.iterancestors("field"))):
                if not field.get("position"):
                    model = env[model._fields[field.get("name")].comodel_name]
            found.add((model._name, button.get("name")))
    return found


def installed_grants(env):
    """Return the write permissions installed modules give, by module.

    Those of the product's modules, whatever their group, and those any
    module gives to a role of the panel. Without Odoo's administrator, and
    without the ones an administrator added by hand, which belong to no
    module. Several lines of a module for the same model and group add up,
    as Odoo adds them.

    :return: ``{module: {(model, group): operations}}``; the group is ``''``
        for a permission given to everyone
    :rtype: dict
    """
    rows = env["ir.model.access"].sudo().search([
        "|", "|", ("perm_write", "=", True), ("perm_create", "=", True),
        ("perm_unlink", "=", True),
    ])
    names = rows.get_external_id()
    groups = rows.group_id.get_external_id()
    found = {}
    for row in rows:
        module = names[row.id].partition(".")[0]
        group = groups.get(row.group_id.id, "")
        if not module or group == "base.group_system":
            continue
        if not module.startswith("incubacloud") and group not in ROLE_GROUPS:
            continue
        grants = found.setdefault(module, {})
        key = (row.model_id.model, group)
        before = grants.get(key, "")
        grants[key] = "".join(
            letter for letter, given in (
                ("w", row.perm_write), ("c", row.perm_create), ("u", row.perm_unlink),
            ) if given or letter in before
        )
    return found


class DeclaredAccess:
    """The test itself, for a ``TransactionCase`` of each module.

    Tag that class ``post_install``: an upgrade deletes the permissions a
    module no longer gives once every module is loaded, after the
    ``at_install`` tests.
    """

    #: Without it Odoo runs only the methods a class defines itself: none here.
    allow_inherited_tests_method = True
    maxDiff = None

    def test_every_write_permission_is_declared(self):
        """One more or one less than declared fails, with its module."""
        installed = installed_grants(self.env)
        modules = set(installed) | set(self.env["ir.module.module"].sudo().search([
            ("name", "=like", "incubacloud%"), ("state", "in", ("installed", "to upgrade")),
        ]).mapped("name"))
        for module in sorted(modules):
            with self.subTest(module=module):
                declared = declared_grants(module)
                self.assertEqual(
                    installed.get(module, {}),
                    {key: operations for key, (operations, _why) in declared.items()},
                    f"declare it in {module}/tests/_declared_access.py, with why "
                    f"a route writing with sudo after checking the role is not enough",
                )
                self.assertTrue(all(why for _operations, why in declared.values()))

    def test_every_callable_method_is_declared(self):
        """A method nobody declared is reached by no remote call."""
        methods = product_methods(self.env)
        self.assertIn(("cloud.job", "enqueue"), methods, "the scan finds them")
        declared = declared_calls(self.env)
        self.assertEqual(
            {call for call in methods if is_callable(self.env, *call)},
            set(declared),
            "mark it @api.private; or, if a page, a view or a client calls it, "
            "check there who asks and declare it in the CALLABLE of its "
            "module's tests/_declared_access.py",
        )
        self.assertTrue(all(why for _group, why in declared.values()))

    def test_every_secret_says_who_reads_it(self):
        """A field that looks like a secret is the system's, or is declared."""
        fields = secret_fields(self.env)
        self.assertEqual(fields.get(("cloud.host", "password")), SYSTEM)
        declared = declared_readable(self.env)
        self.assertEqual(
            {key: group for key, group in fields.items() if group != SYSTEM},
            {key: group for key, (group, _why) in declared.items()},
            f"give the field groups={SYSTEM!r} and read it with sudo after "
            f"checking the role; or, if it is no secret or a page needs it, "
            f"declare who reads it in the READABLE of its module's "
            f"tests/_declared_access.py",
        )
        self.assertTrue(all(why for _group, why in declared.values()))

    def test_the_pages_and_the_views_call_what_is_callable(self):
        """No script and no button calls a method that is refused."""
        found = set()
        for module in product_modules(self.env):
            calls = page_calls(module) | button_calls(self.env, module)
            for model, method in sorted(calls):
                with self.subTest(module=module, method=f"{model}.{method}"):
                    self.assertTrue(is_callable(self.env, model, method))
            found |= calls
        self.assertIn(("cloud.job", "enqueue"), found, "the scan finds them")

    def test_a_role_implies_only_roles(self):
        """No role of the panel brings the permissions of a group of Odoo's."""
        roles = self.env["res.groups"].concat(*map(self.env.ref, ROLE_GROUPS))
        for role in roles:
            with self.subTest(role=role.name):
                self.assertLessEqual(role.all_implied_ids, roles)


class AskedByEachRole:
    """Remote calls by a portal user, by one with no role and by each role.

    For an ``HttpCase`` of each module, tagged ``post_install`` so that it
    sees every module: through the route the web client uses.
    """

    allow_inherited_tests_method = True

    def _answer(self, model, method, args):
        """Return the JSON-RPC answer of the signed-in user's call."""
        return self.url_open(
            f"/web/dataset/call_kw/{model}/{method}",
            data=json.dumps({
                "jsonrpc": "2.0", "method": "call", "id": 1,
                "params": {
                    "model": model, "method": method, "args": args, "kwargs": {},
                },
            }),
            headers={"Content-Type": "application/json"},
        ).json()

    def _each_role(self):
        """Sign in as a portal user, one with no role and one of each role."""
        outside = {"portal": "base.group_portal", "no_role": "base.group_user"}
        roles = {
            group.rpartition(".")[2]: f"base.group_user,{group}"
            for group in ROLE_GROUPS
        }
        for name, groups in (outside | roles).items():
            user = new_test_user(self.env, f"asks_{name}", groups=groups)
            self.authenticate(user.login, user.login)
            yield user

    def _asked(self):
        """Return the declared methods each role is asked about.

        :rtype: dict
        """
        return declared_calls(self.env)

    def _arguments(self):
        """Return the arguments of the declared methods that need their own.

        :return: ``{(model, method): arguments}``; the rest are called on a
            record that does not exist
        :rtype: dict
        """
        host = make_host(self.env, "asked-by-roles", "198.51.100.77")
        instance = self.env["cloud.instance"].create({
            "name": "asked",
            "host_id": host.id,
            "project_id": self.env["cloud.project"].create({"name": "Asked"}).id,
            "environment": "staging",
        })
        job = self.env["cloud.job"].sudo().create({
            "host_id": host.id, "instance_id": instance.id, "state": "failed",
            "job_type_id": self.env.ref("incubacloud.restart_instance").id,
        })
        return {
            ("cloud.job", "enqueue"): [host.id, instance.id, "restart_instance"],
            ("cloud.job", "cancel_job"): [[job.id]],
            ("cloud.job", "retry_job"): [[job.id]],
            ("cloud.job", "load_jobs"): [job.id],
            ("cloud.job", "load_chunks"): [job.id],
            ("cloud.job", "load_history"): [{}],
            ("cloud.job", "get_host_jobs"): [host.id],
            ("cloud.job", "get_instance_jobs"): [instance.id],
            ("cloud.instance", "verify_restore_upload"): [[instance.id], 0],
            ("cloud.instance", "restore_db"): [[instance.id], {}],
            ("cloud.instance", "restore_from_url"): [
                [instance.id], "https://copies.example.test/a.zip",
            ],
        }

    def test_an_internal_method_is_refused_to_all(self):
        """What is not declared is private, whatever the role."""
        internal = sorted(product_methods(self.env) - set(declared_calls(self.env)))
        self.assertTrue(internal)
        for user in self._each_role():
            for model, method in internal:
                with self.subTest(user=user.login, method=f"{model}.{method}"):
                    # No arguments: one that is not private fails for them,
                    # before it does anything.
                    error = self._answer(model, method, []).get("error", {})
                    self.assertIn(
                        f"Private methods (such as '{model}.{method}')",
                        error.get("data", {}).get("message", ""),
                    )

    def test_a_callable_method_asks_who_calls(self):
        """Each one declared is refused below the group it is declared for."""
        arguments = self._arguments()
        declared = self._asked()
        for user in self._each_role():
            for (model, method), (group, _why) in sorted(declared.items()):
                if not group or user.has_group(group):
                    continue
                with self.subTest(user=user.login, method=f"{model}.{method}"):
                    answer = self._answer(
                        model, method, arguments.get((model, method), [[NOBODY]]),
                    )
                    self.assertEqual(
                        answer.get("error", {}).get("data", {}).get("name"),
                        "odoo.exceptions.AccessError", answer,
                    )

    def test_a_secret_is_read_by_no_one_else(self):
        """Neither read, nor guessed by a filter, an order or a grouping."""
        secrets = secret_fields(self.env)
        for user in self._each_role():
            for (model, field), group in sorted(secrets.items()):
                if not group or user.has_group(group):
                    continue
                for method, args in (
                    ("read", [[NOBODY], [field]]),
                    ("search_read", [[], [field], 0, 1]),
                    ("search_read", [[(field, "!=", False)], ["id"], 0, 1]),
                    ("search_read", [[], ["id"], 0, 1, field]),
                    ("formatted_read_group", [[], [field], ["__count"]]),
                ):
                    with self.subTest(
                        user=user.login, field=f"{model}.{field}", args=args,
                    ):
                        answer = self._answer(model, method, args)
                        self.assertEqual(
                            answer.get("error", {}).get("data", {}).get("name"),
                            "odoo.exceptions.AccessError", answer,
                        )
