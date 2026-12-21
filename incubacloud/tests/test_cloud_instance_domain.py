"""
Tier 2 — ORM integration tests for cloud.instance.domain.
"""

from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase


class TestCloudInstanceDomainConstraint(TransactionCase):
    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "TestProj"})
        self.inst_a = self.env["cloud.instance"].create(
            {
                "name": "inst-a",
                "project_id": self.project.id,
                "environment": "production",
            }
        )
        self.inst_b = self.env["cloud.instance"].create(
            {
                "name": "inst-b",
                "project_id": self.project.id,
                "environment": "staging",
            }
        )

    def _domain(self, inst, hostname, **kw):
        return self.env["cloud.instance.domain"].create(
            {"instance_id": inst.id, "hostname": hostname} | kw
        )

    def test_unique_hostname_across_instances(self):
        """Same hostname on two different instances must raise."""
        self._domain(self.inst_a, "app.example.com")
        with self.assertRaises(ValidationError):
            self._domain(self.inst_b, "app.example.com")

    def test_same_instance_same_hostname_raises(self):
        """Duplicate hostname on the same instance must raise."""
        self._domain(self.inst_a, "app.example.com")
        with self.assertRaises(ValidationError):
            self._domain(self.inst_a, "app.example.com")

    def test_different_hostnames_allowed(self):
        d1 = self._domain(self.inst_a, "app.example.com")
        d2 = self._domain(self.inst_b, "other.example.com")
        self.assertTrue(d1.id)
        self.assertTrue(d2.id)

    def test_redirect_to_stored(self):
        d = self._domain(
            self.inst_a,
            "example.com",
            redirect_to="www.example.com",
        )
        self.assertEqual(d.redirect_to, "www.example.com")

    def test_default_cert_resolver(self):
        d = self._domain(self.inst_a, "secure.example.com")
        self.assertEqual(d.cert_resolver, "auto")

    def test_archived_instance_does_not_reserve_hostname(self):
        """An archived instance's domain must not block hostname reuse.

        Archiving is unrelated to the delete_instance job flow (which
        now either clears `deployed` and keeps the record, or unlinks
        it outright); this only covers the general `active=False`
        case, whatever sets it. A new instance must be able to reuse
        the same hostname.
        """
        self._domain(self.inst_a, "app.example.com")
        self.inst_a.active = False
        # Should not raise: the archived instance no longer reserves it.
        d = self._domain(self.inst_b, "app.example.com")
        self.assertTrue(d.id)

    def test_cascade_delete_with_instance(self):
        d = self._domain(self.inst_a, "temp.example.com")
        did = d.id
        self.inst_a.unlink()
        self.assertFalse(self.env["cloud.instance.domain"].browse(did).exists())


class TestCloudInstanceComputedDomain(TransactionCase):
    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "TestProj"})

    def _create_instance(self, **kw):
        base = {
            "name": "test",
            "project_id": self.project.id,
            "environment": "production",
        }
        return self.env["cloud.instance"].create(base | kw)

    def test_domain_computed_from_first_domain_id(self):
        inst = self._create_instance(
            domain_ids=[
                (0, 0, {"hostname": "primary.example.com", "sequence": 1}),
                (0, 0, {"hostname": "secondary.example.com", "sequence": 2}),
            ]
        )
        self.assertEqual(inst.domain, "primary.example.com")

    def test_domain_empty_when_no_domain_ids(self):
        inst = self._create_instance(domain_ids=[])
        self.assertFalse(inst.domain)

    def test_domain_updates_on_resequence(self):
        inst = self._create_instance(
            domain_ids=[
                (0, 0, {"hostname": "second.example.com", "sequence": 20}),
                (0, 0, {"hostname": "first.example.com", "sequence": 5}),
            ]
        )
        # Verify resequence changes the computed domain:
        inst.domain_ids.filtered(
            lambda d: d.hostname == "second.example.com"
        ).sequence = 1
        inst.invalidate_recordset()
        self.assertEqual(inst.domain, "second.example.com")


