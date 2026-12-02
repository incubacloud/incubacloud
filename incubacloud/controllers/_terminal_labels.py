"""The words the web terminals' status bar shows, in the user's language.

The two terminal pages (an instance's containers and a host) share one
script, ``views/terminal_client_script.xml``, whose bar names each state
of the session. The script cannot translate, so the pages hand it these
texts, already written in the language of the user's environment. A
figure the script fills in is a ``{n}`` placeholder in the text.
"""


def terminal_labels(env):
    """Return the texts of the terminals' status bar and badge.

    :param env: the environment whose language the texts are written in.
    :return: ``{key: text}``, the keys the script reads; ``{n}`` stands
        for a number, ``{err}`` for the server's reason.
    :rtype: dict
    """
    return {
        'badge_connecting': env._("Connecting…"),
        'badge_connected': env._("Connected"),
        'badge_closed': env._("Closed"),
        'badge_error': env._("Error"),
        'badge_paused': env._("Paused"),
        'badge_idle': env._("Idle %(n)ss", n="{n}"),
        'connected': env._("Connected"),
        'establishing': env._("Establishing SSH connection…"),
        'waiting_ssh': env._("Waiting for the server SSH to start…"),
        'panel_session_expired': env._(
            "Your panel session has expired: sign in to the panel again."),
        'retrying': env._("Connection error — retrying…"),
        'retrying_waiting': env._(
            "Connection error — retrying… (%(n)s typed bytes waiting)",
            n="{n}"),
        'lost_note': env._(
            "%(n)s typed bytes did not reach the shell.", n="{n}"),
        'idle_timeout_terminal': env._(
            "Session closed due to inactivity. "
            "Open a new terminal to reconnect."),
        'session_expired': env._("Session expired (idle timeout)."),
        'session_closed': env._("Session closed."),
        'closing_in': env._(
            "Closing in %(n)ss due to inactivity — press any key to reset.",
            n="{n}"),
        'error': env._("Error: %(err)s", err="{err}"),
        'input_refused': env._(
            "Input refused: %(n)s typed bytes did not reach the shell.",
            n="{n}"),
        'input_refused_why': env._(
            "Input refused: %(n)s typed bytes did not reach the shell "
            "(%(err)s).", n="{n}", err="{err}"),
    }
