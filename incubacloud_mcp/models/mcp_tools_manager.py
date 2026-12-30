"""Server and monitoring tools: a manager's. Credentials stay in the panel."""

from odoo import api, models
from odoo.exceptions import UserError

from ..protocol.tool_spec import ToolSpec, boolean, integer, obj, record_id, string
from .mcp_catalog import tool_policies
from .mcp_tools_settings import normalized_setting

_MANAGER = "group_cloud_manager"

_HOST = record_id("The server.")
#: The fields a new server cannot be created without.
_HOST_REQUIRED = ("name", "ip_address", "user", "wildcard_domain")
_HOST_VALS = {
    **obj(
        {
            "name": string("The server's name."),
            "ip_address": string("The address the panel reaches it by SSH at."),
            "user": string("The SSH user the panel logs in as."),
            "port": integer("The SSH port; 22 by default.", minimum=1, maximum=65535),
            "wildcard_domain": string(
                "The domain its instances are served under, as *.example.com."
            ),
            "login_type": string(
                "How the panel logs in; ssh_key by default, with a key the "
                "panel generates.",
                enum=("ssh_key", "password"),
            ),
        },
        additional=True,
    ),
    "description": "Server fields as the panel's form sends them; a new server "
    "needs name, ip_address, user and wildcard_domain. Passwords and keys are "
    "refused: the panel generates a new server's SSH key, and the user sets "
    "other credentials in the panel.",
}

TOOLS = (
    ToolSpec(
        "manage_host",
        "Create a server (vals), change one (host_id and vals), give a key "
        "server without a key one (host_id and generate_key=true), rotate the "
        "key it has (host_id and rotate_key=true), or set up its egress "
        "whitelist (host_id and setup_whitelist=true). A new key server gets "
        "an SSH key the panel generates: the answer gives its public half "
        "(ssh_public_key) and the next steps. A rotation queues a job and "
        "answers its job_id; follow it with get_job. The proxies it trusts "
        "for client addresses (trusted_proxy_ranges) change, its security "
        "logs stop (security_logs_enabled false), and its key is rotated, "
        "only with the user's approval.",
        _MANAGER,
        obj(
            {
                "host_id": _HOST,
                "vals": _HOST_VALS,
                "generate_key": boolean(
                    "Generate the SSH key of a key server that has none; a "
                    "key in use is rotated with rotate_key."
                ),
                "rotate_key": boolean(
                    "Replace the SSH key the panel signs in to the server with, "
                    "on the server and in the panel."
                ),
                "setup_whitelist": boolean("Set up the server's whitelist."),
            }
        ),
        handler="_tool_manage_host",
        confirm="conditional",
        requires=(
            "to create, name, ip_address, user and wildcard_domain; for a "
            "server's password or its own key, the user in the panel; for "
            "setup_whitelist, a server already set up; for rotate_key, a key "
            "server the panel reaches with a trusted host key."
        ),
    ),
    ToolSpec(
        "harden_host",
        "Check what hardening would change on a server, or apply it (apply=true), "
        "optionally followed by its full setup where the server needs one: not "
        "set up, not compatible, with saved settings not applied, or never "
        "hardened before.",
        _MANAGER,
        obj(
            {
                "host_id": _HOST,
                "apply": boolean("Apply instead of checking."),
                "chain_full_setup": boolean("Run the full setup after it."),
            },
            required=("host_id",),
        ),
        handler="_tool_harden_host",
        # Applying queues host_hardening, and full_setup when chained: both
        # ask through run_host_action and retry_job (_confirm_harden_host).
        confirm="conditional",
        requires=(
            "a server the panel reaches by SSH with a trusted key "
            "(trust_host_key); apply after a preflight that found nothing "
            "blocking."
        ),
    ),
    ToolSpec(
        "browse_host_dir",
        "List a directory of a server, to find an instance to import.",
        _MANAGER,
        obj(
            {
                "host_id": _HOST,
                "path": string("The directory; ~ by default.", max_length=500),
            },
            required=("host_id",),
        ),
        route="/cloud/browse_host_dir",
        read_only=True,
        untrusted=True,
    ),
    ToolSpec(
        "import_host_instance",
        "Import an instance that already runs on a server.",
        _MANAGER,
        obj(
            {"host_id": _HOST, "path": string("Its directory.", max_length=500)},
            required=("host_id", "path"),
        ),
        route="/cloud/import_host_instance",
        requires="a directory found with browse_host_dir holding a Doodba instance.",
    ),
    ToolSpec(
        "deploy_monitoring",
        "Deploy the central monitoring stack on a server.",
        _MANAGER,
        obj({"host_id": _HOST}, required=("host_id",)),
        route="/cloud/monitoring/deploy_central",
        enqueues=True,
        requires="a server the panel has set up (run_host_action full_setup).",
    ),
)

