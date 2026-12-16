"""Whether a name an instance serves has a certificate a browser accepts.

Asked from the panel, never from the server: the server can only say
what its proxy holds, and a stored certificate can still be the wrong
one — another name's, an expired one, one of the staging authority. A
visitor's browser connects by name, sends the name (SNI) and checks the
answer against the authorities it trusts, the name and the dates. The
panel does exactly that (``probe``), with the trust store of its own
system.

The one exception is a server whose Traefik asks Let's Encrypt's staging
authority (``caServer``), which is what QA does with every server it
buys (``tests/e2e/infra.switch_to_acme_staging`` in the root). Its
certificates chain to staging roots no browser trusts, so for that server
alone the staging roots shipped with the module are trusted too
(``staging_roots``). A production server has the line commented and gets
the system's store, nothing more.

When a certificate does not come, Traefik does not ask again by itself:
only a new dynamic configuration (a container of the server started,
stopped or changed, or a file of its dynamic directory) makes it ask for
every name still without one (``watchNewDomains`` in Traefik 2.11's ACME
provider). ``retry_command`` writes such a file, with nothing in it any
router uses.
"""
import re
import shlex
import socket
import ssl
from collections import namedtuple
from datetime import datetime

from odoo.tools import file_path

#: The staging directory of Let's Encrypt, as QA writes it in a server's
#: ``traefik.yml`` (``caServer`` of the ``letsencrypt`` resolver).
STAGING_CA_SERVER = "https://acme-staging-v02.api.letsencrypt.org/directory"

#: Roots of the staging authority, trusted for a server that asks it.
STAGING_ROOTS_FILE = "incubacloud/data/acme_staging_roots.crt"

#: Seconds a handshake may take before the name counts as unreachable.
PROBE_TIMEOUT_S = 10

#: The dynamic document whose change makes Traefik ask again. Its own
#: file, so nothing else the panel writes there is touched. Its name has
#: an underscore, as ``ic_guard.yml``: a module that names files of its
#: own there after something a user chooses cannot take it.
RETRY_FILE = "~/traefik/dynamic/ic_acme_retry.yml"
#: Where it is written first: Traefik reads only ``.yml``, ``.yaml`` and
#: ``.toml`` in the directory, and the rename is atomic.
_RETRY_STAGE = "~/traefik/dynamic/.ic_acme_retry.tmp"

#: How far back the proxy's log is read for what the authority answered.
LOG_SINCE = "40m"
#: Lines of it kept per run, the most recent.
LOG_LINES = 20
#: Characters kept of one line.
LOG_LINE_CHARS = 1000

#: What one handshake found: ``valid``, ``invalid`` (a certificate came
#: and was refused) or ``unreachable`` (no answer to judge), and why.
Probe = namedtuple("Probe", "state detail")

#: Said by Let's Encrypt when a limit refuses the order, not the
#: validation (``urn:ietf:params:acme:error:rateLimited``, HTTP 429).
_RATE_LIMITED_RE = re.compile(
    r"rateLimited|too many (?:certificates|new orders)|\b429\b",
    re.IGNORECASE,
)
#: Its limit on failed validations comes the same way, but what failed is
#: the validation (DNS, a firewall): not told as a rate limit.
_FAILED_VALIDATIONS_RE = re.compile(r"failed authorizations", re.IGNORECASE)
#: The moment Let's Encrypt says to come back, in the text of a refusal:
#: «retry after 2026-12-16 10:23:45 UTC».
_RETRY_AFTER_RE = re.compile(
    r"retry after (\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})",
    re.IGNORECASE,
)


def staging_roots():
    """Return the staging authority's roots, PEM.

    :rtype: str
    """
    with open(file_path(STAGING_ROOTS_FILE), encoding="ascii") as handle:
        return handle.read()


def asks_staging(traefik_yml):
    """Whether a server's Traefik asks Let's Encrypt's staging authority.

    Only the exact staging directory counts: any other value, a commented
    line (every production server's) or no ``traefik.yml`` at all is the
    production authority, judged against the system's trust store.

    :param str traefik_yml: the server's ``traefik.yml``
    :rtype: bool
    """
    # Imported here: ``cloud_host_direct`` imports models of the module.
    from .cloud_host_direct import _letsencrypt_value

    return _letsencrypt_value(traefik_yml or "", "caServer") == STAGING_CA_SERVER


