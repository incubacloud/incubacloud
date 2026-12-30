"""A file by its address, role by role.

``/web/content`` and ``/web/image`` hand out an attachment as Odoo
decides: to whoever reads the record it is attached to, to everyone when
it is public, and to whoever holds its token. The file of a job that
hands out a backup or an export passes the panel's check besides
(``ir_binary.py``), its token included.
"""
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import HttpCase
from odoo.tools.misc import limited_field_access_token

#: The groups of each kind of visitor; None is one without a session.
ROLES = {
    "anonymous": None,
    "portal": "base.group_portal",
    "internal": "base.group_user",
    "stakeholder": "base.group_user,incubacloud.group_cloud_user",
    "consultant": "base.group_user,incubacloud.group_cloud_consultant",
    "pm": "base.group_user,incubacloud.group_cloud_project_manager",
    "developer": "base.group_user,incubacloud.group_cloud_developer",
    "manager": "base.group_user,incubacloud.group_cloud_manager",
}
#: Those with an internal user, and those who read a job's files.
INTERNAL = set(ROLES) - {"anonymous", "portal"}
TECHNICAL = {"developer", "manager"}
#: The files the rules and a job not done leave out, for each internal role.
LEFT_OUT = {
    role: {"failed backup"} if role in TECHNICAL | {"internal"}
    else {"backup", "failed backup", "job"}
    for role in INTERNAL
}
#: Who is handed each file of :meth:`TestAFileByItsAddress._files`.
SERVED = {
    "backup": TECHNICAL,
    "failed backup": set(),
    "job": TECHNICAL,
    "project": TECHNICAL | {"pm"},
    "partner": INTERNAL,
    "parameter": set(),
    "someone's": set(),
    "own": INTERNAL,
    "public": set(ROLES),
}
CONTENT = b"the file's bytes"


