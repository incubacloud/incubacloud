"""A job type that a release retires must not take the update down.

``cloud.job.job_type_id`` is a required many2one, so the database refuses
to delete a type while any job points at it, and the delete that ends a
module update (the types the data no longer declares) aborted the whole
update. A retired type with jobs is archived instead; one without jobs is
deleted as before.

A type that a later version declares again must come back: the data loader
writes only the fields a record declares, so every record of every job type
file declares ``active`` as true. The archive protects only the rollbacks to
a version that already carries it.
"""
import os

from lxml import etree

from odoo.exceptions import UserError
from odoo.modules.module import get_manifest, get_module_path
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import convert_file

from odoo.addons.incubacloud.models.cloud_job import NO_EXECUTOR_WAIT_SECONDS
from odoo.addons.queue_job.exception import JobError, RetryableJobError

_RETIRED_MODULE = "ic_retired_types_under_test"


class TestJobTypeArchive(TransactionCase):
    """``cloud.job.type.unlink`` and the cleanup that ends a module update."""

    def setUp(self):
        """Create a host to hang jobs on."""
        super().setUp()
        self.host = self.env["cloud.host"].create({
            "name": "archive-host",
            "ip_address": "192.0.2.91",
            "user": "ubuntu",
            "wildcard_domain": "archive.example.com",
        })
        # ``_process_end`` empties the registry's set of the external ids
        # the running update loaded. The tests run inside that update, so
        # an emptied set would make its own cleanup delete everything the
        # modules declare, fields and their columns included.
        loaded = set(self.registry.loaded_xmlids)
        self.addCleanup(self.registry.loaded_xmlids.update, loaded)

    def _type(self, code, with_job):
        """Create a type; give it one job when *with_job* is true.

        :param str code: the type's code.
        :param bool with_job: whether a job of the type exists.
        :return: the new ``cloud.job.type``.
        """
        job_type = self.env["cloud.job.type"].create({
            "name": code, "code": code, "apply_to": "host",
        })
        if with_job:
            self.env["cloud.job"].create({
                "host_id": self.host.id,
                "job_type_id": job_type.id,
                "name": "old job of %s" % code,
            })
        return job_type

    def _declared_by_a_retired_module(self, job_type, name):
        """Give *job_type* an external id that no data declares any more.

        :param job_type: the type to name.
        :param str name: the external id's name.
        """
        self.env["ir.model.data"].create({
            "module": _RETIRED_MODULE,
            "name": name,
            "model": "cloud.job.type",
            "res_id": job_type.id,
            "noupdate": False,
        })

    def test_a_type_with_jobs_is_archived_not_deleted(self):
        """The refusal of the foreign key never happens."""
        job_type = self._type("retired_with_jobs", with_job=True)
        job_type.unlink()
        self.assertTrue(job_type.exists())
        self.assertFalse(job_type.active)
        self.assertEqual(
            self.env["cloud.job"].search(
                [("job_type_id", "=", job_type.id)],
            ).job_type_id,
            job_type,
        )

    def test_a_type_without_jobs_is_deleted(self):
        """With no history nothing keeps the type."""
        job_type = self._type("retired_without_jobs", with_job=False)
        job_type.unlink()
        self.assertFalse(job_type.exists())

    def test_a_mixed_set_is_split(self):
        """Each type of one call goes the way its own history says."""
        used = self._type("retired_mixed_used", with_job=True)
        unused = self._type("retired_mixed_unused", with_job=False)
        (used | unused).unlink()
        self.assertTrue(used.exists())
        self.assertFalse(used.active)
        self.assertFalse(unused.exists())

    def test_an_archived_type_is_no_longer_found_by_code(self):
        """Nothing enqueues a retired type: the searches skip it."""
        job_type = self._type("retired_hidden", with_job=True)
        job_type.unlink()
        self.assertFalse(
            self.env["cloud.job.type"].search(
                [("code", "=", "retired_hidden")],
            ),
        )

    def test_the_cleanup_of_a_module_update_archives_and_deletes(self):
        """The delete that ends an update goes through ``unlink``."""
        used = self._type("retired_update_used", with_job=True)
        unused = self._type("retired_update_unused", with_job=False)
        self._declared_by_a_retired_module(used, "used")
        self._declared_by_a_retired_module(unused, "unused")
        self.env["ir.model.data"]._process_end([_RETIRED_MODULE])
        self.assertTrue(used.exists())
        self.assertFalse(used.active)
        self.assertFalse(unused.exists())

    def test_the_cleanup_can_run_again_over_an_archived_type(self):
        """The next update finds the archived type still undeclared."""
        used = self._type("retired_update_twice", with_job=True)
        self._declared_by_a_retired_module(used, "twice")
        self.env["ir.model.data"]._process_end([_RETIRED_MODULE])
        self.env["ir.model.data"]._process_end([_RETIRED_MODULE])
        self.assertTrue(used.exists())
        self.assertFalse(used.active)


