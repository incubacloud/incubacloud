import itertools
import re
import unicodedata

from psycopg2 import IntegrityError

from odoo import api, fields, models, _
from odoo.fields import Domain
from odoo.tools import SQL, Query, mute_logger
from odoo.exceptions import AccessError, UserError, ValidationError

from . import _odoo_versions
from ._odoo_versions import ODOO_VERSION_SELECTION
from ._repo_requirements import check_odoo_pins, without_unchanged_pin
from .cloud_security_mixin import defaults_as_sent


def _slugify(name):
    """Convert a name to a safe remote folder identifier (lowercase, hyphens)."""
    slug = re.sub(r'[^a-z0-9]+', '-', (name or '').lower().strip())
    return slug.strip('-') or 'project'


# remote_folder fluye a paths remotos (~/{folder}/{instance}) y a
# COMPOSE_PROJECT_NAME. Mismo regex que cloud.instance.name — lowercase
# alnum + [_-], 1-63 chars — para bloquear command injection si un user
# sobrescribe el valor computed.
_REMOTE_FOLDER_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,62}$')
_REMOTE_FOLDER_MAX = 63
#: The longest folder derived from a project's name, its number included
#: (2-dec-2026). The folder starts the name of each instance's database
#: host, ``<folder>-<instance>-19-0-prod-db``, one DNS label of 63 at most
#: (``cloud.instance._db_host_label``): on 19.0 the folder and the
#: instance's name share 49 characters, and a folder of 63 left none.
#: With 30, an instance's name has 19 left. A folder chosen by hand keeps
#: its 63, and folders derived before are left as they are.
_DERIVED_REMOTE_FOLDER_MAX = 30
#: What opens a Jinja expression, statement or comment: a project's name
#: holds none of them (``_check_name_is_plain_text``).
_TEMPLATE_OPENERS = ('{{', '{%', '{#')
#: Name of the unique index behind ``_remote_folder_uniq``.
_REMOTE_FOLDER_INDEX = 'cloud_project_remote_folder_uniq'

#: The directories the platform keeps in the home of every host's account:
#: the proxy's routes and certificates, the shared egress whitelist, the
#: instances a module on top keeps in reserve, the observability agents
#: and the central stack. A
#: project's instances live in ``~/<remote folder>/<name>``: a project
#: whose folder were one of these would deploy into, and tear down, the
#: platform's own files. A layer that derives folders from names of its
#: own refuses them there too.
RESERVED_REMOTE_FOLDERS = frozenset({
    'traefik', 'globalwhitelist', 'incubacloud', 'observability',
    'observability-central',
})