class TestDomainOrderPreserved(TransactionCase):
    def setUp(self):
        super().setUp()
        self.project = self.env["cloud.project"].create({"name": "TestProj"})
        self.inst = self.env["cloud.instance"].create(
            {
                "name": "dom-test",
                "project_id": self.project.id,
                "environment": "production",
            }
        )

    def test_ordering_by_sequence(self):
        Domain = self.env["cloud.instance.domain"]
        Domain.create(
            {
                "instance_id": self.inst.id,
                "hostname": "c.example.com",
                "sequence": 30,
            }
        )
        Domain.create(
            {
                "instance_id": self.inst.id,
                "hostname": "a.example.com",
                "sequence": 10,
            }
        )
        Domain.create(
            {
                "instance_id": self.inst.id,
                "hostname": "b.example.com",
                "sequence": 20,
            }
        )
        hostnames = Domain.search([("instance_id", "=", self.inst.id)]).mapped(
            "hostname"
        )
        self.assertEqual(
            hostnames,
            ["a.example.com", "b.example.com", "c.example.com"],
        )


class TestCertResolverDomain(TransactionCase):
    """``cert_resolver`` went from a free Char to a closed Selection.

    The value flows into the instance's copier answers file, so an open
    domain was both a way to break an instance's routing (by naming a
    resolver no host defines) and a needless injection surface.
    """

    def setUp(self):
        super().setUp()
        project = self.env["cloud.project"].create({"name": "CertProj"})
        self.inst = self.env["cloud.instance"].create({
            "name": "cert-inst",
            "project_id": project.id,
            "environment": "production",
        })
        self.Domain = self.env["cloud.instance.domain"]

    def _domain(self, **kw):
        return self.Domain.create(
            {"instance_id": self.inst.id, "hostname": "x.example.com"} | kw
        )

    def test_the_default_defers_to_the_host(self):
        """Whether a certificate authority can still reach a name is a
        property of the host, not something to maintain row by row."""
        self.assertEqual(self._domain().cert_resolver, "auto")

    def test_redirect_permanent_defaults_to_temporary(self):
        self.assertFalse(self._domain().redirect_permanent)

    def test_every_option_is_accepted(self):
        for value in ("auto", "letsencrypt", "custom", "none"):
            domain = self._domain(hostname=f"{value}.example.com",
                                  cert_resolver=value)
            self.assertEqual(domain.cert_resolver, value)

    def test_a_value_outside_the_selection_is_rejected(self):
        """An arbitrary resolver name must not reach the answers file."""
        with self.assertRaises(ValueError):
            self._domain(cert_resolver="acme-evil")

    def test_every_option_produces_an_answer(self):
        """Every option must produce a copier value, or a deploy crashes.

        Guards the pair: adding an option to the Selection without
        teaching ``_cert_resolver_answer`` about it would silently fall
        back to Let's Encrypt instead of doing what the option says.

        ``auto`` is the one option answered by asking the host rather
        than by looking it up, so it is the one option allowed to be
        missing from the table — and it is checked by calling.
        """
        options = set(dict(self.Domain._fields["cert_resolver"].selection))
        table = set(self.Domain._CERT_RESOLVER_ANSWERS)
        self.assertEqual(options - table, {"auto"})
        for value in options:
            domain = self._domain(
                hostname=f"answer-{value}.example.com", cert_resolver=value,
            )
            self.assertIn(
                domain._cert_resolver_answer(),
                ("letsencrypt", True, False),
            )

    def test_the_panel_offers_exactly_the_model_options(self):
        """The certificate picker is hand-written JS; this keeps it honest.

        A Selection value the panel cannot show is one it cannot keep:
        the native select it replaced displayed ``auto`` rows as Let's
        Encrypt for a month, and the save path rewrote them to match.
        """
        import pathlib
        import re

        from odoo.addons import incubacloud

        js = (
            pathlib.Path(incubacloud.__file__).parent
            / "static/src/components/instance_detail/instance_detail.js"
        ).read_text()
        block = js.split("get certResolverOptions()", 1)[1]
        block = block.split("addDomain()", 1)[0]
        offered = set(re.findall(r'value:\s*"([a-z]+)"', block))
        self.assertEqual(
            offered, set(dict(self.Domain._fields["cert_resolver"].selection)),
        )


