"""Whether a server can be hardened, as the hardening's own preflight judges.

The recipe (``ansible/playbooks/host_hardening.yml``) refuses, before it
touches anything, a system it does not support and a login that cannot
become root without a password. The dialog that prepares a server asks
the same two questions beforehand, so its "Harden the server" box can be
turned off with the reason instead of queueing a hardening bound to fail.

Free of Odoo on purpose: the systems admitted are read from the
playbook's own variables, and the verdict is a function of what the
server printed, both worth testing on their own.
"""
import yaml

#: What the server is asked: its system, as ``/etc/os-release`` names it,
#: and whether the login is root or can become root without a password.
#: In a subshell, so the file's variables stay there; one ``key=value``
#: per line.
PROBE_COMMAND = (
    "( . /etc/os-release 2>/dev/null;"
    ' printf "id=%s\\nversion=%s\\nname=%s\\n"'
    ' "${ID:-}" "${VERSION_ID:-}" "${PRETTY_NAME:-}" );'
    ' if [ "$(id -u)" = 0 ]; then echo priv=root;'
    " elif sudo -n true 2>/dev/null; then echo priv=sudo;"
    " else echo priv=none; fi"
)


def admitted_systems(playbook_text):
    """Return the systems the hardening playbook admits.

    :param str playbook_text: the playbook's content
    :return: ``(ubuntu_versions, debian_min_major)``, as its variables
        ``supported_ubuntu`` and ``debian_min_major`` say
    :rtype: tuple[tuple[str, ...], int]
    """
    play = yaml.safe_load(playbook_text)[0]
    variables = play["vars"]
    return (
        tuple(str(v) for v in variables["supported_ubuntu"]),
        int(variables["debian_min_major"]),
    )


def parse_probe(stdout):
    """Return what :data:`PROBE_COMMAND` printed, as a dict.

    :param str stdout: the command's output
    :return: ``id``, ``version``, ``name`` and ``priv``, empty when missing
    :rtype: dict
    """
    said = {"id": "", "version": "", "name": "", "priv": ""}
    for line in (stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() in said:
            said[key.strip()] = value.strip()
    return said


def system_admitted(said, ubuntu_versions, debian_min_major):
    """Return whether the system *said* is one the playbook admits.

    As its preflight: Ubuntu at one of the listed versions, or Debian at
    the minimum major version or later. A derivative (another ``ID``)
    and a Debian without a version (testing, sid) are not.

    :param dict said: what :func:`parse_probe` returned
    :param tuple ubuntu_versions: the Ubuntu versions admitted
    :param int debian_min_major: the first Debian major version admitted
    :rtype: bool
    """
    system = said.get("id", "").lower()
    version = said.get("version", "")
    if system == "ubuntu":
        return version in ubuntu_versions
    if system == "debian":
        major = version.split(".", 1)[0]
        return major.isdigit() and int(major) >= debian_min_major
    return False