@tagged("post_install", "-at_install")
class TestAFileByItsAddress(HttpCase):
    """Files of several records, asked for by each kind of visitor."""

    def setUp(self):
        """A project no visitor is a member of, with an instance."""
        super().setUp()
        host = self.env["cloud.host"].create({
            "name": "file-address", "ip_address": "10.0.0.89",
            "user": "ubuntu", "wildcard_domain": "file-address.example.com",
        })
        self.project = self.env["cloud.project"].create({"name": "File address"})
        self.instance = self.env["cloud.instance"].create({
            "name": "file-address-staging", "project_id": self.project.id,
            "environment": "staging", "host_id": host.id, "state": "deployed",
        })

    def _file(self, record=None, **vals):
        """Return a new attachment of *record*, or of none.

        :rtype: ir.attachment
        """
        if record:
            vals.update(res_model=record._name, res_id=record.id)
        return self.env["ir.attachment"].sudo().create(
            {"name": "file.bin", "raw": CONTENT} | vals,
        )

    def _job(self, code, state="done"):
        """Return a new job of type *code* of the instance.

        :rtype: cloud.job
        """
        return self.env["cloud.job"].sudo().create({
            "name": code, "host_id": self.instance.host_id.id,
            "instance_id": self.instance.id, "state": state,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
        })

    def _files(self, user):
        """Return a file of each kind, by the names of :data:`SERVED`.

        :param user: the visitor, whose own file is one of them
        :rtype: dict
        """
        parameter = self.env["ir.config_parameter"].sudo().search([], limit=1)
        partner = self.env["res.partner"].create({"name": "File address"})
        files = {
            "backup": self._file(self._job("backup_create")),
            "failed backup": self._file(self._job("backup_create", "failed")),
            "job": self._file(self._job("rebuild_instance")),
            "project": self._file(self.project),
            "partner": self._file(partner),
            "parameter": self._file(parameter),
            "someone's": self._file(),
            "public": self._file(self.project, public=True),
        }
        if user and user._is_internal():
            files["own"] = self.env["ir.attachment"].with_user(user).sudo().create({
                "name": "own.bin", "raw": CONTENT,
            })
        return files

    def _sign_in(self, role):
        """Sign in as a new user of *role*; nobody for ``anonymous``.

        :return: the user, or None
        """
        if not ROLES[role]:
            return None
        login = f"file-address-{role}"
        user = new_test_user(self.env, login=login, groups=ROLES[role])
        self.authenticate(login, login)
        return user

    def _served(self, address):
        """Whether *address* answers the file's bytes."""
        self.env.flush_all()
        self.env.invalidate_all()
        return self.url_open(address).content == CONTENT

    def _check_role(self, role):
        """Ask as *role* for every file by each address, twice."""
        files = self._files(self._sign_in(role))
        expected = {name: role in SERVED[name] for name in files}
        for address in (
            "/web/content/{}",
            "/web/content/{}?download=true",
            "/web/content/ir.attachment/{}/datas",
            "/web/image/{}",
            "/web/image/{}?download=true",
            "/web/image/ir.attachment/{}/raw",
        ):
            for again in (False, True):
                with self.subTest(address=address, again=again):
                    self.assertEqual({
                        name: self._served(address.format(file.id))
                        for name, file in files.items()
                    }, expected)
        refused = files["parameter"].id
        self.assertEqual(self.url_open(f"/web/content/{refused}").status_code, 404)

    def test_without_a_session(self):
        self._check_role("anonymous")

    def test_portal(self):
        self._check_role("portal")

    def test_an_internal_user_without_a_role(self):
        self._check_role("internal")

    def test_stakeholder(self):
        self._check_role("stakeholder")

    def test_consultant(self):
        self._check_role("consultant")

    def test_project_manager(self):
        self._check_role("pm")

    def test_developer(self):
        self._check_role("developer")

    def test_administrator(self):
        self._check_role("manager")

    def _signed(self, file):
        """Return the addresses of *file* that carry a token of its own."""
        (token,) = file.generate_access_token()
        limited = limited_field_access_token(file, "raw")
        return [
            f"/web/content/{file.id}?access_token={token}",
            f"/web/image/{file.id}?access_token={token}",
            f"/web/content/{file.id}?access_token={limited}",
        ]

    def test_a_token_opens_its_file(self):
        """To anyone, and only with that token."""
        for role in ("anonymous", "portal", "internal"):
            self._sign_in(role)
            file, other = self._file(self.project), self._file(self.project)
            (another,) = other.generate_access_token()
            with self.subTest(role=role):
                self.assertEqual(
                    [self._served(address) for address in self._signed(file)],
                    [True, True, True],
                )
                self.assertFalse(
                    self._served(f"/web/content/{file.id}?access_token={another}"),
                )

    def test_a_backup_s_token_passes_the_panel_s_check(self):
        """It opens the file to who may download it, and to nobody else."""
        for role in ("anonymous", "portal", "internal", "stakeholder", "developer"):
            self._sign_in(role)
            file = self._file(self._job("backup_create"))
            with self.subTest(role=role):
                self.assertEqual(
                    {self._served(address) for address in self._signed(file)},
                    {role in TECHNICAL},
                )

    def test_the_search_leaves_the_cache_as_odoo_does(self):
        """Of a file that is no backup, only what Odoo's own search reads."""
        user = new_test_user(
            self.env, login="file-address-cache", groups="base.group_user",
        )
        files = self._files(user)
        for name in ("job", "project", "partner", "parameter", "someone's", "own"):
            file = files[name]
            self.env.flush_all()
            self.env.invalidate_all()
            self.env["ir.binary"].with_user(user)._find_record(res_id=file.id)
            with self.subTest(file=name):
                self.assertLessEqual(self._cached(file), {"public"})

    def _cached(self, file):
        """Return the names of the stored fields of *file* in the cache.

        :rtype: set
        """
        return {
            field.name for field in file._fields.values()
            if field.store and field.name != "id"
            and self.env.cache.contains(file, field)
        }

    def test_the_read_check_leaves_the_cache_as_it_was(self):
        """And a file is then read by whoever is handed it by its address."""
        for role in sorted(INTERNAL):
            user = new_test_user(
                self.env, login=f"file-check-{role}", groups=ROLES[role],
            )
            for name, file in self._files(user).items():
                self.env.flush_all()
                self.env.invalidate_all()
                mine = file.with_user(user)
                with self.subTest(role=role, file=name):
                    self.assertEqual(
                        mine.has_access("read"), name not in LEFT_OUT[role],
                    )
                    self.assertEqual(self._cached(file), set())
                    if role in SERVED[name]:
                        self.assertEqual(mine.raw, CONTENT)
                    else:
                        with self.assertRaises(AccessError):
                            mine.raw  # noqa: B018

    def test_the_read_check_of_several_files_leaves_out_the_same(self):
        """Those of the rules and of the jobs not done, asked all at once."""
        for role in sorted(INTERNAL):
            user = new_test_user(
                self.env, login=f"file-several-{role}", groups=ROLES[role],
            )
            files = self._files(user)
            several = self.env["ir.attachment"].union(*files.values())
            self.env.flush_all()
            self.env.invalidate_all()
            allowed = several.with_user(user)._filtered_access("read")
            with self.subTest(role=role):
                self.assertEqual(
                    {name for name, file in files.items() if file not in allowed},
                    LEFT_OUT[role],
                )

    def test_the_read_check_keeps_what_was_read_or_written(self):
        """A value already in the cache, one not yet stored included."""
        user = new_test_user(
            self.env, login="file-check-kept", groups=ROLES["stakeholder"],
        )
        file = self._files(user)["own"].with_user(user)
        self.env.flush_all()
        self.env.invalidate_all()
        partner = user.partner_id
        file.sudo().write({"res_model": partner._name, "res_id": partner.id})
        before = self._cached(file)
        self.assertIn("res_model", before)
        self.assertTrue(file.has_access("read"))
        self.assertLessEqual(before, self._cached(file))
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual((file.res_model, file.res_id), (partner._name, partner.id))
