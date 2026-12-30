"""Write a backup destination's keys where an instance's backups read them.

The keys of a destination reached an instance's server only with a deploy
or a rebuild (``backup.env``, and ``pitr.env`` with continuous recovery).
A managed destination's keys are revoked when its owner does not pay and
minted again when it does: until the next build the backups kept failing
with the revoked ones, and so did the purge of a delete (1-dec-2026).

This job writes those files alone, rendered by the panel when it runs,
and recreates the services that read them and run
(``scripts/backup_env_apply.sh``). It refuses where a build is what
applies: an SFTP destination, whose keys travel in files of their own and
whose server key is checked, and an instance whose server backs up to
another destination than the panel's.
"""
from .abstract_executor import AbstractSSHExecutor, JobRefused

#: The job's one step, as ``parse_results`` and the tests look it up.
APPLY_LABEL = "Apply backup credentials"


class ApplyBackupCredentialsExecutor(AbstractSSHExecutor):
    """Write ``backup.env`` (and an addon's files) and recreate their readers."""

    _job_type = "apply_backup_credentials"

    # A lost connection is tried again: the panel queues the job as soon
    # as a restored server is taken up, when the provider answers it runs
    # with its address, before its SSH answers. The step writes the same
    # files and recreates only what reads other ones: a run again is safe.
    _retry_on_connection_loss = True

    #: The copier answers the files were written from (``get_commands``).
    _applied_answers = None

    def _inst(self):
        """Return the job's instance.

        :rtype: cloud.instance
        """
        return self.job.instance_id

    def _refusal(self, inst, answers):
        """Say why this instance's keys are applied by a build, not here.

        :param inst: the job's ``cloud.instance``
        :param dict answers: its copier answers now
            (``cloud.instance._render_copier_answers``)
        :return: the reason, or None when the job may write the files
        :rtype: str | None
        """
        backend = inst.effective_backup_backend.sudo()
        if backend.backend_type == "sftp":
            return (
                f"Instance '{inst.name}' backs up to an SFTP destination, "
                "whose keys reach its server with a rebuild: rebuild it."
            )
        applied = (inst.sudo().applied_config_snapshot or {}).get("answers") or {}
        if "backup_dst" in applied and applied["backup_dst"] != answers.get(
            "backup_dst", "",
        ):
            return (
                f"The server of instance '{inst.name}' backs up to another "
                "destination than the one the panel names: its keys go with "
                "the destination, in a rebuild. Rebuild the instance."
            )
        return None

    def get_commands(self):
        """Stage the files owner-only and return the step that applies them.

        The answers they are written from are kept for ``on_success``,
        which records them as applied.

        :raises JobRefused: when a build is what applies them
            (:meth:`_refusal`), or when the instance has none
        """
        inst = self._inst()
        answers = inst._render_copier_answers()
        refusal = self._refusal(inst, answers)
        if refusal:
            raise JobRefused(refusal)
        files = inst._backup_credential_files()
        if not files:
            raise JobRefused(
                f"Instance '{inst.name}' holds no backup credentials to apply.",
            )
        self._applied_answers = answers
        args = [self._inst_dir(inst)]
        for rel in sorted(files):
            args += [
                self._queue_private_file(rel.replace("/", "_"), files[rel]),
                rel,
            ]
        args += ["--", *inst._backup_credential_services()]
        return [(APPLY_LABEL, self.run_script("backup_env_apply.sh", args))]

    def parse_results(self, results):
        """Fail-closed like the base; say why when a rebuild left its files.

        ``backup_env_apply.sh`` exits ``COMPOSE_OP_EXIT_UNAPPLIED`` on the
        mark of a rebuild left unapplied, before it writes anything: the
        services would be recreated from what that rebuild left.
        """
        refusal = self._unapplied_refusal(results, APPLY_LABEL)
        if refusal:
            return [refusal]
        return super().parse_results(results)

    async def on_success(self, results):
        """Say so, and record the keys written as the server's.

        :param dict results: what the step answered
        """
        inst = self._inst()
        inst._stamp_applied_backup_secrets(self._applied_answers)
        self._sys(f"✓ Backup credentials of '{inst.name}' applied.")

    async def on_failure(self, results, errors):
        """Write why to the log; the instance runs as it did.

        :param dict results: what the step answered
        :param list errors: why the job failed
        """
        for err in errors:
            self._sys(f"✗ {err}")