@tagged("post_install", "-at_install")
class TestJobTypeFilesDeclareActive(TransactionCase):
    """Every declared job type says it is active, and a reload revives it.

    post_install on purpose: the dependent modules are installed only then,
    and the structural test reads the files of all of them.
    """

    def _job_type_files(self):
        """Return the job type data files of the installed incubacloud modules.

        :return: a list of ``(module, relative path, absolute path)`` for
            every data file of the manifests that declares a
            ``cloud.job.type`` record.
        """
        files = []
        modules = self.env["ir.module.module"].search([
            ("state", "=", "installed"), ("name", "like", "incubacloud%"),
        ])
        for module in modules.mapped("name"):
            root = get_module_path(module)
            for rel in get_manifest(module).get("data", []):
                if not rel.endswith(".xml"):
                    continue
                path = os.path.join(root, rel)
                tree = etree.parse(path)
                if tree.xpath('//record[@model="cloud.job.type"]'):
                    files.append((module, rel, path))
        return files

    def test_every_job_type_record_declares_active_as_true(self):
        """A record without ``active`` would stay archived once archived."""
        files = self._job_type_files()
        self.assertIn(
            ("incubacloud", "data/job_type.xml"),
            [(module, rel) for module, rel, _path in files],
        )
        missing = []
        checked = 0
        for module, rel, path in files:
            for record in etree.parse(path).xpath(
                '//record[@model="cloud.job.type"]',
            ):
                checked += 1
                declared = record.xpath('field[@name="active"]')
                if len(declared) != 1 or declared[0].get("eval") != "True":
                    missing.append(
                        "%s/%s: %s" % (module, rel, record.get("id")),
                    )
        self.assertGreater(checked, 40)
        self.assertFalse(
            missing,
            "Job types that do not declare <field name=\"active\""
            " eval=\"True\"/>: %s. An archived type that a later version"
            " declares again would stay archived." % ", ".join(missing),
        )

    def test_a_type_declared_again_after_being_archived_is_active(self):
        """Loading the data file again, as an update does, revives the type."""
        job_type = self.env.ref("incubacloud.host_probe")
        job_type.write({"active": False})
        self.assertFalse(job_type.active)
        convert_file(
            self.env, "incubacloud", "data/job_type.xml", None, mode="update",
        )
        job_type.invalidate_recordset()
        self.assertTrue(job_type.active)


class TestRetiredTypeJobs(TransactionCase):
    """What the queue does with the jobs of a type a release retired."""

    def setUp(self):
        """Create a host and a type, archived, that no executor runs."""
        super().setUp()
        self.registry.enter_test_mode(self.cr)
        self.addCleanup(self.registry.leave_test_mode)
        self.host = self.env["cloud.host"].create({
            "name": "retired-host",
            "ip_address": "192.0.2.92",
            "user": "ubuntu",
            "wildcard_domain": "retired.example.com",
        })
        self.job_type = self.env["cloud.job.type"].create({
            "name": "Retired kind",
            "code": "retired_kind_no_executor",
            "apply_to": "host",
        })

    def _failed_job(self):
        """Return a failed job of the type.

        :return: a ``cloud.job`` in state ``failed``.
        """
        return self.env["cloud.job"].create({
            "host_id": self.host.id,
            "job_type_id": self.job_type.id,
            "name": "failed job of a retired kind",
            "state": "failed",
        })

    def test_retrying_a_job_of_an_archived_type_is_refused(self):
        """The retry would only wait for an executor that no code has."""
        failed = self._failed_job()
        self.job_type.write({"active": False})
        before = self.env["cloud.job"].search_count([])
        with self.assertRaises(UserError) as caught:
            failed.retry_job()
        self.assertIn("no longer offered", str(caught.exception))
        self.assertEqual(self.env["cloud.job"].search_count([]), before)

    def test_retrying_a_job_of_an_active_type_still_works(self):
        """The refusal is the archive's, not the type's missing executor."""
        failed = self._failed_job()
        self.assertTrue(failed.retry_job())

    def _waiting_job(self, state):
        """Return a job of the type, dispatched, whose type is then archived.

        :param str state: the state the job is in when its type is retired
            (``pending``: handed to the queue, ``started``: running).
        :return: the ``cloud.job``.
        """
        job = self.env["cloud.job"].browse(
            self.env["cloud.job"].enqueue(
                self.host.id, False, self.job_type.code,
            ),
        )
        self.assertTrue(job.queue_job_id)
        job.sudo().write({"state": state})
        self.job_type.write({"active": False})
        return job

    def _age_the_dispatch(self, job, seconds):
        """Make the job's queue.job *seconds* old.

        :param job: the ``cloud.job``.
        :param int seconds: how long ago it was dispatched.
        """
        self.env.cr.execute(
            "UPDATE queue_job SET date_created = now() at time zone 'utc'"
            " - %s * interval '1 second' WHERE id = %s",
            (seconds, job.queue_job_id.id),
        )
        job.queue_job_id.invalidate_recordset(["date_created"])

    def test_queued_and_running_jobs_of_a_retired_type_fail_cleanly(self):
        """After the wait they fail for good, saying what to do: none hangs."""
        for state in ("pending", "started"):
            with self.subTest(state=state):
                job = self._waiting_job(state)
                self.assertFalse(job.job_type_id.active)
                with self.assertRaises(RetryableJobError):
                    job.execute()
                self._age_the_dispatch(job, NO_EXECUTOR_WAIT_SECONDS + 5)
                with self.assertRaises(JobError) as caught:
                    job.execute()
                self.assertNotIsInstance(
                    caught.exception, RetryableJobError,
                )
                self.assertIn(
                    "No executor registered for 'retired_kind_no_executor'",
                    str(caught.exception),
                )
                # The next state's job must not wait behind this one.
                job.sudo().write({"state": "done"})
                self.job_type.write({"active": True})
