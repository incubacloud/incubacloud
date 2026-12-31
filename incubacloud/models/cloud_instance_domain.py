import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.translate import LazyTranslate

_lt = LazyTranslate(__name__)

# RFC 1123-style hostname: each label is 1-63 chars, starts/ends with
# alphanumeric, may contain hyphens. Labels separated by dots. Whole
# string lowercase. This regex is the primary defense against SQL/shell
# injection through the hostname value (it flows into psql -c "..." via
# _base_url() in deploy/rebuild executors). With this constraint the
# hostname can never contain quotes, dollars, backticks, semicolons or
# whitespace — values that would break either the SQL or the wrapping
# shell command.
_HOSTNAME_RE = re.compile(
    r'^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'
    r'(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$'
)


def normalize_hostname(value):
    """Return *value* as a domain is kept: lowercase, no spaces around it.

    A host name reads the same in any case, for a browser and for the
    host's proxy alike, so one name has one spelling here.

    :param value: the name as typed; an empty value comes back as it is
    """
    return str(value).strip().lower() if value else value


class CloudInstanceDomain(models.Model):
    _name = 'cloud.instance.domain'
    _description = 'Instance Domain'
    _order = 'sequence, id'

    instance_id = fields.Many2one(
        'cloud.instance', required=True, ondelete='cascade', index=True,
    )
    hostname = fields.Char(required=True)
    redirect_to = fields.Char(
        help='Redirect this hostname to another (e.g. example.com → www.example.com)',
    )
    # The explicit options map onto the three shapes doodba's Traefik
    # macro accepts (see macros/_traefik2_labels.yml.jinja): a resolver
    # *name* emits ACME, boolean true serves whatever certificate the
    # host's Traefik already holds, false leaves the router without TLS
    # config. A closed Selection rather than a free Char: the only ACME
    # resolver the hosts define is ``letsencrypt``, and this value flows
    # into the instance's copier answers file, so an open domain would be
    # both a way to break the instance's routing and a needless injection
    # surface.
    #
    # ``auto`` is the default because the right answer is a property of
    # the host, not of the domain: asking a certificate authority only
    # works while the authority can still reach the host, and once a CDN
    # answers for the name it cannot. Leaving that to be maintained by
    # hand means every row has to be revisited whenever a host moves,
    # and the failure for missing one is silent.
    cert_resolver = fields.Selection(
        selection=[
            ('auto', "Automatic (decided by the host)"),
            ('letsencrypt', "Let's Encrypt"),
            ('custom', "Existing certificate (Traefik store)"),
            ('none', "No TLS"),
        ],
        default='auto',
        required=True,
    )
    redirect_permanent = fields.Boolean(
        default=False,
        help="Use a permanent (301) redirect instead of a temporary (302). "
             "Only relevant when Redirect To is set.",
    )
    sequence = fields.Integer(default=10)

    @api.model
    def _with_normalized_names(self, vals):
        """Return *vals* with its host names as they are kept.

        :param dict vals: the values of a create or a write
        :rtype: dict
        """
        return vals | {
            name: normalize_hostname(vals[name])
            for name in ('hostname', 'redirect_to') if name in vals
        }

    @api.model_create_multi
    def create(self, vals_list):
        """Create the domains with their names normalised."""
        return super().create([
            self._with_normalized_names(vals) for vals in vals_list
        ])

    def write(self, vals):
        """Write the names normalised, then check a moved row where it landed.

        The form sends every domain back on every save: a name, or an
        instance, that does not change is not written, so an instance whose
        domain another one holds since before the update to 1.0.267
        (``_normalize_stored_names``) still saves the rest.

        Odoo checks the record rules on the row as it was: one moved to
        another instance is checked again as it is now, so it goes only
        under an instance its writer may write.
        """
        vals = self._with_normalized_names(vals)
        if 'hostname' in vals and all(
            rec.hostname == vals['hostname'] for rec in self
        ):
            del vals['hostname']
        if 'instance_id' in vals and all(
            rec.instance_id.id == vals['instance_id'] for rec in self
        ):
            del vals['instance_id']
        result = super().write(vals)
        if 'instance_id' in vals:
            self.check_access('write')
        return result

    # Value emitted to copier for each explicit Selection option. Kept
    # next to the field so the mapping and the domain can never drift
    # apart. ``auto`` is absent on purpose: it resolves per host, and a
    # constant here would be a second answer able to disagree.
    _CERT_RESOLVER_ANSWERS = {
        'letsencrypt': 'letsencrypt',
        'custom': True,
        'none': False,
    }

    def _cert_resolver_answer(self):
        """Return the ``cert_resolver`` value for this domain's copier entry.

        An explicit choice is honoured as typed — including ``none``,
        which is how somebody turns TLS off for a hostname on purpose.
        ``auto`` asks the host serving this domain, which is the only
        place that knows whether a certificate authority can still reach
        this name and whether the certificate already on disk covers it.

        Falls back to Let's Encrypt for a missing value so a row written
        before the Selection existed still deploys the way it used to.

        :rtype: str | bool
        """
        self.ensure_one()
        choice = self.cert_resolver or 'letsencrypt'
        if choice != 'auto':
            return self._CERT_RESOLVER_ANSWERS.get(choice, 'letsencrypt')
        host = self.instance_id.host_id
        if host and host._router_tls_mode(self.hostname) == 'default':
            return True
        return 'letsencrypt'


    @api.constrains('hostname', 'redirect_to')
    def _check_hostname_format(self):
        for rec in self:
            for field, value in (
                ('hostname', rec.hostname),
                ('redirect_to', rec.redirect_to),
            ):
                # As stored: ``create`` and ``write`` normalise what they
                # are sent, and a default of the context is not sent.
                if value and not _HOSTNAME_RE.fullmatch(value):
                    raise ValidationError(_(
                        "Invalid %(field)s '%(value)s'. Use lowercase letters, "
                        "digits, dots and hyphens only; each label must "
                        "start and end with an alphanumeric character.",
                    ) % {'field': field, 'value': value})

    @api.constrains('hostname', 'instance_id')
    def _check_hostname_unique(self):
        """Refuse a name that another domain of an active instance holds.

        ``cloud.instance.write`` asks it too of the domains of an instance
        that comes back from the archive.

        :raises ValidationError: naming the domain, and the instance that
            holds it when the user may read it
        """
        hostnames = [r.hostname for r in self if r.hostname]
        if not hostnames:
            return
        # Only active instances reserve a domain. A deployed instance that
        # is deleted gets archived (active=False) rather than unlinked, so
        # its domain rows survive; those must not block a new instance from
        # reusing the same hostname. They are judged when it comes back.
        all_with_same = self.search([
            ('hostname', 'in', hostnames),
            ('instance_id.active', '=', True),
        ])
        by_host = {}
        for rec in all_with_same:
            by_host.setdefault(rec.hostname, []).append(rec)
        for hostname, recs in by_host.items():
            if len(recs) > 1:
                other = next(
                    (r for r in recs if r not in self), recs[0],
                )
                # Odoo runs a constraint as superuser: asked as the user.
                if not other.instance_id.sudo(False).has_access('read'):
                    raise ValidationError(_(
                        "Domain '%(hostname)s' is already in use.",
                        hostname=hostname,
                    ))
                raise ValidationError(_(
                    "Domain '%(hostname)s' is already used by instance '%(instance)s'.",
                ) % {'hostname': hostname, 'instance': other.instance_id.name})

    @api.model
    def _normalize_stored_names(self):
        """Normalise the domains stored as they were typed, before 1.0.267.

        Written by SQL: two instances may hold one name in two spellings,
        and the check of a name in use would stop the update. Both keep
        it, as only their owners know whose it is, and an alert for who
        sees every project names them (``_alert_shared_names``).

        :return: the domains changed
        """
        names = ['hostname', 'redirect_to']
        self.flush_model(names)
        changed = self.browse()
        self.env.cr.execute(
            'SELECT id, hostname, redirect_to FROM cloud_instance_domain'
        )
        for row_id, *stored in self.env.cr.fetchall():
            kept = [normalize_hostname(value) for value in stored]
            if kept != stored:
                self.env.cr.execute(
                    'UPDATE cloud_instance_domain'
                    ' SET hostname = %s, redirect_to = %s WHERE id = %s',
                    (*kept, row_id),
                )
                changed |= self.browse(row_id)
        changed.invalidate_recordset(names)
        # The instance's main domain is stored from these.
        changed.modified(names)
        self.env.flush_all()
        self._alert_shared_names()
        return changed

    @api.model
    def _alert_shared_names(self):
        """Raise an alert for each name that several active instances hold.

        About no instance nor project: it names instances of several, so
        it is for who sees them all, from Project Manager up.
        """
        for hostname, rows in self._read_group(
            [('hostname', '!=', False), ('instance_id.active', '=', True)],
            ['hostname'], ['id:recordset'],
            having=[('instance_id:count_distinct', '>', 1)],
        ):
            self.env['cloud.alert'].raise_alert(
                'domain_shared',
                _lt(
                    "The domain %(hostname)s is set on more than one "
                    "instance: %(instances)s. Its requests may reach any of "
                    "them. Remove it, under Networking, from those that "
                    "should not have it, and rebuild them.",
                    hostname=hostname,
                    instances=', '.join(sorted({
                        f'{inst.project_id.name or "—"} / {inst.name}'
                        for inst in rows.instance_id
                    })),
                ),
                key=f'hostname:{hostname}',
            )
