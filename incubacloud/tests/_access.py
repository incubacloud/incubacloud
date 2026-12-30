"""What the panel's roles may write, compared with what is declared.

Every module that gives a write permission lists it in its
``tests/_declared_access.py``. The test runs in core and in the modules built
on it, over every module installed, so a permission opened in any of them
without being declared fails wherever the suites run.
"""
import importlib.util

from odoo.modules.module import get_module_path

#: The panel's roles, from the least to the most.
ROLE_GROUPS = (
    "incubacloud.group_cloud_user",
    "incubacloud.group_cloud_consultant",
    "incubacloud.group_cloud_project_manager",
    "incubacloud.group_cloud_developer",
    "incubacloud.group_cloud_manager",
)


def declared_grants(module):
    """Return what *module* declares, or nothing when it declares none.

    Read from its file, not imported as a package: that would load the
    whole suite of the module.

    :param str module: technical name
    :rtype: dict
    """
    path = get_module_path(module, display_warning=False)
    try:
        spec = importlib.util.spec_from_file_location(
            f"_declared_access_{module}", f"{path}/tests/_declared_access.py",
        )
        declared = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(declared)
    except FileNotFoundError:
        return {}
    return declared.GRANTS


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

    def test_a_role_implies_only_roles(self):
        """No role of the panel brings the permissions of a group of Odoo's."""
        roles = self.env["res.groups"].concat(*map(self.env.ref, ROLE_GROUPS))
        for role in roles:
            with self.subTest(role=role.name):
                self.assertLessEqual(role.all_implied_ids, roles)