class CloudProject(models.Model):
    _name = 'cloud.project'
    _inherit = [
        'cloud.security.mixin',
        'cloud.audit.tracked.mixin',
        'cloud.pip.provenance.mixin',
    ]
    _description = 'Cloud Project'

    # Not translatable (1.0.242): its folder is derived from it and it
    # labels its instances' metrics, whatever language a job runs in.
    name = fields.Char(
        required=True,
    )
    # One folder per project, whatever its case: the directories of the
    # instances on a host are named after it, so two projects with one
    # would remove and overwrite each other's. Every row is covered, an
    # archived one too if the model ever gets the flag; no folder is no
    # claim. The message is a plain string on purpose: it is reflected
    # into ``ir.model.constraint.message`` and translated from there.
    _remote_folder_uniq = models.UniqueIndex(
        "(lower(remote_folder)) WHERE remote_folder IS NOT NULL AND remote_folder <> ''",
        "The remote folder of a project must be unique, whatever its case: "
        "the directories of its instances on the hosts are named after it. "
        "Choose another remote folder.",
    )

    remote_folder = fields.Char(
        string='Remote Folder',
        compute='_compute_remote_folder',
        store=True,
        readonly=False,
        help='Folder name used on remote hosts: ~/remote_folder/instance_name/. '
             'Auto-generated from the project name; can be overridden.',
    )
    description = fields.Text(
        string='Description',
        translate=True,
    )
    tag_ids = fields.Many2many(
        comodel_name='cloud.tag',
        relation='cloud_project_tag_rel',
        column1='project_id',
        column2='tag_id',
        string='Tags',
    )
    member_ids = fields.Many2many(
        comodel_name='res.users',
        relation='cloud_project_member_rel',
        column1='project_id',
        column2='user_id',
        string='Members',
        help='Users assigned to this project. Stakeholders and Consultants '
             'can only see projects they are members of.',
    )
    instance_ids = fields.One2many(
        comodel_name='cloud.instance',
        inverse_name='project_id',
        string='Instances',
    )
    repo_ids = fields.One2many(
        comodel_name='cloud.project.repo',
        inverse_name='project_id',
        string='Repositories',
    )
    project_author = fields.Char(
        string='Project Author',
        default='IncubaCloud',
    )
    project_license = fields.Selection(
        selection=[
            ('no_license',      'No license'),
            ('Apache-2.0',      'Apache 2.0'),
            ('BSL-1.0',         'Boost Software License 1.0'),
            ('AGPL-3.0-or-later', 'GNU AGPL 3.0 or later'),
            ('LGPL-3.0-or-later', 'GNU LGPL 3.0 or later'),
            ('MIT',             'MIT'),
            ('OEEL-1.0',        'Odoo Enterprise Edition License v1.0'),
            ('OPL-1.0',         'Odoo Proprietary License v1.0'),
        ],
        string='License',
        default='BSL-1.0',
    )
    # A new project gets the newest series this panel offers.
    odoo_version = fields.Selection(
        selection=ODOO_VERSION_SELECTION,
        string='Odoo Version',
        default=_odoo_versions.new_record_default,
        required=True,
    )

    odoo_commit_sha = fields.Char(
        string='Pinned Odoo Commit',
        help=(
            'When set, the Odoo core repository is frozen to this exact'
            ' commit SHA instead of following the branch tip.'
        ),
    )

    pip_dependencies = fields.Text(
        string='Python Dependencies',
        default=(
            'git+https://github.com/OCA/openupgradelib.git@master\n'
            'unicodecsv\n'
            'unidecode\n'
        ),
        help='Contents written to odoo/custom/dependencies/pip.txt on deploy.',
    )
    apt_dependencies = fields.Text(
        string='System (APT) Dependencies',
        help='Contents written to odoo/custom/dependencies/apt.txt on deploy.',
    )

    odoo_initial_lang = fields.Many2one(
        comodel_name='res.lang',
        string='Initial Language',
        help='Default language installed when deploying instances in this project.',
    )
    backup_backend_id = fields.Many2one(
        comodel_name='cloud.backup.backend',
        string='Backup Destination',
        help='Default backup destination for all production instances in this project.',
    )
    pr_reviews_enabled = fields.Boolean(
        string='Auto-create PR preview instances',
        # Opt-in: a preview is an instance nobody asked for by name,
        # carrying a copy of production data. Existing projects keep
        # whatever they have stored; only new ones start switched off.
        default=False,
        help='When enabled, opening a PR on a repo configured in the '
             'production instance automatically creates a staging preview '
             'instance with the PR branch and a clone of prod data.',
    )

    status = fields.Selection(
        selection=[
            ('ok', 'OK'),
            ('warning', 'Warning'),
            ('error', 'Error'),
        ],
        string='Status',
        compute='_compute_status',
        store=True,
    )

    @api.depends('name')
    def _compute_remote_folder(self):
        for project in self:
            if not project.remote_folder:
                folder = _slugify(project.name or '')
                project.remote_folder = (
                    folder[:_DERIVED_REMOTE_FOLDER_MAX].rstrip('-') or 'project'
                )

    @api.constrains('odoo_version')
    def _check_series_may_be_chosen(self):
        """A series the panel does not offer is chosen by an administrator only.

        The pickers only show offered series, but the value also arrives
        by RPC and by import; see ``_odoo_versions.may_choose``. The
        refusal lists the series the panel offers.
        """
        pin = _odoo_versions.pinned_template_ref(self.env)
        for project in self:
            if project.odoo_version and not _odoo_versions.may_choose(
                project.odoo_version, self.env.user, pin,
            ):
                offered = _("This panel offers: %s.", ", ".join(
                    _odoo_versions.offered_versions(pin),
                ))
                # Offered, but not by this panel: its pin is too old.
                if _odoo_versions.card(project.odoo_version)["offered"]:
                    raise ValidationError(_(
                        "Odoo %(version)s is not offered on this panel.",
                        version=project.odoo_version,
                    ) + " " + offered)
                raise ValidationError(_(
                    "Odoo %(version)s is not offered yet.",
                    version=project.odoo_version,
                ) + " " + offered)

    @api.constrains('odoo_commit_sha')
    def _check_odoo_commit_sha(self):
        """Odoo's pin is a commit (``check_odoo_pins``)."""
        check_odoo_pins(self)

    @api.constrains('name')
    def _check_name_is_plain_text(self):
        """Keep a project's name to one line of plain text.

        The name labels its instances' metrics in the host's scrape
        configuration, which a playbook writes: no template opener
        (``{{``, ``{%``, ``{#``), and no control, format or line-separator
        character besides the space. Quotes and backslashes are text: the
        playbook writes the label through ``to_json``.

        :raises ValidationError: when the name holds one of them.
        """
        for project in self:
            name = project.name or ''
            if any(opener in name for opener in _TEMPLATE_OPENERS) or any(
                ch != ' ' and unicodedata.category(ch)[0] in 'CZ'
                for ch in name
            ):
                raise ValidationError(_(
                    "A project name cannot contain '{{', '{%', '{#' or "
                    "invisible or control characters."
                ))

    @api.constrains('remote_folder')
    def _check_remote_folder_shell_safe(self):
        for p in self:
            self._check_remote_folder_shape(p.remote_folder)

    @api.constrains('remote_folder')
    def _check_instances_db_host_label(self):
        """Refuse a remote folder that makes an instance's database host
        longer than a DNS label.

        The folder is part of the name the template gives each instance's
        database host (``cloud.instance._db_host_label``). Archived
        instances are left out: a job that builds one again fails on the
        same check before it starts.

        :raise ValidationError: when one of the project's instances would
            have such a host
        """
        # Every active instance, whoever writes the folder and from
        # whichever context.
        projects = self.sudo().with_context(active_test=True)
        projects.instance_ids._check_db_host_label()

    @api.model
    def _check_remote_folder_shape(self, folder):
        """Refuse a remote folder that is not one safe path segment.

        The whole value must match, a line break at its end included:
        the folder is a segment of the paths of the commands run on the
        hosts.

        :param str folder: the folder the project would have; empty is
            no folder
        :raises ValidationError: when it is malformed
        """
        if folder and not _REMOTE_FOLDER_RE.fullmatch(folder):
            raise ValidationError(_(
                "Remote folder '%(folder)s' is invalid. It must start "
                "with a lowercase letter or digit and contain only "
                "lowercase letters, digits, hyphens and underscores "
                "(max 63 chars).",
                folder=folder,
            ))

    # Fields tracked in the audit log when changed
    _AUDIT_TRACKED_FIELDS = frozenset({
        'name', 'odoo_version', 'backup_backend_id',
        'pr_reviews_enabled', 'member_ids',
    })

    @api.model_create_multi
    def create(self, vals_list):
        self._check_can_create_project()
        # The defaults the caller chose are checked as what they send.
        self = defaults_as_sent(self, vals_list)
        derived = False
        for vals in vals_list:
            self._check_backup_backend_choice(vals)
            folder = vals.get('remote_folder') or _slugify(vals.get('name') or '')
            self._check_remote_folder_not_reserved(folder)
            if 'remote_folder' not in vals:
                # Derived from the name: not a choice, so it never
                # collides; it takes a number (see below).
                derived = True
            else:
                self._check_remote_folder_free(vals['remote_folder'])
        if not derived:
            return super().create(vals_list)
        # A derived folder is the first free one of ``_derived_remote_folders``.
        # Two requests racing for it both see it free (the snapshot of a
        # transaction does not show what the other commits): the later one
        # meets the unique index, and its create is tried again, in a
        # savepoint, with the next candidate.
        projects = self.browse()
        for vals in vals_list:
            if 'remote_folder' in vals:
                projects |= super().create([vals])
                continue
            for folder in self._derived_remote_folders(vals.get('name')):
                try:
                    with mute_logger('odoo.sql_db'), self.env.cr.savepoint():
                        projects |= super().create(
                            [vals | {'remote_folder': folder}],
                        )
                except IntegrityError as error:
                    if error.diag.constraint_name != _REMOTE_FOLDER_INDEX:
                        raise
                    continue
                break
        return projects

    @api.model
    def _derived_remote_folders(self, name):
        """Yield, in order, the folders a project of this name could take that are free.

        The slug of the name first, then ``<slug>-2``, ``<slug>-3``…,
        shortened to ``_DERIVED_REMOTE_FOLDER_MAX`` with the number. Each is checked as a folder
        is where it is set (shape, platform directories) and against the
        folders the database shows taken, whatever their case. The caller
        takes the first and goes on to the next if the insert is refused.

        :param str name: the project's name
        :raises ValidationError: when the slug is malformed or reserved:
            the name is refused, not numbered
        """
        base = _slugify(name)
        self._check_remote_folder_not_reserved(base)
        for number in itertools.count(1):
            suffix = '' if number == 1 else '-%d' % number
            # Cut where it would end in a hyphen, it ends before it.
            head = base[:_DERIVED_REMOTE_FOLDER_MAX - len(suffix)].rstrip('-')
            folder = (head or 'project') + suffix
            self._check_remote_folder_not_reserved(folder)
            if not self._remote_folder_is_taken(folder):
                yield folder

    @api.model
    def _check_remote_folder_not_reserved(self, folder):
        """Refuse a remote folder the platform keeps for itself on every host.

        Checked where a folder is set — at a create, from the name when
        none is given, as ``_compute_remote_folder`` derives it, and at a
        write — and not as a constraint: a constraint runs again whenever
        the name is written, and the one project of a panel that predates
        this rule could no longer be saved. Applies to everyone, the
        platform included (``RESERVED_REMOTE_FOLDERS``).

        :param str folder: the folder the project would have
        :raises ValidationError: when it is malformed, checked first, or
            reserved
        """
        self._check_remote_folder_shape(folder)
        if folder in RESERVED_REMOTE_FOLDERS:
            raise ValidationError(_(
                "Remote folder '%(folder)s' is reserved for the platform's "
                "own files on every host. Choose another name or remote "
                "folder.",
                folder=folder,
            ))

    def _check_remote_folder_free(self, folder):
        """Refuse a remote folder another project already has.

        Compared without regard to case and over every project, through
        SQL: the caller may not see the project that holds it, and an
        archived one holds it still. The holder is not named. Checked
        where a folder is set, as ``_check_remote_folder_not_reserved``
        is; the unique index behind it (``_remote_folder_uniq``) catches
        what skips that — one folder written to several projects at once.

        :param str folder: the folder the project would have; empty is no
            folder
        :raises ValidationError: when another project has it
        """
        if folder and self._remote_folder_is_taken(folder):
            raise ValidationError(_(
                "Remote folder '%(folder)s' is already used by another "
                "project. The directories of its instances on the hosts are "
                "named after it. Choose another name or remote folder.",
                folder=folder,
            ))

    def _remote_folder_is_taken(self, folder):
        """Tell whether a project other than ``self`` has this remote folder.

        Compared without regard to case and over every project, through
        SQL: the caller may not see the project that holds it, and an
        archived one holds it still.

        :param str folder: the folder to look for
        :returns: True when another project has it
        """
        self.env['cloud.project'].flush_model(['remote_folder'])
        self.env.cr.execute(
            "SELECT 1 FROM cloud_project "
            "WHERE lower(remote_folder) = lower(%s) AND id != ALL(%s) LIMIT 1",
            [folder, self.ids or [0]],
        )
        return bool(self.env.cr.fetchone())

    def _check_backup_backend_choice(self, vals):
        """Refuse choosing where a project's backups are kept below Developer.

        The project's backend is where its instances' backups go unless
        an instance names its own: backups are a developer's, as they are
        on the instance (``cloud.instance._check_guarded_vals``). Saved as
        it is, or empty on a new project, it is no choice.

        :param dict vals: the values of the create, or of the write of
            ``self``
        :raises AccessError: when a caller below Developer changes it
        """
        if (
            self.env.su
            or 'backup_backend_id' not in vals
            or self._has_cloud_group('group_cloud_developer')
        ):
            return
        backend = vals['backup_backend_id'] or False
        if any(p.backup_backend_id.id != backend for p in self) or (
            not self and backend
        ):
            raise AccessError(_(
                "Only a Developer or an Administrator may choose where "
                "backups are kept.",
            ))

    def unlink(self):
        self._check_can_delete_project()
        # A project can only be dropped once none of its instances still
        # live on a host: a deployed (or in-flight) instance must be
        # taken off its host first, or deleting the project would orphan
        # the remote stack. The instance-level unlink guard enforces the
        # same rule on the cascade; checking here gives a clearer message
        # and covers archived-but-deployed instances too.
        on_host = self.with_context(active_test=False).instance_ids.filtered(
            lambda i: i.state != 'draft'
        )
        if on_host:
            raise UserError(
                _(
                    "Cannot delete a project whose instance(s) are still on "
                    "a host: %(names)s. Remove them from their hosts first.",
                    names=", ".join(on_host.mapped("name")),
                )
            )
        return super().unlink()

    def _audit_target_vals(self):
        """Point 'Config changed' audit rows at this project."""
        self.ensure_one()
        return {'project_id': self.id}

    def _check_remote_folder_kept(self, folder):
        """Refuse another folder while a deployed instance's directory is in it.

        ``cloud.instance.get_remote_dir`` is computed from the folder and
        nothing moves the directory on the server: the panel would look for
        the instance where it is not
        (``cloud.instance._deployed_change_refusal``). An instance with a
        directory of its own (``custom_remote_dir``), one still a draft and
        one archived have nothing there. A project without a folder counts
        too: its instances are in the default one, and its rename would
        choose another.

        :param folder: the folder to be written
        :raises UserError: naming the project and the instances
        """
        for project in self:
            if (folder or '') == (project.remote_folder or ''):
                continue
            # sudo: every instance there counts, the caller's or not.
            deployed = self.env['cloud.instance'].sudo().with_context(
                active_test=False,
            ).search([
                ('project_id', '=', project.id),
                ('state', '!=', 'draft'),
                ('custom_remote_dir', 'in', (False, '')),
            ])
            if deployed:
                raise UserError(_(
                    "The remote folder of the project %(project)s cannot change "
                    "while it has deployed instances, whose directories on "
                    "their servers are in it: %(instances)s.",
                    project=project.name,
                    instances=", ".join(deployed.mapped('name')),
                ))

    def write(self, vals):
        # A project without a folder takes one from its new name
        # (``_compute_remote_folder``): that rename chooses the folder,
        # and is checked below as choosing it.
        bare = self.filtered(lambda p: not p.remote_folder)
        derived = False
        if 'name' in vals and 'remote_folder' not in vals and bare:
            if bare != self:
                return (self - bare).write(vals) and bare.write(vals)
            if len(self) > 1:
                # One name, but each project needs a folder of its own.
                return all([project.write(vals) for project in self])
            vals = vals | {'remote_folder': _slugify(vals['name'] or '')}
            derived = True
        self._check_backup_backend_choice(vals)
        if 'remote_folder' in vals:
            for project in self:
                # Emptied, it is derived again from the name.
                self._check_remote_folder_not_reserved(
                    vals['remote_folder']
                    or _slugify(vals.get('name') or project.name or ''),
                )
        # The directories of a project's instances are named after its
        # remote folder (``cloud.instance.get_remote_dir``): renamed to
        # another project's, a teardown would remove that project's
        # instances, and a deploy write into them. An administrator's.
        if (
            'remote_folder' in vals
            and not self.env.su
            and any(p.remote_folder != vals['remote_folder'] for p in self)
            and not self._has_cloud_group('group_cloud_manager')
        ):
            raise AccessError(_(
                "Only an Administrator may change a project's remote "
                "folder: the directories of its instances on their hosts "
                "are named after it.",
            ))
        if 'remote_folder' in vals:
            self._check_remote_folder_kept(vals['remote_folder'])
        # After the Administrator's gate: a caller refused that does not
        # learn which folders are taken.
        if derived:
            # Chosen by the rename, from the name: numbered when taken.
            vals = vals | {'remote_folder': next(
                self._derived_remote_folders(vals['name']),
            )}
        if 'remote_folder' in vals:
            for project in self:
                project._check_remote_folder_free(
                    vals['remote_folder']
                    or _slugify(vals.get('name') or project.name or ''),
                )
        # A form sends the series back on every save: unchanged, it is
        # not a choice for ``_check_series_may_be_chosen`` to judge.
        vals = without_unchanged_pin(
            self, _odoo_versions.without_unchanged_series(self, vals),
        )
        changed, old_snap = self._audit_snapshot(vals)
        # The instances' computed backup paths are under the folder:
        # moved, they must not land on one another instance holds.
        folder_moved = self.filtered(lambda p: (
            'remote_folder' in vals and p.remote_folder != vals['remote_folder']
        ))
        result = super().write(vals)
        folder_moved.instance_ids._claim_own_backup_path()
        self._audit_log_changes(changed, old_snap)
        return result

    @api.depends('instance_ids.status')
    def _compute_status(self):
        for project in self:
            if any(
                instance.status == 'error'
                for instance in project.instance_ids
            ):
                project.status = 'error'
            elif any(
                instance.status == 'warning'
                for instance in project.instance_ids
            ):
                project.status = 'warning'
            else:
                project.status = 'ok'
