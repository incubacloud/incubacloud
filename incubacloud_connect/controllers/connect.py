# -*- coding: utf-8 -*-
# Python 2 (8.0 to 10.0) as well as 3, and the ``openerp`` package of 8.0
# and 9.0: the module is installed on every series a panel deploys, so it
# keeps to what all of their interpreters and APIs have.
import errno
import importlib
import io
import json
import logging
import os
import time

import werkzeug.utils

# ``openerp`` first: on 8.0 and 9.0, ``import odoo`` finds the source tree's
# ``odoo.py`` launcher instead. From 10.0 on there is no ``openerp``.
try:
    import openerp as odoo
except ImportError:
    import odoo

http = importlib.import_module(odoo.__name__ + '.http')
odoo_api = importlib.import_module(odoo.__name__ + '.api')
odoo_registry = importlib.import_module(odoo.__name__ + '.modules.registry')
request = http.request
Response = http.Response

_logger = logging.getLogger(__name__)

_TOKEN_DIR = '/tmp/ic_tokens'
_TOKEN_TTL = 60  # seconds
_MAJOR = int(odoo.release.version_info[0])

if _MAJOR < 9:
    # 8.0: the session holds a password of its own (``session_password``).
    from ..models.res_users import password_for


class _suppress(object):
    """``contextlib.suppress``, which Python 2 lacks: swallow *exceptions*.

    :param exceptions: the exception classes to swallow.
    """

    def __init__(self, *exceptions):
        self._exceptions = exceptions

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return exc_type is not None and issubclass(exc_type, self._exceptions)


def _registry(db):
    """Return the registry of *db*, the way the series names it.

    ``Registry(db)`` from 10.0 on; ``RegistryManager.get(db)`` before.

    :param str db: the database name.
    """
    if _MAJOR >= 10:
        return odoo_registry.Registry(db)
    return odoo_registry.RegistryManager.get(db)


def _take_token(path):
    """Read the token file at *path* and remove it, whatever it holds.

    :param str path: the token file.
    :returns: its JSON content, or None when there is no such file.
    :raises Exception: when it exists but cannot be read or parsed; the
        file is removed first if that is still possible.
    """
    try:
        with io.open(path, encoding='utf-8') as token_file:
            content = token_file.read()
    except (IOError, OSError) as exc:
        if exc.errno == errno.ENOENT:
            return None
        with _suppress(Exception):
            os.unlink(path)  # noqa: FURB144 — Python 2 has no pathlib
        raise
    try:
        os.unlink(path)  # noqa: FURB144 — Python 2 has no pathlib
    except (IOError, OSError) as exc:
        if exc.errno == errno.ENOENT:
            # Taken by a concurrent request in between: single use.
            return None
        raise
    return json.loads(content)


def _redirect(url):
    """Version-safe redirect (request.redirect exists only in v17+)."""
    if hasattr(request, 'redirect'):
        return request.redirect(url)
    return werkzeug.utils.redirect(url, code=303)


def _renew_sid(session):
    """Give *session* a new sid before it is logged in, as Odoo's login does.

    The sid a browser brings to ``/ic/login`` may belong to a session of
    another user. Logging in on it keeps a sid the browser, or whoever
    set its cookie, chose (session fixation), and the session token
    computed for it comes from ``_compute_session_token``'s cache, keyed
    on the sid alone: a worker that checked the other user's session
    returns that user's token, the other workers compute the right one
    and log the session out.

    Odoo 16 and later rotate a session flagged ``should_rotate`` when
    they save it at the end of the request: the stored session is
    deleted, a new sid drawn and the session token computed for it.
    Odoo 8 to 15 rotate a session flagged ``rotate`` the same way, but
    only 12 to 15 compute the token again, so the sid is renewed here
    as their ``get_response`` does it, and the caller computes the token
    for the new sid.

    :param session: the request's session, not yet logged in as the
        user of the link.
    :returns: whether Odoo computes the session token itself, at save
        time (16 and later).
    :rtype: bool
    """
    if _MAJOR >= 16:
        session.should_rotate = True
        return True
    store = http.root.session_store
    store.delete(session)
    session.sid = store.generate_key()
    session.modified = True
    return False


