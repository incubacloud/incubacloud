"""The host name of an instance's ``backup`` container.

duplicity writes the name of the machine it copies from into every
manifest. Over SFTP the next copy refuses a chain written under another
name ("Backup source host has changed"); over S3 the image puts the name in
the objects' prefixes, so a new name starts a chain the listing and the
retention no longer see beside the old one. The doodba template derives the
name from the instance's first domain (``backup.<first main domain>``), and
a new main domain renamed the container (job 300, 8-dec-2026).

The panel now keeps the name on the instance (``backup_hostname``), written
once, and its override sets it over the template's. An instance that
existed before keeps the name the template rendered for it
(:func:`template_backup_hostname`); a new one takes
:func:`initial_backup_hostname`, which no domain enters.
"""
import re

#: Docker refuses a container host name over 64 bytes (the kernel's
#: ``__NEW_UTS_LEN``); ``deploy.sh cap-hostnames`` cuts longer ones.
HOSTNAME_MAX = 64

#: What a stored ``backup_hostname`` may hold: the template's characters
#: (the domains' and the instance names') and no more than Docker takes.
BACKUP_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,%d}$" % HOSTNAME_MAX)


def cap_hostname(value):
    """Return *value* cut as ``deploy.sh cap-hostnames`` cuts it.

    A value of 64 characters or fewer is kept. A longer one keeps its
    leftmost labels while they fit in 64, the first one cut to 63 when it
    alone is longer, and loses the dots and hyphens left at its end: the
    awk ``shorten`` of the script, which the deploy runs over the template's
    files after copier.

    :param str value: a host name as the template renders it
    :rtype: str
    """
    if len(value) <= HOSTNAME_MAX:
        return value
    parts = value.split(".")
    out = parts[0][:HOSTNAME_MAX - 1]
    for part in parts[1:]:
        if len(out) + 1 + len(part) > HOSTNAME_MAX:
            break
        out = f"{out}.{part}"
    return out.rstrip(".-")


def template_backup_hostname(domains_prod, project_name):
    """Return the host name the template gives the ``backup`` container.

    ``backup.<first main domain>`` when the answers carry production
    domains: the first host of the first group that redirects nowhere and
    has no path prefix (the template's ``first_main_domain``), empty when
    every group redirects. ``backup.<project name>`` with dots as hyphens
    when they carry none. Cut as the deploy cuts it (:func:`cap_hostname`).

    :param list domains_prod: the ``domains_prod`` answer, groups of
        ``{"hosts": [...], "redirect_to": ...}``
    :param str project_name: the ``project_name`` answer
    :rtype: str
    """
    if domains_prod:
        main = next(
            (
                host
                for group in domains_prod
                if not group.get("redirect_to") and not group.get("path_prefixes")
                for host in group.get("hosts") or []
            ),
            "",
        )
        return cap_hostname(f"backup.{main}")
    return initial_backup_hostname(project_name)


def initial_backup_hostname(project_name):
    """Return the host name of a new instance's ``backup`` container.

    ``backup.<project name>``, dots as hyphens, cut as the deploy cuts it:
    what the template renders for an instance without domains, and no
    domain, server or later rename changes it.

    :param str project_name: the instance's ``doodba_project_name``
    :rtype: str
    """
    return cap_hostname("backup." + (project_name or "").replace(".", "-"))
