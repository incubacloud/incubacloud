"""The backup container keeps its name whatever the instance's domains.

duplicity records the container's host name in every copy, and the doodba
template named it after the first domain without a redirect: a new main
domain broke the chain (job 300, 8-dec-2026). The override now sets
``cloud.instance.backup_hostname``, written once: the 1.0.249 update keeps
on each instance the name the template rendered for it, a new instance is
given ``backup.<doodba project name>`` at its first build.
"""
import importlib.util
import subprocess
import tempfile
from pathlib import Path

import asyncssh
import yaml

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.tools.misc import file_path

from odoo.addons.incubacloud.models._backup_hostname import (
    cap_hostname,
    template_backup_hostname,
)
from odoo.addons.incubacloud.models import _config_snapshot_diff as _snapshot_diff
from odoo.addons.incubacloud.models import ssh_host_keys
from odoo.addons.incubacloud.models.deploy_instance_executor import (
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

from ._template import pin_template

#: 95 characters: the deploy cuts it to its first two labels.
_LONG = (
    "averyveryverylongsubdomainname-for-testing"
    ".department-of-something.example-company.co.uk"
)


def _load_migration():
    """Load the 1.0.249 post-migrate module.

    :return: the module
    """
    spec = importlib.util.spec_from_file_location(
        "post_migrate_1_0_249",
        file_path("incubacloud/migrations/1.0.249/post-migrate.py"),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _HostnameCase(TransactionCase):

    def setUp(self):
        super().setUp()
        pin_template(self.env, "v10.0.8")
        self.env["ir.config_parameter"].sudo().set_param(
            "incubacloud.backup_backend_id", "0",
        )
        self.project = self.env["cloud.project"].create({
            "name": "Hostname Proj", "remote_folder": "hbproj",
        })
        self.host = self.env["cloud.host"].create({
            "name": "hb-host", "ip_address": "192.0.2.149", "user": "ubuntu",
            "wildcard_domain": "hb149.example.com",
        })
        self.other_host = self.env["cloud.host"].create({
            "name": "hb-host-2", "ip_address": "192.0.2.150", "user": "ubuntu",
            "wildcard_domain": "hb150.example.com",
        })
        self.backend = self.env["cloud.backup.backend"].create({
            "name": "hb-s3", "backend_type": "s3", "s3_bucket": "hb-bucket",
        })
        self.instance = self._instance("hbinst")

    def _instance(self, name, domains=(), environment="production", **vals):
        """Create an instance with *domains*, ``(hostname, redirect_to)`` pairs.

        A production in a project of its own, folder ``<name>p`` (one
        production per project), unless it is the first; a staging in the
        first project. Only *domains*: the one the host's wildcard gives a
        new instance is removed.
        """
        project = self.project
        if environment == "production" and hasattr(self, "instance"):
            project = self.env["cloud.project"].create({
                "name": f"Hostname {name}", "remote_folder": f"{name}p",
            })
        inst = self.env["cloud.instance"].create({
            "name": name,
            "project_id": project.id,
            "environment": environment,
            "host_id": self.host.id,
            "backup_backend_id": self.backend.id,
        } | vals)
        inst.domain_ids.unlink()
        for seq, (hostname, redirect) in enumerate(domains, start=1):
            self.env["cloud.instance.domain"].create({
                "instance_id": inst.id, "hostname": hostname,
                "redirect_to": redirect or False, "sequence": seq,
            })
        return inst

    def _build(self, inst):
        """Record a last build of *inst* with its domains now, as the snapshot keeps it."""
        inst.sudo().write({
            "applied_config_snapshot": _snapshot_diff.normalize({"answers": {
                "backup_dst": inst.instance_backup_dst or "",
                "project_name": inst.doodba_project_name,
                "domains_prod": inst._copier_domain_entries(cert_resolver=False),
                "domains_test": [],
            }}),
        })

    def _clear(self, *instances):
        """Empty the instances' backup host names, as before 1.0.249."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance SET backup_hostname = NULL WHERE id IN %s",
            (tuple(inst.id for inst in instances),),
        )
        self.env.invalidate_all()

    def _override_hostname(self, executor_cls=DeployInstanceExecutor,
                           code="deploy_instance", inst=None):
        """Return the backup service's ``hostname`` in a build's override."""
        inst = inst or self.instance
        job = self.env["cloud.job"].create({
            "name": f"hb {code}", "host_id": inst.host_id.id,
            "instance_id": inst.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", code)], limit=1,
            ).id,
        })
        executor = executor_cls(job, inst.host_id)
        executor._host_cpus = 0
        data = yaml.safe_load(executor._resource_override_content())
        return data["services"]["backup"].get("hostname")


class TestTheOverrideSetsTheName(_HostnameCase):

    def test_a_new_instance_is_given_its_project_name_at_its_first_build(self):
        self.assertFalse(self.instance.backup_hostname)
        self.assertEqual(self._override_hostname(), "backup.hbproj-hbinst")
        self.assertEqual(self.instance.backup_hostname, "backup.hbproj-hbinst")

    def test_new_domains_do_not_change_it(self):
        self.assertEqual(self._override_hostname(), "backup.hbproj-hbinst")
        self.env["cloud.instance.domain"].create({
            "instance_id": self.instance.id, "hostname": "shop.example.org",
            "sequence": 1,
        })
        self.assertEqual(self._override_hostname(), "backup.hbproj-hbinst")
        self.instance.domain_ids.write({"hostname": "store.example.org"})
        self.assertEqual(self._override_hostname(), "backup.hbproj-hbinst")

    def test_the_kept_name_wins_over_the_template_in_every_build(self):
        inst = self._instance("hbkept", [("www.kept.example", None)])
        self._clear(inst)
        self.env.cr.execute(
            "UPDATE cloud_instance SET backup_hostname = %s WHERE id = %s",
            ("backup.old.kept.example", inst.id),
        )
        self.env.invalidate_all()
        for cls, code in (
            (DeployInstanceExecutor, "deploy_instance"),
            (RebuildInstanceExecutor, "rebuild_instance"),
        ):
            with self.subTest(code=code):
                self.assertEqual(
                    self._override_hostname(cls, code, inst),
                    "backup.old.kept.example",
                )

    def test_reordering_the_domains_or_moving_the_server_keeps_it(self):
        inst = self._instance(
            "hbmoves", [("a.moves.example", None), ("b.moves.example", None)],
        )
        first = self._override_hostname(inst=inst)
        inst.domain_ids.sorted("sequence")[0].sequence = 99
        inst.host_id = self.other_host
        self.assertEqual(self._override_hostname(inst=inst), first)

    def test_a_move_s_destination_is_built_with_the_same_name(self):
        """The deploy on the destination host renders the kept name."""
        inst = self._instance("hbmove", [("www.move.example", None)])
        before = self._override_hostname(inst=inst)
        inst.write({
            "move_origin_host_id": self.host.id,
            "move_target_host_id": self.other_host.id,
        })
        job = self.env["cloud.job"].create({
            "name": "hb move deploy", "host_id": self.other_host.id,
            "instance_id": inst.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "deploy_instance")], limit=1,
            ).id,
        })
        executor = DeployInstanceExecutor(job, self.other_host)
        executor._host_cpus = 0
        data = yaml.safe_load(executor._resource_override_content())
        self.assertEqual(data["services"]["backup"]["hostname"], before)

    def test_sftp_gets_it_as_s3_does(self):
        sftp = self.env["cloud.backup.backend"].create({
            "name": "hb-sftp", "backend_type": "sftp",
            "sftp_host": "backup.example.com", "sftp_port": 23,
            "sftp_user": "u1", "sftp_path": "backups",
        })
        # The server's key confirmed, as a build of an SFTP instance needs.
        sftp.sudo().sftp_known_hosts = ssh_host_keys.known_hosts_line(
            "backup.example.com", 23,
            asyncssh.generate_private_key("ssh-ed25519"),
        )
        inst = self._instance("hbsftp", backup_backend_id=sftp.id)
        self.assertEqual(
            self._override_hostname(inst=inst), "backup.hbsftpp-hbsftp",
        )

    def test_without_backups_there_is_no_backup_service(self):
        self.instance.backup_backend_id = False
        job = self.env["cloud.job"].create({
            "name": "hb none", "host_id": self.host.id,
            "instance_id": self.instance.id,
            "job_type_id": self.env["cloud.job.type"].search(
                [("code", "=", "deploy_instance")], limit=1,
            ).id,
        })
        executor = DeployInstanceExecutor(job, self.host)
        executor._host_cpus = 0
        data = yaml.safe_load(executor._resource_override_content())
        self.assertNotIn("backup", data["services"])
        self.assertFalse(self.instance.backup_hostname)

    def test_a_copy_does_not_take_it(self):
        self.assertFalse(self.env["cloud.instance"]._fields["backup_hostname"].copy)

    def test_a_name_docker_would_refuse_is_refused(self):
        for value in ("x" * 65, "backup.with space", 'backup."q"'):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.instance.backup_hostname = value


class TestTheTemplatesName(_HostnameCase):
    """``_template_backup_hostname`` is what the deploy rendered before."""

    def test_the_first_domain_without_a_redirect(self):
        inst = self._instance("hbredir", [
            ("old.redir.example", "www.redir.example"),
            ("www.redir.example", None),
        ])
        self.assertEqual(inst._template_backup_hostname(), "backup.www.redir.example")

    def test_several_domains_take_the_first(self):
        inst = self._instance("hbmulti", [
            ("first.multi.example", None),
            ("second.multi.example", None),
            ("third.multi.example", "first.multi.example"),
        ])
        self.assertEqual(
            inst._template_backup_hostname(), "backup.first.multi.example",
        )

    def test_a_long_domain_is_cut_as_the_deploy_cuts_it(self):
        inst = self._instance("hblong", [(_LONG, None)])
        self.assertEqual(
            inst._template_backup_hostname(),
            "backup.averyveryverylongsubdomainname-for-testing",
        )

    def test_no_domain_takes_the_project_name(self):
        self.assertEqual(
            self.instance._template_backup_hostname(), "backup.hbproj-hbinst",
        )

    def test_every_domain_redirecting_leaves_the_template_s_empty_one(self):
        inst = self._instance("hbaway", [("a.away.example", "b.away.example")])
        self.assertEqual(inst._template_backup_hostname(), "backup.")

    def test_dots_of_the_project_name_are_hyphens(self):
        self.assertEqual(
            template_backup_hostname([], "proj.x-inst"), "backup.proj-x-inst",
        )

    def test_the_cut_is_the_one_deploy_sh_makes(self):
        """The same values through ``deploy.sh cap-hostnames``, as a deploy runs it."""
        script = file_path("incubacloud/scripts/deploy.sh")
        values = [
            f"backup.{_LONG}",
            "backup." + "a" * 50 + ".example.com",
            "backup." + "b" * 70 + ".io",
            "backup." + "c" * 50 + ".d-.example.com",
            "backup.short.example",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            compose = Path(tmp, "common.yaml")
            compose.write_text("services:\n" + "".join(
                f"  s{i}:\n    hostname: {value}\n"
                for i, value in enumerate(values)
            ))
            subprocess.run(
                ["bash", script, "cap-hostnames", tmp],
                check=True, capture_output=True,
            )
            cut = yaml.safe_load(compose.read_text())["services"]
        for i, value in enumerate(values):
            with self.subTest(value=value):
                self.assertEqual(cap_hostname(value), cut[f"s{i}"]["hostname"])


class TestTheMigrationKeepsTheRenderedName(_HostnameCase):

    def test_each_existing_instance_keeps_what_its_template_rendered(self):
        redir = self._instance("hbmredir", [
            ("old.mredir.example", "www.mredir.example"),
            ("www.mredir.example", None),
            ("shop.mredir.example", None),
        ])
        multi = self._instance("hbmmulti", [
            ("one.mmulti.example", None), ("two.mmulti.example", None),
        ])
        long_one = self._instance("hbmlong", [(_LONG.replace("testing", "mig"), None)])
        archived = self._instance("hbmarch", [("arch.mig.example", None)])
        archived.active = False
        staging = self._instance(
            "hbmstag", [("stag.mig.example", None)], environment="staging",
        )
        kept = self._instance("hbmkept", [("kept.mig.example", None)])
        bare = self.instance
        self._clear(redir, multi, long_one, archived, staging, bare)
        kept.sudo().write({"backup_hostname": "backup.already.kept"})
        count = _load_migration().freeze_backup_hostnames(self.env.cr)
        self.env.invalidate_all()
        self.assertGreaterEqual(count, 6)
        self.assertEqual(redir.backup_hostname, "backup.www.mredir.example")
        self.assertEqual(multi.backup_hostname, "backup.one.mmulti.example")
        self.assertEqual(
            long_one.backup_hostname,
            "backup.averyveryverylongsubdomainname-for-mig",
        )
        self.assertEqual(archived.backup_hostname, "backup.arch.mig.example")
        self.assertEqual(staging.backup_hostname, "backup.hbproj-hbmstag")
        self.assertEqual(bare.backup_hostname, "backup.hbproj-hbinst")
        self.assertEqual(kept.backup_hostname, "backup.already.kept")
        # And the next build renders it: no new name, no new chain.
        self.assertEqual(
            self._override_hostname(inst=redir), "backup.www.mredir.example",
        )

    def test_a_domain_saved_and_not_rebuilt_does_not_count(self):
        """The running container is named after the last build's answers."""
        inst = self._instance("hbmsaved", [
            ("first.msaved.example", None), ("second.msaved.example", None),
        ])
        self._build(inst)
        # Another main domain saved in the panel, never deployed.
        inst.domain_ids.sorted("sequence")[0].sequence = 99
        self.env["cloud.instance.domain"].create({
            "instance_id": inst.id, "hostname": "new.msaved.example",
            "sequence": 0,
        })
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(
            inst._copier_domain_entries(cert_resolver=False)[0]["hosts"],
            ["new.msaved.example"],
        )
        self._clear(inst)
        _load_migration().freeze_backup_hostnames(self.env.cr)
        self.env.invalidate_all()
        self.assertEqual(inst.backup_hostname, "backup.first.msaved.example")

    def test_the_snapshot_keeps_the_domains_order(self):
        inst = self._instance("hbmorder", [
            ("z.morder.example", None), ("a.morder.example", None),
        ])
        self._build(inst)
        self.assertEqual(
            [group["hosts"] for group in inst.applied_config_snapshot["answers"]["domains_prod"]],
            [["z.morder.example"], ["a.morder.example"]],
        )
        self.assertEqual(inst._template_backup_hostname(), "backup.z.morder.example")

    def test_a_malformed_snapshot_does_not_stop_the_update(self):
        """Groups that are not a mapping with a list of hosts are left
        out, as the import leaves them: the update runs once."""
        mixed = self._instance("hbmbadmix")
        bare = self._instance("hbmbadall")
        for inst, groups in (
            (mixed, ["junk", None, 7, {"hosts": "a.mbad.example"},
                     {"hosts": ["good.mbad.example"]}]),
            (bare, ["junk", ["x.mbad.example"]]),
        ):
            inst.sudo().write({"applied_config_snapshot": {"answers": {
                "project_name": inst.doodba_project_name,
                "domains_prod": groups,
            }}})
        self._clear(mixed, bare)
        _load_migration().freeze_backup_hostnames(self.env.cr)
        self.env.invalidate_all()
        self.assertEqual(mixed.backup_hostname, "backup.good.mbad.example")
        self.assertEqual(
            bare.backup_hostname,
            "backup." + bare.doodba_project_name.replace(".", "-"),
        )

    def test_a_fresh_install_does_nothing(self):
        self._clear(self.instance)
        _load_migration().migrate(self.env.cr, False)
        self.env.invalidate_all()
        self.assertFalse(self.instance.backup_hostname)


class TestTheNameIsKept(_HostnameCase):
    """``readonly`` keeps the name out of the forms; the ORM refuses it too."""

    def test_once_set_it_is_neither_changed_nor_emptied(self):
        self.instance.sudo().write({"backup_hostname": "backup.first"})
        for value in ("backup.other", False, ""):
            with self.subTest(value=value), self.assertRaises(UserError):
                self.instance.sudo().write({"backup_hostname": value})
        self.assertEqual(self.instance.backup_hostname, "backup.first")

    def test_the_same_name_written_back_is_no_change(self):
        self.instance.sudo().write({"backup_hostname": "backup.first"})
        self.instance.sudo().write({"backup_hostname": "backup.first"})
        self.assertEqual(self.instance.backup_hostname, "backup.first")

    def test_the_first_build_sets_it_and_the_next_keeps_it(self):
        self.assertEqual(self._override_hostname(), "backup.hbproj-hbinst")
        self.assertEqual(self._override_hostname(), "backup.hbproj-hbinst")


class TestThePossibleNames(_HostnameCase):
    """The names ``backup_create.sh`` may take a chain over from."""

    def test_the_domains_now_and_of_the_last_build_and_the_project(self):
        inst = self._instance("hbposs", [("old.poss.example", None)])
        self._build(inst)
        inst.domain_ids.write({"hostname": "new.poss.example"})
        self.assertEqual(inst._possible_backup_hostnames(), [
            "backup.hbpossp-hbposs",
            "backup.new.poss.example",
            "backup.old.poss.example",
        ])

    def test_a_long_domain_is_cut_and_the_kept_name_counts(self):
        inst = self._instance("hbposslong", [(_LONG, None)])
        inst.sudo().write({"backup_hostname": "backup.kept.example"})
        self.assertEqual(inst._possible_backup_hostnames(), [
            "backup.averyveryverylongsubdomainname-for-testing",
            "backup.hbposslongp-hbposslong",
            "backup.kept.example",
        ])


class TestTheSourceIsOwn(_HostnameCase):
    """Only an instance alone on its path may take over a chain."""

    def test_a_production_alone_on_its_path(self):
        self.assertTrue(self.instance._backup_source_is_own())

    def _share_path(self, other):
        """Give *other* this instance's path, as a row from before the checks."""
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE cloud_instance SET custom_backup_dst = %s WHERE id = %s",
            (self.instance.instance_backup_dst + "/", other.id),
        )
        self.env.invalidate_all()

    def test_another_instance_on_the_same_path(self):
        self._share_path(self._instance("hbshare"))
        self.assertFalse(self.instance._backup_source_is_own())

    def test_an_archived_one_on_the_same_path_counts(self):
        other = self._instance("hbgone")
        other.active = False
        self._share_path(other)
        self.assertFalse(self.instance._backup_source_is_own())

    def test_another_path_on_the_same_destination_does_not(self):
        self._instance("hbneighbour")
        self.assertTrue(self.instance._backup_source_is_own())

    def test_a_staging_or_no_path(self):
        staging = self._instance("hbstag", environment="staging")
        self.assertFalse(staging._backup_source_is_own())
        self.instance.backup_backend_id = False
        self.assertFalse(self.instance._backup_source_is_own())