def _user_context(env, uid, session):
    """Return the session context Odoo's own login gives *uid*.

    The session the link logs in may carry the context of whoever used
    it before (their language, their timezone, their ``uid``): Odoo's
    login replaces it, and so does this, the way each version does.

    - 16 and later (``Session.finalize``; ``odoo.http.session.finalize``
      in 20): ``dict(res.users.context_get())`` as the user, which since
      17 carries ``uid`` itself.
    - 8 to 15 (``OpenERPSession.get_context``): the same with ``uid``
      added and the language passed through the session's
      ``_fix_lang``. 8 and 9 call ``context_get`` the old way, as their
      ``get_context`` does.

    :param env: an environment of the link's database as *uid*.
    :param int uid: the user the link logs in.
    :param session: the request's session, for ``_fix_lang`` (8 to 15).
    :returns: the context to store in the session.
    :rtype: dict
    """
    if _MAJOR < 10:
        context = dict(env.registry['res.users'].context_get(env.cr, uid) or {})
    else:
        context = dict(env['res.users'].context_get() or {})
    if _MAJOR < 16:
        context['uid'] = uid
        fix_lang = getattr(session, '_fix_lang', None)
        if fix_lang:
            fix_lang(context)
    return context


def _is_odoo_administrator(cr, uid):
    """Whether *uid* is Odoo's own administrator in this database.

    The user ``base.user_admin`` names (12.0 on: user 2), else
    ``base.user_root`` (the administrator up to 11.0: user 1), as the
    panel's ``admin_password.sh`` picks whose password it replaces. By name
    and not by id: a database migrated from 11.0 may have an employee as
    user 2. Another user with administration rights is a person with a
    password of their own, never this one.

    :param cr: a cursor of the link's database.
    :param int uid: the user the link logs in.
    :rtype: bool
    """
    for name in ('user_admin', 'user_root'):
        cr.execute(
            "SELECT res_id FROM ir_model_data "
            "WHERE module = 'base' AND model = 'res.users' AND name = %s",
            (name,),
        )
        row = cr.fetchone()
        if row:
            return row[0] == uid
    return False


def _set_identity_check(session, administrator):
    """Leave *session* with the identity check its new user is due.

    From 14.0 on, Odoo asks for the current password before what its
    ``check_identity`` guards (a new password, API keys, two-factor
    authentication, devices), unless the session's ``identity-check-last``
    says it checked it in the last ten minutes. Nobody knows the
    administrator's: the platform replaced the default one with a random one
    it does not keep. So each entry as the administrator counts as that
    check just passed, whatever its password is by now (decision D-291).

    Any other user starts with no check at all: what the session's previous
    user passed (``identity-check-*``) goes, or an employee entered after
    the administrator in the same browser would have theirs. Before 14.0
    nothing reads these keys.

    :param session: the request's session.
    :param bool administrator: whether its new user is Odoo's own
        administrator (``_is_odoo_administrator``).
    """
    for key in [key for key in session if key.startswith('identity-check-')]:
        del session[key]
    if administrator:
        session['identity-check-last'] = time.time()


