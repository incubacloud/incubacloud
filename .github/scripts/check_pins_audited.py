#!/usr/bin/env python3
"""Tested pins are the audited pins: the CI's own test list against pip-audit's.

    check_pins_audited.py WORKFLOW REQUIREMENTS

Every ``package==version`` that a ``pip install`` line of the jobs ``test``
and ``upgrade`` of WORKFLOW installs must be the version REQUIREMENTS
(``requirements-ci.txt``, what ``pip-audit --strict`` reads) pins, when it
pins that package. Otherwise the audit passes on a version the tests never
run (7-oct-2026: asyncssh 2.22.0 tested, 2.24.0 audited). Every install
line counts, conditional or not: the runner reaches them all on some push.
Exit 1 naming each disagreement, 0 without any.

Kept in the doodba repository (``qa/``), with its tests; the modules'
repositories carry copies of it in ``.github/scripts/``, which those tests
hold equal to it.
"""

# pylint: disable=print-used  # a command line: its output is its answer

import re
import shlex
import sys
from pathlib import Path

import yaml

#: The jobs that install the dependencies their Odoo runs with.
JOBS = ("test", "upgrade")

_PIN_RE = re.compile(r"\s*([A-Za-z0-9_.-]+)\s*==\s*([^\s;#]+)")
_ARG_RE = re.compile(r"([A-Za-z0-9_.-]+)==([^\s;]+)")
_INSTALL_RE = re.compile(r"^\s*pip3? install\s+(.+?)\s*$")


def _name(package):
    """A package's name as pip compares it (``PyYAML`` is ``pyyaml``).

    :param str package: the name as written
    :rtype: str
    """
    return re.sub(r"[-_.]+", "-", package).lower()


def drift(workflow, requirements):
    """The packages WORKFLOW's test jobs install at another version than audited.

    :param str workflow: the workflow's text
    :param str requirements: requirements-ci.txt's text
    :returns: one line per disagreement, in the workflow's order
    :rtype: list
    """
    audited = {}
    for line in requirements.splitlines():
        pinned = _PIN_RE.match(line)
        if pinned:
            audited[_name(pinned.group(1))] = pinned.group(2)
    jobs = (yaml.safe_load(workflow) or {}).get("jobs") or {}
    problems = []
    for key in JOBS:
        for step in (jobs.get(key) or {}).get("steps") or []:
            for line in (step.get("run") or "").splitlines():
                install = _INSTALL_RE.match(line)
                for arg in shlex.split(install.group(1)) if install else ():
                    pinned = _ARG_RE.fullmatch(arg)
                    want = pinned and audited.get(_name(pinned.group(1)))
                    if want and want != pinned.group(2):
                        problems.append(
                            f"{key} installs {arg}, requirements-ci.txt audits {want}"
                        )
    return problems


def main(argv):
    """The command line; see the module's docstring.

    :param list argv: the arguments, without the program's name
    :returns: the exit status
    :rtype: int
    """
    if len(argv) != 2:
        print("usage: check_pins_audited.py WORKFLOW REQUIREMENTS", file=sys.stderr)
        return 2
    problems = drift(Path(argv[0]).read_text(), Path(argv[1]).read_text())
    for line in problems:
        print(f"::error::{line}")
    if problems:
        print("Bump both to one version: the test jobs' list, requirements-ci.txt.")
        return 1
    print(f"the {' and '.join(JOBS)} jobs install what requirements-ci.txt audits")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
