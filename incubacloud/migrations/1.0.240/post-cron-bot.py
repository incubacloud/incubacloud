"""Post-migrate for 1.0.240: the update check runs as the cron bot.

``cron_panel_update_check`` arrives with 1.0.240 and, like every cron of
this module on an existing database, lands owned by uid 1: it is put on
the platform bot, as in 1.0.221, 1.0.231 and 1.0.234.

Idempotent: the assignment skips crons that already point at the bot.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Give the new update-check cron to the cron bot.

    :param cr: database cursor
    :param version: module version being upgraded from
    """
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["res.users"]._incubacloud_ensure_cron_bot()
    env["res.users"]._incubacloud_assign_cron_user_id(
        module_name="incubacloud",
    )