class TestDomainValsClamp(TransactionCase):
    """The save endpoint accepts every value the model accepts and
    degrades anything else to the model's default — never to a value of
    its own choosing. A hand-kept allowlist without ``auto`` is how every
    save of the Networking tab rewrote ``auto`` to ``letsencrypt``."""

    def setUp(self):
        super().setUp()
        from odoo.addons.incubacloud.controllers._data_load._routes_crud import (
            _domain_vals,
        )

        self.fn = _domain_vals
        self.options = set(dict(
            self.env["cloud.instance.domain"]._fields["cert_resolver"].selection
        ))

    def test_every_model_option_survives_a_save(self):
        for value in self.options:
            vals = self.fn(
                {"hostname": "a.example.com", "cert_resolver": value}, self.env,
            )
            self.assertEqual(vals["cert_resolver"], value)

    def test_an_unknown_value_degrades_to_the_model_default(self):
        vals = self.fn(
            {"hostname": "a.example.com", "cert_resolver": "acme-evil"},
            self.env,
        )
        self.assertEqual(vals["cert_resolver"], "auto")

    def test_a_missing_value_degrades_to_the_model_default(self):
        vals = self.fn({"hostname": "a.example.com"}, self.env)
        self.assertEqual(vals["cert_resolver"], "auto")


