"""``/cloud/job/<id>/backup_file/<generation>``: a backup the instance's server serves.

The setting Backup downloads, mode ``server`` (``backup_delivery``,
10-dec-2026): the archive stays on the instance's server, which serves it
under the instance's domain. This route checks, audits and redirects; it
opens no connection to the server and sends no byte of the file, so it
takes milliseconds of a worker, a panel with a single one included.
"""

from markupsafe import escape

from odoo import http
from odoo.http import request

from ..models.backup_delivery import (
    BackupFileRefused,
    authorized_backup_file,
    server_download_url,
)

#: Headers of the redirect: never cached, its address never sent on.
_REDIRECT_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}

#: Look of the expired page: the panel's fonts (loaded from its own
#: ``fonts.css``, with system ones behind them), paper, text and link.
_EXPIRED_STYLE = (
    "body{margin:0;background:#f3f7f4;color:#0e1512;line-height:1.5;"
    "font-family:'Hanken Grotesk',system-ui,-apple-system,'Segoe UI',"
    "Roboto,sans-serif}"
    "main{max-width:40rem;margin:4rem auto;padding:0 1rem}"
    "h1{font-family:'Space Grotesk','Hanken Grotesk',system-ui,sans-serif;"
    "font-size:1.5rem;line-height:1.25;margin:0 0 .75rem}"
    "p{margin:0 0 1rem}a{color:#0c7a55}"
)


class BackupFile(http.Controller):
    """Hand out the address of a backup the instance's server serves."""

    @http.route(
        "/cloud/job/<int:job_id>/backup_file/<string:generation>",
        type="http",
        auth="user",
        methods=["GET"],
    )
    def backup_file(self, job_id, generation, **_kwargs):
        """Redirect to the backup *generation* of job *job_id*, once checked.

        The one check of every way out (``authorized_backup_file``), as
        the user and before anything is read as the superuser: an internal
        user who is Developer or more now, the job and its instance read
        as the user, a finished download, and that delivery's attachment.
        Then a row in the audit log and a 302 to the instance's server,
        whose address carries the credential: it is in no other place of
        the answer, nor in the audit. An expired backup answers 410 with a
        page that says so; any other refusal, 404. A ``HEAD``, which the
        routing accepts with a ``GET``, is refused (405), as the agents'
        link does.

        :param int job_id: the job that delivered the backup
        :param str generation: the delivery (attacker-controlled)
        """
        if request.httprequest.method != "GET":
            return request.make_response("", headers=[("Allow", "GET")], status=405)
        try:
            attachment = authorized_backup_file(
                request.env, job_id, generation=generation,
            )
        except BackupFileRefused as refused:
            if refused.status == 410:
                return self._expired()
            return request.not_found()
        job = request.env["cloud.job"].browse(job_id)
        location = server_download_url(request.env, job, attachment)
        request.env["cloud.audit.log"].sudo().create({
            "user_id": request.env.user.id,
            "action": "Backup download link opened",
            "instance_id": job.instance_id.id or False,
            "host_id": job.host_id.id or False,
            "project_id": job.instance_id.project_id.id or False,
            "job_id": job.id,
            "details": attachment.name or "",
        })
        response = request.redirect(location, code=302, local=False)
        # Werkzeug's page repeats the address: only ``Location`` carries it.
        response.set_data(b"")
        for name, value in _REDIRECT_HEADERS.items():
            response.headers[name] = value
        return response

    def _expired(self):
        """Return the page of a backup whose two hours are over (410).

        A small page in the panel's own look (its fonts, which the panel
        serves, and its colours), in the user's language, with the title
        and heading that say what happened, the sentence that tells what
        to do, and a link back to the panel. Always 410 and never cached.

        :rtype: werkzeug.wrappers.Response
        """
        env = request.env
        title = env._("Download expired")
        text = env._(
            "This download has expired. Ask for the backup again from the "
            "instance's Backups tab."
        )
        back = env._("Back to the panel")
        lang = (env.lang or "en_US").replace("_", "-")
        body = (
            f'<!DOCTYPE html><html lang="{escape(lang)}"><head>'
            '<meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{escape(title)}</title>"
            '<link rel="icon" type="image/svg+xml" '
            'href="/incubacloud/static/src/img/icon-solid.svg">'
            '<link rel="stylesheet" href="/incubacloud/static/fonts/fonts.css">'
            f"<style>{_EXPIRED_STYLE}</style></head>"
            f"<body><main><h1>{escape(title)}</h1><p>{escape(text)}</p>"
            f'<p><a href="/cloud">{escape(back)}</a></p></main></body></html>'
        )
        return request.make_response(
            body,
            headers=[
                ("Content-Type", "text/html; charset=utf-8"),
                ("Cache-Control", "no-store"),
            ],
            status=410,
        )
