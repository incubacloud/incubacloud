"""Write the panel's Docker settings into the server's daemon.json.

Run by host_hardening.yml on the server, its text handed to python3 as it
is: ``check`` before anything is changed, ``apply`` to write. The file may
be the server owner's (a data directory, registry mirrors, name servers):
only the panel's settings are put in it, and the rest stays. One that
cannot be read as settings is refused, never written over: exit 1, and why
on standard error. Prints ``changed`` when it wrote.

The panel's settings come in ``IC_DOCKER_SETTINGS``, as JSON: they are the
playbook's, whose text says which recipe a host was hardened with.
"""
import json
import os
import sys
import tempfile

PATH = os.environ.get("IC_DOCKER_DAEMON_JSON", "/etc/docker/daemon.json")
SETTINGS = json.loads(os.environ["IC_DOCKER_SETTINGS"])
#: They describe another bridge than ``bip``'s, and Docker does not start
#: with both.
OTHER_BRIDGE = ("bridge", "fixed-cidr", "default-gateway")


def read():
    """Return the server's settings; ``{}`` without a file or an empty one.

    :raise ValueError: when the file does not hold a JSON object
    """
    try:
        with open(PATH, encoding="utf-8-sig") as fh:
            text = fh.read()
    except FileNotFoundError:
        return {}
    if not text.strip():
        return {}
    config = json.loads(text)
    if not isinstance(config, dict):
        raise ValueError("it holds no settings")
    return config


def merged(config):
    """Return *config* with the panel's settings in it.

    The options of the log stay with the driver they were written for:
    json-file refuses another's, and no container would start.

    :param dict config: the server's settings
    :rtype: dict
    """
    result = {k: v for k, v in config.items() if k not in OTHER_BRIDGE}
    result.update(SETTINGS)
    kept = config.get("log-opts")
    if config.get("log-driver", "json-file") != "json-file" or not isinstance(kept, dict):
        kept = {}
    result["log-opts"] = {**kept, **SETTINGS["log-opts"]}
    return result


def write(config):
    """Replace the file at once with *config*, its mode kept (0644 if new).

    :param dict config: the settings to write
    """
    target = os.path.realpath(PATH)
    try:
        mode = os.stat(target).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644
    fd, staged = tempfile.mkstemp(dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(config, fh, indent=2)
            fh.write("\n")
        os.chmod(staged, mode)
        os.replace(staged, target)
    except BaseException:
        os.unlink(staged)
        raise


def main(operation):
    """Check or apply; see the module's docstring.

    :param str operation: ``check`` or ``apply``
    :return: the exit status
    :rtype: int
    """
    try:
        config = read()
    except (OSError, ValueError) as exc:
        print(
            f"{PATH} cannot be read as Docker's settings ({exc}), and"
            " writing over it would lose what it holds. Fix that file, or"
            " remove it if the server does not need it, and harden the"
            " server again.",
            file=sys.stderr,
        )
        return 1
    wanted = merged(config)
    if operation != "apply" or wanted == config:
        return 0
    write(wanted)
    print("changed")
    # Their names alone: a proxy's address may carry a password.
    kept = sorted(set(config) - set(SETTINGS) - set(OTHER_BRIDGE))
    if kept:
        print("kept from the server: " + ", ".join(kept))
    dropped = sorted(set(config) & set(OTHER_BRIDGE))
    if dropped:
        print("removed, they describe another bridge: " + ", ".join(dropped))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[-1]))
