"""A release of the doodba template whose tag moved reaches the operator.

The deploy and the rebuild render the commit the panel knows and end well
(``scripts/lib/template_pin.sh``), so what they print of a tag that is no
longer on it becomes one alert for the whole panel, for whoever runs it.
"""
import asyncio
from pathlib import Path

from odoo.tests.common import TransactionCase

from odoo.addons.incubacloud.models.deploy_instance_executor import (
    TEMPLATE_TAG_ALERT_CODE,
    DeployInstanceExecutor,
)
from odoo.addons.incubacloud.models.rebuild_instance_executor import (
    RebuildInstanceExecutor,
)

_DEPLOY = "Deploy with copier"
_REBUILD = "Update with copier"
_KNOWN = "a" * 40
_MOVED_TO = "b" * 40


def _moved(tag, found=_MOVED_TO):
    """Return the line of a release whose tag is on another commit."""
    return (
        f"[incubacloud] WARNING: the doodba template's {tag} is on {found}, "
        f"not on the commit this panel knows: rendering {_KNOWN} "
        "(runbook RB-15)"
    )


def _held(tag):
    """Return the line of a release whose tag is where the panel knows it."""
    return (
        f"[incubacloud] the doodba template's {tag} is on the commit this "
        f"panel knows: rendering {_KNOWN}"
    )


class TestTemplateTagAlert(TransactionCase):

    def setUp(self):
        super().setUp()
        # The alert is written on a durable cursor, read back here.
        self.registry_enter_test_mode()
        env = self.env
        self.host = env["cloud.host"].create({
            "name": "template-tag-host", "ip_address": "192.0.2.92",
            "user": "ubuntu", "wildcard_domain": "tt.example.com",
        })
        project = env["cloud.project"].create({"name": "Template Tag Proj"})
        self.one, self.two = env["cloud.instance"].create([
            {
                "name": name, "project_id": project.id,
                "environment": "staging", "host_id": self.host.id,
            }
            for name in ("templatetagone", "templatetagtwo")
        ])

    def _run(self, inst, *lines, executor=RebuildInstanceExecutor, step=_REBUILD):
        """Run ``on_success`` of a job whose copier step printed *lines*.

        :param inst: the ``cloud.instance`` of the job
        :param lines: what the step printed
        :param executor: the executor's class
        :param str step: the label of its copier step
        """
        code = (
            "deploy_instance" if executor is DeployInstanceExecutor
            else "rebuild_instance"
        )
        job_type = self.env["cloud.job.type"].search(
            [("code", "=", code)], limit=1,
        ) or self.env["cloud.job.type"].create(
            {"name": code, "code": code, "apply_to": "instance"},
        )
        job = self.env["cloud.job"].create({
            "host_id": self.host.id, "instance_id": inst.id,
            "job_type_id": job_type.id, "name": code,
        })
        asyncio.run(executor(job, self.host).on_success({
            step: {"exit_status": 0, "stdout": "\n".join(lines)},
        }))

    def _alerts(self):
        """Return the open alerts about the template's tags."""
        self.env.invalidate_all()
        return self.env["cloud.alert"].search([
            ("code", "=", TEMPLATE_TAG_ALERT_CODE), ("state", "=", "active"),
        ])

    def test_every_instance_shares_one_alert_for_the_provider(self):
        self._run(self.one, _moved("v10.0.8"))
        self._run(self.two, _moved("v10.0.8"))
        self._run(self.one, _moved("v10.0.8"))
        alert = self._alerts()
        self.assertEqual(len(alert), 1)
        self.assertEqual(alert.audience, "provider")
        self.assertEqual(alert.level, "warning")
        self.assertFalse(alert.host_id or alert.instance_id)
        self.assertIn("v10.0.8", alert.message)

    def test_a_deploy_raises_it_too(self):
        self.one._transition("deploying")
        self._run(
            self.one, _moved("v10.0.8"),
            executor=DeployInstanceExecutor, step=_DEPLOY,
        )
        self.assertEqual(len(self._alerts()), 1)

    def test_it_closes_when_the_tag_is_back(self):
        self._run(self.one, _moved("v10.0.8"))
        self.assertTrue(self._alerts())
        self._run(self.two, _held("v10.0.8"))
        self.assertFalse(self._alerts())

    def test_another_release_in_its_place_does_not_close_it(self):
        self._run(self.one, _moved("v10.0.8"))
        self._run(self.two, _held("v10.1.0"))
        self.assertEqual(len(self._alerts()), 1)

    def test_two_releases_share_it_until_both_are_back(self):
        self._run(self.one, _held("v10.1.0"), _moved("v10.0.8", "no commit"))
        self._run(self.two, _moved("v10.1.0"))
        alert = self._alerts()
        self.assertEqual(len(alert), 1)
        self.assertIn("v10.0.8, v10.1.0", alert.message)
        self._run(self.one, _held("v10.0.8"))
        self.assertEqual(self._alerts(), alert)
        self.assertNotIn("v10.0.8", alert.message)
        self._run(self.one, _held("v10.1.0"))
        self.assertFalse(self._alerts())

    def test_a_job_that_read_no_release_changes_nothing(self):
        self._run(self.one, "[incubacloud] running copier update")
        self.assertFalse(self._alerts())
        self._run(self.one, _moved("v10.0.8"))
        self._run(self.two, "[incubacloud] running copier update")
        self.assertEqual(len(self._alerts()), 1)

    def test_the_script_prints_the_lines_read_here(self):
        script = (
            Path(__file__).parents[1] / "scripts" / "lib" / "template_pin.sh"
        ).read_text()
        for line in (_moved("$tag", "${found:-no commit}"), _held("$tag")):
            text = line.split("WARNING: ")[-1].removeprefix("[incubacloud] ")
            self.assertTrue(text.replace(_KNOWN, "$known") in script, text)