class TestMigrate1_0_147(TransactionCase):
    """1.0.147 moves ``letsencrypt`` rows back to ``auto`` on hosts a CDN
    answers for — the rows the save endpoint clobbered — and leaves every
    other row exactly as it is."""

    def setUp(self):
        super().setUp()
        self._seq = 0
        self.cdn_host = self._host("mig-cdn", "198.51.100.61", behind_cdn=True)
        self.direct_host = self._host("mig-direct", "198.51.100.62")

    def _host(self, name, ip, **vals):
        """Return a host instances can be placed on."""
        return self.env["cloud.host"].create({
            "name": name,
            "ip_address": ip,
            "user": "root",
            "wildcard_domain": f"{name}.example.com",
        } | vals)

    def _domain_on(self, host, cert_resolver):
        """Return one domain row on a production instance placed on *host*."""
        self._seq += 1
        project = self.env["cloud.project"].create(
            {"name": f"Mig147-{self._seq}"},
        )
        inst = self.env["cloud.instance"].create({
            "name": f"mig147-{self._seq}",
            "project_id": project.id,
            "environment": "production",
            "host_id": host.id,
            "domain_ids": [(0, 0, {
                "hostname": f"m{self._seq}.example.com",
                "cert_resolver": cert_resolver,
            })],
        })
        return inst.domain_ids

    def _run_migration(self, version="19.0.1.0.146"):
        """Load the post-migrate script by path and run it on this cursor."""
        import importlib.util
        import pathlib

        from odoo.addons import incubacloud

        path = (
            pathlib.Path(incubacloud.__file__).parent
            / "migrations" / "1.0.147" / "post-migrate.py"
        )
        spec = importlib.util.spec_from_file_location("mig_1_0_147", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.env.flush_all()
        module.migrate(self.env.cr, version)
        self.env.invalidate_all()

    def test_letsencrypt_behind_a_cdn_goes_back_to_auto(self):
        domain = self._domain_on(self.cdn_host, "letsencrypt")
        self._run_migration()
        self.assertEqual(domain.cert_resolver, "auto")

    def test_letsencrypt_on_a_direct_host_is_left_alone(self):
        domain = self._domain_on(self.direct_host, "letsencrypt")
        self._run_migration()
        self.assertEqual(domain.cert_resolver, "letsencrypt")

    def test_deliberate_choices_are_left_alone(self):
        custom = self._domain_on(self.cdn_host, "custom")
        none = self._domain_on(self.cdn_host, "none")
        self._run_migration()
        self.assertEqual(custom.cert_resolver, "custom")
        self.assertEqual(none.cert_resolver, "none")

    def test_a_fresh_install_touches_nothing(self):
        domain = self._domain_on(self.cdn_host, "letsencrypt")
        self._run_migration(version=None)
        self.assertEqual(domain.cert_resolver, "letsencrypt")


class TestBaseUrlPrefersOwnDomain(TransactionCase):
    """``web.base.url`` names the user's own domain once it is added.

    The panel gives an instance a name under its server's wildcard
    domain; the user's own, added later from Networking → Domains, lands
    behind it (same ``sequence``, higher id) and the form cannot reorder
    them. Deploy, rebuild and restore build the parameter from
    ``_base_url()``, so mail and portal links kept the panel's name after
    the switch (21-dec-2026).
    """

    def setUp(self):
        super().setUp()
        self.job_type = self.env["cloud.job.type"].search(
            [("code", "=", "rebuild_instance")], limit=1,
        ) or self.env["cloud.job.type"].create({
            "name": "rebuild", "code": "rebuild_instance",
            "apply_to": "instance",
        })
        self.Domain = self.env["cloud.instance.domain"]

    def _instance(self, wildcard_domain="bu.example.com"):
        """Return a production instance with the panel's name on its host.

        :param str wildcard_domain: the host's, bare or in ``*.`` form
        """
        host = self.env["cloud.host"].create({
            "name": "base-url-host", "ip_address": "192.0.2.47",
            "user": "ubuntu", "wildcard_domain": wildcard_domain,
        })
        project = self.env["cloud.project"].create({"name": "Base Url Proj"})
        return self.env["cloud.instance"].create({
            "name": "baseurl", "project_id": project.id,
            "environment": "production", "host_id": host.id,
        })

    def _add(self, inst, hostname, **vals):
        """Add *hostname* to *inst* as the Networking tab's save does."""
        return self.Domain.create(
            {"instance_id": inst.id, "hostname": hostname} | vals,
        )

    def _base_url(self, inst):
        """Return what a rebuild of *inst* writes into ``web.base.url``."""
        from odoo.addons.incubacloud.models.rebuild_instance_executor import (
            RebuildInstanceExecutor,
        )

        job = self.env["cloud.job"].create({
            "host_id": inst.host_id.id, "instance_id": inst.id,
            "job_type_id": self.job_type.id, "name": "Rebuild",
        })
        return RebuildInstanceExecutor(job, inst.host_id)._base_url()

    def test_only_the_panels_name_is_the_address(self):
        inst = self._instance()
        panel = inst.domain_ids.hostname
        self.assertTrue(panel.endswith(".bu.example.com"))
        self.assertEqual(self._base_url(inst), f"https://{panel}")

    def test_the_users_own_domain_wins_over_the_panels_name(self):
        inst = self._instance()
        panel = inst.domain_ids.hostname
        self._add(inst, "erp.customer.test")
        self.assertEqual(inst.domain_ids[:1].hostname, panel)
        self.assertEqual(self._base_url(inst), "https://erp.customer.test")

    def test_a_domain_that_redirects_is_not_the_address(self):
        inst = self._instance()
        self._add(inst, "customer.test", redirect_to="www.customer.test")
        self._add(inst, "www.customer.test")
        self.assertEqual(self._base_url(inst), "https://www.customer.test")

    def test_of_two_own_domains_the_first_one_is_the_address(self):
        inst = self._instance()
        self._add(inst, "erp.customer.test")
        self._add(inst, "erp2.customer.test")
        self.assertEqual(self._base_url(inst), "https://erp.customer.test")

    def test_the_wildcard_form_of_the_servers_domain_reads_the_same(self):
        inst = self._instance("*.bu.example.com")
        self.assertTrue(inst.domain_ids.hostname.endswith(".bu.example.com"))
        self._add(inst, "erp.customer.test")
        self.assertEqual(self._base_url(inst), "https://erp.customer.test")

    def test_when_every_domain_redirects_the_primary_domain_stays(self):
        inst = self._instance()
        panel = inst.domain_ids.hostname
        inst.domain_ids.redirect_to = "www.customer.test"
        self._add(inst, "customer.test", redirect_to="www.customer.test")
        self.assertEqual(self._base_url(inst), f"https://{panel}")

    def test_an_own_domain_that_redirects_to_the_panels_name(self):
        inst = self._instance()
        panel = inst.domain_ids.hostname
        self._add(inst, "erp.customer.test", redirect_to=panel)
        self.assertEqual(self._base_url(inst), f"https://{panel}")

    def test_a_moved_instance_keeps_its_first_servers_name_as_the_panels(self):
        """The panel's name stays under the source's wildcard after a move.

        Its source archived: the name is still the panel's, not the user's.
        """
        inst = self._instance()
        source = inst.host_id
        panel = inst.domain_ids.hostname
        target = self.env["cloud.host"].create({
            "name": "base-url-target", "ip_address": "192.0.2.48",
            "user": "ubuntu", "wildcard_domain": "*.bt.example.com",
        })
        inst.host_id = target
        source.active = False
        self.assertEqual(inst.domain_ids.hostname, panel)
        self._add(inst, "erp.customer.test")
        self.assertEqual(self._base_url(inst), "https://erp.customer.test")