def probe(hostname, cadata=None, port=443, timeout=PROBE_TIMEOUT_S):
    """Connect to *hostname* as a browser would and judge its certificate.

    By name, through the panel's own resolver, with the name in the
    handshake: what a visitor reaches, a CDN in front included. The
    default context checks the chain against the system's authorities,
    the name and the dates; *cadata* adds authorities to that store.

    Blocking: an executor runs it in a thread.

    :param str hostname: the name the instance serves
    :param str cadata: PEM of extra authorities to trust, or None
    :param int port: the HTTPS port
    :param int timeout: seconds for the connection and the handshake
    :rtype: Probe
    """
    context = ssl.create_default_context()
    if cadata:
        context.load_verify_locations(cadata=cadata)
    try:
        with socket.create_connection((hostname, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=hostname) as tls:
                cert = tls.getpeercert() or {}
    except ssl.SSLCertVerificationError as exc:
        return Probe("invalid", exc.verify_message or str(exc))
    except (OSError, ssl.SSLError) as exc:
        return Probe("unreachable", str(exc) or type(exc).__name__)
    issuer = dict(pair[0] for pair in cert.get("issuer", ()) if pair)
    by = issuer.get("organizationName") or issuer.get("commonName") or "?"
    return Probe("valid", f"issued by {by}, valid until {cert.get('notAfter')}")


def retry_command(stamp):
    """Return the command that makes the server's Traefik ask again.

    Writes a middleware no router uses, carrying *stamp*: the document
    differs from the last one, so Traefik takes it as a new dynamic
    configuration and its ACME provider asks for every name it serves
    without a certificate. Never fails the caller's run: a server where
    it cannot be written answers with a non-zero status, which is said.

    :param str stamp: a value unique to this retry (a timestamp)
    :rtype: str
    """
    document = (
        "# Auto-generated by IncubaCloud. Do not edit by hand.\n"
        "# Rewritten to make Traefik ask its certificate authority again\n"
        "# for the names still without a certificate. Unused by routers.\n"
        "http:\n"
        "  middlewares:\n"
        "    ic-acme-retry:\n"
        "      headers:\n"
        "        customResponseHeaders:\n"
        f'          X-Ic-Acme-Retry: "{stamp}"\n'
    )
    return (
        f"printf '%s' {shlex.quote(document)} > {_RETRY_STAGE}"
        f" && mv -f {_RETRY_STAGE} {RETRY_FILE}"
    )


def acme_log_command(names):
    """Return the command printing the proxy's recent ACME lines for *names*.

    Traefik writes the authority's answer to a failed order in its own
    log (``Unable to obtain ACME certificate for domains …``), which is
    the only place it is kept. Read through compose, as the certificate
    store is (``acme_store``). Exits 0 when nothing matches.

    :param names: the hostnames to look for
    :rtype: str
    """
    patterns = " ".join(f"-e {shlex.quote(name)}" for name in names)
    return (
        "cd ~/traefik && docker compose -p inverseproxy -f inverseproxy.yaml"
        f" logs --no-color --no-log-prefix --since {LOG_SINCE} proxy 2>&1"
        f" | grep -i acme | grep -F {patterns} | tail -n {LOG_LINES} || true"
    )


def read_answer(lines):
    """Return what the authority answered, from the proxy's ACME lines.

    :param lines: the lines of ``acme_log_command``, oldest first
    :return: ``(rate_limited, retry_after, last_line)``: whether a limit
        refused the order, the naive UTC datetime it says to come back
        at (or None), and the most recent line (or ``''``)
    :rtype: tuple
    """
    lines = [line[:LOG_LINE_CHARS] for line in lines if line.strip()]
    if not lines:
        return False, None, ""
    last = lines[-1]
    rate_limited = bool(
        _RATE_LIMITED_RE.search(last) and not _FAILED_VALIDATIONS_RE.search(last)
    )
    retry_after = None
    match = _RETRY_AFTER_RE.search(last)
    if match:
        try:
            retry_after = datetime.fromisoformat(f"{match[1]} {match[2]}")
        except ValueError:
            retry_after = None
    return rate_limited, retry_after, last