class IncubaCloudConnectController(http.Controller):

    @http.route(
        '/ic/login',
        type='http',
        auth='none',
        csrf=False,
        methods=['GET'],
    )
    def ic_login(self, t=None, **_kw):
        """Magic-link login — Odoo 8.0 through 20.0 (see ``controllers/__init__``).

        Validates the one-time token written by the IncubaCloud panel,
        then uses Odoo's own session API to authenticate the user and
        redirects to /web.

        Security properties:
        - Token is 32 hex chars (128-bit random) — unforgeable
        - Single use: token file deleted before doing anything
        - 60-second TTL: expired tokens are rejected
        - Token files are 0o600 in a 0o700 directory
        - Every login gets a new session id (``_renew_sid``): none the
          browser brought, logged in or not, is reused
        - Session token is computed by Odoo itself for that new id
          (v9+); v8 has none, and its session holds a signed password
          of its own instead (``models/session_password``)
        - The session's context is the user's own (``_user_context``,
          v8+): nothing of the session's previous user is kept
        - Entered as Odoo's own administrator, and only as it, the
          session counts as one whose password was just checked: for ten
          minutes Odoo does not ask for the current one
          (``_set_identity_check``, v14+). Who it is comes from the
          instance's database, never from the request; the panel asks a
          production for the Manager role to enter as it. Any other user is
          asked as ever, and inherits no check from whoever used the
          browser's session before
        """
        if not t or len(t) != 32 or not all(
            c in '0123456789abcdef' for c in t
        ):
            _logger.warning(
                '/ic/login: malformed token from %s',
                request.httprequest.remote_addr,
            )
            return Response('Invalid request.', status=400)

        token_path = os.path.join(_TOKEN_DIR, t)

        try:
            data = _take_token(token_path)
        except Exception as exc:
            # Removed already by ``_take_token``, if that could be done;
            # if not, its name still opens the link: only the kind of
            # error is written, since an OSError's text names the file.
            _logger.warning(
                '/ic/login: the token could not be read (%s)',
                type(exc).__name__,
            )
            return Response('Invalid or expired token.', status=400)
        if data is None:
            return Response('Invalid or expired token.', status=400)

        if time.time() - data.get('ts', 0) > _TOKEN_TTL:
            return Response('Token expired.', status=400)

        uid = data.get('uid')
        db = data.get('db') or request.db
        if not isinstance(uid, int) or uid <= 0 or not db:
            return Response('Invalid token data.', status=400)

        # Verify user, renew the sid and compute the session token for
        # the new sid using Odoo's own method (v16+: at save time).
        # _compute_session_token exists since v9; v8 gets its session
        # password instead.
        try:
            registry = _registry(db)
            with registry.cursor() as cr:
                env = odoo_api.Environment(cr, odoo.SUPERUSER_ID, {})
                user = env['res.users'].browse(uid)
                if not user.exists() or not user.active:
                    return Response('User not found.', status=400)
                login = user.login
                administrator = _is_odoo_administrator(cr, uid)
                # The user's own language and timezone, not those of
                # whoever used the browser's session before.
                context = _user_context(
                    odoo_api.Environment(cr, uid, {}), uid, request.session,
                )
                session_token = None
                password = password_for(cr, uid) if _MAJOR < 9 else None
                if not _renew_sid(request.session) and hasattr(
                    user, '_compute_session_token',
                ):
                    session_token = user._compute_session_token(
                        request.session.sid
                    )
        except Exception:
            _logger.exception(
                '/ic/login: error setting up session for uid=%s db=%s',
                uid, db,
            )
            return Response('Internal error.', status=500)

        # Forensic marker: the instance's own log is the only place where an
        # IncubaCloud-brokered session is distinguishable from a normal
        # login. One line, invisible to the end user, evidence for the
        # operator if the impersonation is ever questioned.
        _logger.info(
            'IncubaCloud connect-as: session opened for uid=%s (%s) '
            'by panel user %s',
            uid, login, data.get('by') or 'unknown',
        )

        # Populate session — Odoo saves it automatically at response end
        # (v16+ rotating it then and computing its session token).
        request.session['uid'] = uid
        request.session['login'] = login
        request.session['db'] = db
        if session_token is not None:
            request.session['session_token'] = session_token
        if password is not None:
            request.session['password'] = password
        request.session['context'] = context
        _set_identity_check(request.session, administrator)

        # Redirect admins to /odoo (v18+), everyone else to /web
        if _MAJOR >= 18:
            with _suppress(Exception):
                registry = _registry(db)
                with registry.cursor() as cr:
                    env = odoo_api.Environment(cr, uid, {})
                    if env['res.users'].browse(uid).has_group(
                        'base.group_system',
                    ):
                        return _redirect('/odoo')
        return _redirect('/web')
