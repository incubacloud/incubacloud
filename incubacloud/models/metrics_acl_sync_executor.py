"""Grant and revoke metrics accounts on an already-deployed central.

The access-control list vmauth enforces used to be written by exactly one
thing: the full central deployment. For a self-hosted panel that is
airtight — there is one account, minted by that same deployment, so
minting and granting are the same act and cannot drift.

A shared central breaks the equivalence. Accounts are minted whenever a
panel is given one, while the list stays a snapshot of whoever existed the
last time somebody deployed. Everyone minted after it holds a credential
the gateway has never heard of, and their agents retry against a 401
forever — indistinguishable, from their side, from our software being
broken.

This executor restores the equivalence by making "grant" an act of its
own, cheap enough to run on every change: rewrite the document and reload
the proxy. It shares
every task file with the full deployment, so the two cannot disagree
about what the boundary looks like.

It deliberately cannot recreate containers — it never touches the compose
file. Granting an account is a sub-second reload of one proxy, not a blip
for the whole fleet, which is what makes automating it uncontroversial.
"""
import logging

from odoo.tools.translate import LazyTranslate

from .observability_central_executor import ObservabilityCentralExecutor

_logger = logging.getLogger(__name__)
_lt = LazyTranslate(__name__)


class MetricsAclSyncExecutor(ObservabilityCentralExecutor):
    """Reconcile vmauth's user list with the accounts that should exist."""

    _job_type = "sync_metrics_accounts"
    _playbook = "playbooks/metrics_acl_sync.yml"

    def _direct_port_problem(self):
        """Never refused for the direct name: the account sync publishes nothing.

        :rtype: str
        """
        return ""

    def get_extra_vars(self):
        """Hand the whole access-control document to Ansible.

        Complete because it replaces the file: a partial list would revoke
        everyone missing from it. How many accounts come and go is said in
        the job's log.
        """
        settings = self.env["cloud.settings"].sudo()._get_system()
        # Minted durably and before the list is read, exactly as the
        # deployment does: a central whose own account does not exist
        # accepts no writes from anyone and looks healthy from every
        # angle. The deletion key is read, never minted: the backend reads
        # it from a file only the deployment writes.
        accounts, operator_token, delete_key = (
            self._ensure_central_secrets(mint_delete_key=False)
        )
        granted = set((settings.metrics_accounts_deployed or "").split())
        users = {account["username"] for account in accounts}
        new = users - granted
        revoked = granted - users
        names = {account["account"] for account in accounts}
        probe_user, probe_plain = self._probe_credential(accounts)
        self._sys(
            f"Syncing the access-control list on {self._host().name}: "
            f"{len(names)} account(s) total, {len(new)} user(s) to grant, "
            f"{len(revoked)} to revoke."
        )
        return {
            # The deletion key must travel whenever it exists — the
            # document replaces the file, so leaving it out here would
            # delete the operator's deletion route on every account change.
            "ic_vmauth_config": self._vmauth_config(
                accounts, operator_token, delete_key,
            ),
            # The boundary probe reads as this panel's own account, so
            # the plaintext has to travel alongside the document that
            # grants it. Left out, the probe authenticates with no
            # password at all and vmauth answers 401 — which reads as the
            # frontier being broken rather than the caller, and strands
            # every account minted since the last sync.
            "ic_probe_user": probe_user,
            "ic_probe_plain": probe_plain,
        }

    def parse_results(self, results):
        """Require the boundary to have answered before calling it synced."""
        errors = []
        rc = results.get(self._playbook, {}).get("exit_status", 1)
        if rc != 0:
            errors.append(
                f"Metrics account sync failed (rc={rc}). See the log."
            )
            return errors
        if str(self.playbook_facts().get("ic_acl_synced", "")).lower() not in (
            "true", "1",
        ):
            errors.append(
                "vmauth did not answer through the gateway after the "
                "access-control list was rewritten."
            )
        return errors

    async def on_success(self, results):
        """Record the list that is now in force, and clear the alarm.

        Written only here, and only from what the playbook was built
        from: the record's whole purpose is to distinguish "granted on
        the gateway" from "minted in our database", so filling it with
        intent rather than fact would defeat it.
        """
        self._record_shipped_accounts()
        self._note_vmauth_generation()
        self._sys("✓ The access-control list is in force on the gateway.")
        self._resolve_alert("metrics_acl_sync_failed")

    async def on_failure(self, results, errors):
        """Alert: every account minted since the last sync is locked out."""
        for err in errors:
            self._sys(f"✗ {err}")
        self._alert(
            "metrics_acl_sync_failed",
            _lt(
                "The metrics access-control list could not be synced. Panels "
                "whose account is not on the gateway yet will keep their "
                "observability switched off until this succeeds.",
            ),
            level="warning",
        )