ROUTES = {
    "/cloud/create_host": "manage_host",
    "/cloud/save_host": "manage_host",
    "/cloud/setup_whitelist": "manage_host",
    "/cloud/preflight_host_hardening": "harden_host",
    "/cloud/apply_host_hardening": "harden_host",
    "/cloud/browse_host_dir": "browse_host_dir",
    "/cloud/import_host_instance": "import_host_instance",
    "/cloud/monitoring/deploy_central": "deploy_monitoring",
}


class McpCatalogManager(models.AbstractModel):
    """The server and monitoring tools, and the routes they call."""

    _inherit = "incubacloud.mcp.catalog"

    @api.model
    def _tool_specs(self):
        """Add the server and monitoring tools."""
        return super()._tool_specs() + list(TOOLS)

    @api.model
    def _route_policies(self):
        """Classify the server and monitoring routes."""
        return {**super()._route_policies(), **tool_policies(ROUTES)}


class McpToolsManager(models.AbstractModel):
    """Handlers of the server tools that choose between routes."""

    _inherit = "incubacloud.mcp.tools"

    @api.model
    def _prepare_manage_host(self, args):
        """Refuse the whitelist of a server whose SSH key is not trusted.

        Only ``setup_whitelist`` queues a job that connects to the server;
        every other use of the tool is left as it is.

        :param dict args: the validated arguments
        :return: *args*
        :raises UserError: when the server's SSH key is not trusted
        """
        if args.get("setup_whitelist") and args.get("host_id"):
            self._refuse_untrusted_key(
                self._record(
                    "cloud.host", args["host_id"], self.env._("Host not found")
                )
            )
        return args

    @api.model
    def _prepare_harden_host(self, args):
        """Refuse to apply a hardening the server cannot take, before asking.

        A server whose SSH key is not trusted, or one the panel signs in to
        with a password (``cloud.host._hardening_refusal``).

        Checking what it would change (``apply`` false) is left as it is:
        it already says whether the server has a trusted key and whether it
        can be hardened.

        :param dict args: the validated arguments
        :return: *args*
        :raises UserError: with the refusal, in the user's language
        """
        if args.get("apply"):
            host = self._record(
                "cloud.host", args["host_id"], self.env._("Host not found")
            )
            self._refuse_untrusted_key(host)
            self._refuse_hardening(host)
        return args

    @api.model
    def _tool_manage_host(self, args):
        """Create, change, give a key to or set up the whitelist of a server."""
        host_id = args.get("host_id")
        if args.get("setup_whitelist"):
            if not host_id:
                raise UserError(self.env._("Give the server (host_id)."))
            return self._with_job_state(
                self._route("/cloud/setup_whitelist", host_id=host_id)
            )
        if args.get("generate_key"):
            if not host_id or args.get("vals"):
                raise UserError(
                    self.env._("Give the server (host_id) alone with generate_key.")
                )
            host = self.env["cloud.host"].browse(host_id)
            return self._host_key_answer(host, host._generate_missing_ssh_key())
        if args.get("rotate_key"):
            if not host_id or args.get("vals"):
                raise UserError(
                    self.env._("Give the server (host_id) alone with rotate_key.")
                )
            self.env["cloud.security.mixin"]._check_can_manage_hosts()
            job_id = self.env["cloud.job"].enqueue(host_id, False, "host_key_rotation")
            return self._with_job_state({"ok": True, "job_id": job_id})
        if not args.get("vals"):
            raise UserError(self.env._("Give the server's fields (vals)."))
        route = "/cloud/save_host" if host_id else "/cloud/create_host"
        self._only_host_fields(route, args["vals"])
        if host_id:
            return self._route(route, host_id=host_id, vals=args["vals"])
        return self._create_host(args["vals"])

    @api.model
    def _create_host(self, vals):
        """Create a server from *vals*, with the SSH key the panel generates.

        The fields it cannot be created without are asked for by name
        before anything is written. A key server gets a key as from the
        new-host form: sealed into a copy of *vals* as ``generated_key``,
        so that neither the answer nor the audit of the call holds it.

        :param dict vals: the server's fields, already checked by
            :meth:`_only_host_fields`
        :return: the route's answer, with ``ssh_public_key`` and ``next``
            for a key server
        :rtype: dict
        :raises UserError: naming the fields that are missing
        """
        missing = [field for field in _HOST_REQUIRED if not vals.get(field)]
        if missing:
            raise UserError(
                self.env._(
                    "Missing server field(s): %(fields)s.", fields=", ".join(missing)
                )
            )
        if vals.get("login_type", "ssh_key") != "ssh_key":
            return self._route("/cloud/create_host", vals=vals)
        pair = self.env["cloud.host"]._generate_ssh_key()
        result = self._route(
            "/cloud/create_host", vals={**vals, "generated_key": pair["sealed_key"]}
        )
        host = self.env["cloud.host"].browse(result["id"])
        return {**result, **self._host_key_answer(host, pair["public_key"])}

    @api.model
    def _host_key_answer(self, host, public_key):
        """Return the answer of a server given a key: the key and what follows.

        :param host: the ``cloud.host``
        :param str public_key: the OpenSSH public line of its key
        :rtype: dict
        """
        return {
            "ok": True,
            "id": host.id,
            "name": host.name,
            "ssh_public_key": public_key,
            "next": self.env._(
                "Add ssh_public_key to ~/.ssh/authorized_keys of the server's "
                "user, then trust its SSH key (trust_host_key) and run its "
                "full setup (run_host_action full_setup)."
            ),
        }

    @api.model
    def _only_host_fields(self, route, vals):
        """Refuse a field of *vals* that *route* does not write.

        The routes keep the fields they know and drop the rest without a
        word, so a misspelt field answered ok and changed nothing. What
        they know is read from the controller that serves them, layered
        modules' additions included; ``whitelist`` is written by a save only.

        :raises UserError: naming the unknown fields and the accepted ones
        """
        controller = self.env["incubacloud.mcp.dispatch"]._controller(route)
        allowed = set(controller._HOST_ALLOWED)
        if route == "/cloud/save_host":
            allowed.add("whitelist")
        unknown = sorted(set(vals) - allowed)
        if unknown:
            secrets = self.env["incubacloud.mcp.secrets"]._field_names()
            raise UserError(
                self.env._(
                    "Unknown server field(s): %(keys)s. Accepted: %(accepted)s.",
                    keys=", ".join(unknown),
                    accepted=", ".join(sorted(allowed - set(secrets))),
                )
            )

    @api.model
    def _confirm_manage_host(self, args):
        """Ask for approval when a change to a server lowers a defence (D2).

        Its trusted proxy ranges decide whose word the server takes for a
        client's address, as the panel's own do: the message says from
        what to what. Turning off its security logs blinds the record an
        attack is read from, and an agent misled into it must not do that
        quietly (review of 12-nov-2026). Turning them on asks nothing.
        Rotating its key always asks, with the words of the server's own
        button (``run_host_action``): the key in use leaves every account
        of the server.
        """
        vals = args.get("vals") or {}
        if args.get("setup_whitelist"):
            return None
        if args.get("rotate_key") and args.get("host_id"):
            # A server that cannot rotate is refused before anyone is asked.
            refusal = self._record(
                "cloud.host", args["host_id"], self.env._("Host not found")
            )._key_rotation_refusal()
            if refusal:
                raise UserError(refusal)
            return self._confirm_run_host_action(
                {"code": "host_key_rotation", "host_id": args["host_id"]}
            )
        host = {}
        if args.get("host_id") and (
            "trusted_proxy_ranges" in vals or "security_logs_enabled" in vals
        ):
            host = self._route("/cloud/get_host", host_id=args["host_id"])
        texts = []
        if "trusted_proxy_ranges" in vals:
            current = host.get("trusted_proxy_ranges") or ""
            new = vals["trusted_proxy_ranges"]
            key = "trusted_proxy_ranges"
            if normalized_setting(key, new, current) != normalized_setting(
                key, current, current
            ):
                texts.append(self.env._(
                    "Change which proxies the server trusts for client addresses:\n"
                    "- trusted_proxy_ranges: %(old)r → %(new)r",
                    old=current,
                    new=new,
                ))
        if (
            "security_logs_enabled" in vals
            and not vals["security_logs_enabled"]
            and (host.get("security_logs_enabled") or not args.get("host_id"))
        ):
            texts.append(self.env._(
                "Stop sending this server's security logs (SSH sign-ins, sudo, "
                "fail2ban and changes to sensitive files) to the metrics central."
            ))
        return "\n".join(texts) or None

    @api.model
    def _confirm_harden_host(self, args):
        """Ask before the hardening is applied, and the full setup it chains.

        The jobs are the ones run_host_action asks for, with its words: the
        hardening moves SSH to another port and turns off root's login,
        and the full setup may leave every instance unreachable for a
        while, named only where the server needs one
        (``cloud.host._prepare_runs_full_setup``). Checking what the
        hardening would change asks nothing.

        :param dict args: the validated arguments
        :return: what the user approves, or None
        """
        if not args.get("apply"):
            return None
        host_id = args["host_id"]
        text = self._confirm_run_host_action(
            {"code": "host_hardening", "host_id": host_id}
        )
        # The route queues the full setup only where the server needs it:
        # asked for one it will not run, the approval does not name it.
        host = self.env["cloud.host"].browse(host_id)
        if args.get("chain_full_setup") and (
            not host.exists() or host._prepare_runs_full_setup(True)
        ):
            text += " " + self._confirm_run_host_action(
                {"code": "full_setup", "host_id": host_id}
            )
        return text

    @api.model
    def _tool_harden_host(self, args):
        """Preflight or apply the hardening of a server."""
        if not args.get("apply"):
            return self._route(
                "/cloud/preflight_host_hardening", host_id=args["host_id"]
            )
        return self._with_job_state(
            self._route(
                "/cloud/apply_host_hardening",
                host_id=args["host_id"],
                chain_full_setup=bool(args.get("chain_full_setup")),
            )
        )
