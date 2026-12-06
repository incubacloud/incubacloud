from odoo import models, fields


class CloudJobType(models.Model):
    _name = "cloud.job.type"
    _description = "Job type for remote execution"

    _sql_constraints = [
        (
            'code_uniq',
            'unique (code)',
            'Job type code must be unique.'
        ),
    ]

    # Translated, like ``description`` and ``action_confirm``: the panel
    # shows them to people (job lists, "Queued behind <type>", the
    # confirmation before an action). Code never compares them — ``code``
    # is the identity.
    name = fields.Char(
        string="Name",
        translate=True,
    )
    # A type that a release retires while jobs still point at it is
    # archived, not deleted (``unlink``): the type stays readable from
    # its jobs and no search offers it any more.
    active = fields.Boolean(
        default=True,
    )
    code = fields.Char(
        string="Code",
        required=True,
    )
    apply_to = fields.Selection([
        ("host", "Cloud Host"),
        ("instance", "Cloud Instance"),
    ],
        string="Apply To",
        required=True,
    )
    description = fields.Text(
        string="Description",
        translate=True,
    )
    show_as_action = fields.Boolean(
        string="Show as Action Button",
        default=False,
        help=(
            "If enabled, a button for this job type appears in the"
            " instance actions bar."
        ),
    )
    action_icon = fields.Char(
        string="Button Icon",
        default="fa-cog",
        help="FontAwesome class for the button (e.g. 'fa-magic', 'fa-cog').",
    )
    action_order = fields.Integer(
        string="Display Order",
        default=100,
        help="Lower values appear first in the custom actions bar.",
    )
    action_confirm = fields.Text(
        string="Confirmation Notice",
        translate=True,
        help=(
            "Warning to confirm before the action runs. Leave empty for"
            " actions that need no confirmation. Set it on anything"
            " disruptive — an action that restarts the proxy serving"
            " this panel looks like a failure when it is not, so the"
            " operator has to be told before, not after."
        ),
    )
    priority_tier = fields.Selection(
        [('high', 'High'), ('normal', 'Normal'), ('low', 'Low')],
        string="Priority Tier",
        default='normal',
        required=True,
        help=(
            "Determines the queue_job channel and priority."
            " Background/automated jobs (health checks, metrics, docker"
            " prune) should be 'low' so they never block user-initiated"
            " work. Jobs on a production instance are auto-promoted from"
            " 'normal' to 'high' at enqueue time."
        ),
    )
    # How a job of this type behaves in its target's queue
    # (``cloud.job``: one job at a time per instance, and per host for
    # host-level jobs; the rest wait their turn). Set in the data files
    # of the module that declares the type.
    queue_collapse = fields.Boolean(
        string="Collapse While Waiting",
        default=False,
        help=(
            "Asked for again while one of this type waits in the queue"
            " with the same payload for the same target, no second job"
            " is created: the waiting one is returned."
        ),
    )
    queue_exclusive = fields.Boolean(
        string="One Waiting at Most",
        default=False,
        help=(
            "Only one job of this type may wait in a target's queue,"
            " whatever its payload; a second request is refused until"
            " the waiting one is cancelled."
        ),
    )
    failure_holds_queue = fields.Boolean(
        string="Failure Holds the Queue",
        default=False,
        help=(
            "When a job of this type fails, its target's queue waits"
            " until the failure is retried successfully or its alert"
            " is dismissed; nothing behind it starts meanwhile."
        ),
    )

    def unlink(self):
        """Delete the types without jobs; archive the ones that have them.

        ``cloud.job.job_type_id`` is a required many2one, so the database
        refuses to delete a type while any job points at it. The end of a
        module update deletes the types its data no longer declares
        (``ir.model.data._process_end`` calls ``unlink``), and that
        refusal aborts the whole update. A retired type with history is
        archived instead: it stays as the jobs' type, no search finds it,
        and the next update tries again. ``noupdate`` is not the answer:
        it would freeze the queue settings of every type.
        """
        if not self:
            return True
        self.env.flush_all()
        self.env.cr.execute(
            "SELECT DISTINCT job_type_id FROM cloud_job"
            " WHERE job_type_id IN %s",
            (tuple(self.ids),),
        )
        used = {row[0] for row in self.env.cr.fetchall()}
        keep = self.filtered(lambda t: t.id in used)
        if keep:
            keep.write({"active": False})
        return super(CloudJobType, self - keep).unlink()
