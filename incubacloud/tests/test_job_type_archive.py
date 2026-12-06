"""A job type that a release retires must not take the update down.

``cloud.job.job_type_id`` is a required many2one, so the database refuses
to delete a type while any job points at it, and the delete that ends a
module update (the types the data no longer declares) aborted the whole
update. A retired type with jobs is archived instead; one without jobs is
deleted as before.
"""
from odoo.tests.common import TransactionCase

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
