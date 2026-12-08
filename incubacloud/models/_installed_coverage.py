"""Whether an instance's repository lines still serve its installed modules.

The second layer of R-DBSIZE (design ``diseno-r-dbsize.md``, §5 and §6,
4-dec-2026). A module installed from a repository whose line is removed,
narrowed or made to exclude it makes the instance's next rebuild fail:
Odoo cannot load a module it has installed and no longer finds. The
panel refuses to save such a change, and proposes the lines that serve
exactly what is installed ("Fit to installed").

Everything here works on plain data, with no environment: the modules of
the latest storage reading (``cloud.instance.storage.modules``) and the
lines as :func:`coverage_line` reads them. Its callers are in
``cloud_instance_coverage``: ``/cloud/save_instance`` before it writes a
line, ``apply_sync`` on the lines it would leave, and the net of
``cloud.instance.repo``'s ``write`` and ``unlink``.

The rule (4-dec-2026). An installed module whose origin is a
repository's alias is left out when both hold:

1. its repository no longer serves it: no line has its alias, or the line
   has a list that does not name it, or lists all and excludes it;
2. no other line names it in its list, by its very name: in
   ``addons.yaml`` a pattern (``web_*``) expands inside its own
   repository alone, so another line's pattern serves nothing of this one
   (4-dec-2026).

A list that is ``*`` alone lists all, as ``addons.yaml`` reads it.

A line with module subfolders (``addons_paths``) serves a module when its
root or any of its subfolders does: a reading names the repository a
module comes from (its alias), not the folder (8-dec-2026).

Two lines with one alias are read as the deploy reads them: the last one
wins, as it does in ``repos.yaml`` and ``addons.yaml``.
"""
import fnmatch
import re
from operator import itemgetter

from ._repo_requirements import _repo_alias
from .cloud_instance_storage import SPECIAL_ORIGINS

#: How ``addons`` and ``excludes`` are split, as the deploy splits them
#: (``_parse_repo_addons``, ``_apply_excludes``).
_SPLIT_RE = re.compile(r"[,\n]")


def _names(text):
    """Return the names a line's ``addons`` or ``excludes`` holds, in order.

    :param str text: the field's value
    :rtype: list
    """
    return [name.strip() for name in _SPLIT_RE.split(text or "") if name.strip()]


def _listing(addons, excludes):
    """Return ``(addons, excludes)`` as the rule reads them.

    :param str addons: an ``addons``; empty, or ``*`` alone, means every
        module
    :param str excludes: its ``excludes``
    :return: a tuple of names, or None for every module, and a frozenset
    :rtype: tuple
    """
    listed = _names(addons)
    if listed == ["*"]:
        listed = []
    return (tuple(listed) if listed else None), frozenset(_names(excludes))


def _paths(addons_paths):
    """Return a line's module subfolders as the rule reads them.

    Read leniently: what is not a subfolder with a path is skipped, the
    constraint of the line refuses it when it is written.

    :param addons_paths: a line's ``addons_paths``, as stored or as sent
    :return: ``{path, addons, excludes}`` of each, read as the root's
    :rtype: tuple
    """
    paths = []
    for entry in addons_paths if isinstance(addons_paths, list) else ():
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        addons, excludes = _listing(
            entry.get("addons") if isinstance(entry.get("addons"), str) else "",
            entry.get("excludes") if isinstance(entry.get("excludes"), str) else "",
        )
        paths.append({
            "path": str(entry["path"]), "addons": addons, "excludes": excludes,
        })
    return tuple(paths)


def coverage_line(
    url, addons="", excludes="", branch=None, line_id=None, paths=None,
):
    """Return a repository line as the rule reads it.

    :param str url: the line's repository, as it is stored (canonical)
    :param str addons: its ``addons``; empty, or ``*`` alone, means every
        module
    :param str excludes: its ``excludes``
    :param str branch: its branch, for a read of a repository that lists
        all (:func:`newly_uncovered`)
    :param int line_id: the ``cloud.instance.repo`` id; None for a line not
        created yet
    :param list paths: its ``addons_paths``, the module subfolders
    :return: ``{id, alias, url, branch, addons, excludes, paths}``,
        ``addons`` a tuple, or None for every module, ``excludes`` a
        frozenset, and ``paths`` each subfolder read the same way
        (:func:`_paths`)
    :rtype: dict
    """
    listed, excluded = _listing(addons, excludes)
    return {
        "id": line_id,
        "alias": _repo_alias(url),
        "url": url,
        "branch": (branch or "main").strip() or "main",
        "addons": listed,
        "excludes": excluded,
        "paths": _paths(paths),
    }


def _effective(lines):
    """Return the line the deploy builds each alias from: the last one.

    :param list lines: lines of :func:`coverage_line`, in the instance's order
    :return: alias → line, in the order each alias first appears
    :rtype: dict
    """
    effective = {}
    for line in lines:
        if line["alias"]:
            effective[line["alias"]] = line
    return effective


def _lists(line, name):
    """Return whether *line*, its module's own repository, lists *name*.

    A name of the list may be a glob, as Doodba's ``addons.yaml`` reads it
    (``web_*``), within the line's own repository; a module's name holds
    no glob character, so a plain name matches itself alone.

    :param dict line: a line of :func:`coverage_line`
    :param str name: a module's technical name
    :rtype: bool
    """
    if line["addons"] is None or name in line["excludes"]:
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in line["addons"])


def _names_it(line, name):
    """Return whether *line*, of another repository, names *name* in its list.

    By its very name: a pattern of the list expands inside the line's own
    repository, which does not hold the module (condition 2 of the rule).
    Its root's list or a subfolder's.

    :param dict line: a line of :func:`coverage_line`
    :param str name: a module's technical name
    :rtype: bool
    """
    return any(
        part["addons"] is not None and name in part["addons"]
        and name not in part["excludes"]
        for part in (line, *line.get("paths", ()))
    )


def _serves_part(part, name):
    """Return whether a line's root, or one of its subfolders, serves *name*.

    :param dict part: a line of :func:`coverage_line`, or one of its
        ``paths``
    :param str name: a module's technical name
    :rtype: bool
    """
    if part["addons"] is None:
        return name not in part["excludes"]
    return _lists(part, name)


def _serves(line, name):
    """Return whether *line*, its module's own repository, serves *name*.

    Its root, or any of its module subfolders: the reading says which
    repository a module comes from, not which folder.

    :param dict line: a line of :func:`coverage_line`
    :param str name: a module's technical name
    :rtype: bool
    """
    return any(
        _serves_part(part, name) for part in (line, *line.get("paths", ()))
    )


def _subject(module):
    """Return whether *module* is one a line can serve or leave out.

    Odoo's own modules, Doodba's private ones, those only the database has
    and those with no code are out of the rule: no line serves them nor
    can remove them (4-dec-2026).

    :param dict module: a module of a reading
    :rtype: bool
    """
    return module["origin"] not in SPECIAL_ORIGINS


def uncovered_modules(modules, lines):
    """Return the installed modules *lines* leave out, without reading anything.

    :param list modules: the modules of a reading
    :param list lines: lines of :func:`coverage_line`, in order
    :return: ``{name, origin}`` of each, by name
    :rtype: list
    """
    effective = _effective(lines)
    left = []
    for module in modules or ():
        if not _subject(module):
            continue
        name, origin = module["name"], module["origin"]
        own = effective.get(origin)
        if own is not None and _serves(own, name):
            continue
        if any(
            _names_it(line, name)
            for alias, line in effective.items() if alias != origin
        ):
            continue
        left.append({"name": name, "origin": origin})
    return sorted(left, key=itemgetter("name", "origin"))


def newly_uncovered(modules, before, after, read_modules=None):
    """Return the installed modules *after* leaves out and *before* did not.

    Only those refuse a save (4-dec-2026): what was already left out does
    not block saving something else; the Storage card shows it.

    The one case that reads outside the panel: a repository replaced by
    one of another name that lists all its modules, a fork renamed. A
    line of an alias *before* did not have may serve a module only a read
    of its repository says it holds; it is read, once, only when a module
    would otherwise be left out. A line whose alias *before* had cannot
    hold one: Doodba would have refused the module defined in two
    repositories, and a fork of the same name keeps the alias.

    :param list modules: the modules of the latest reading
    :param list before: the lines as they are
    :param list after: the lines as they would be
    :param read_modules: ``read_modules(line)`` → the module names of the
        line's repository and branch, or None when it cannot be read;
        None reads nothing, and such a line serves no module of another
        alias
    :return: ``{"modules": [{name, origin}], "unread": [alias],
        "unchecked": [alias]}``: ``unread`` the lines that could not be
        read while a module is still left out, which the refusal says it
        could not check; ``unchecked`` the lines that list all, were there
        and so were not read, while a module is still left out: one may
        hold a module moved into it, which only a rebuild and a new reading
        would show, and the refusal says so
    :rtype: dict
    """
    already = {module["name"] for module in uncovered_modules(modules, before)}
    left = [
        module for module in uncovered_modules(modules, after)
        if module["name"] not in already
    ]
    unread = []
    if left and read_modules is not None:
        known = {line["alias"] for line in before}
        candidates = [
            line for alias, line in _effective(after).items()
            if line["addons"] is None and alias not in known
        ]
        held = {}
        for line in candidates:
            names = read_modules(line)
            if names is None:
                unread.append(line["alias"])
            else:
                held[line["alias"]] = (set(names), line)
        left = [
            module for module in left
            if not any(
                module["name"] in names and module["name"] not in line["excludes"]
                for names, line in held.values()
            )
        ]
    origins = {module["origin"] for module in left}
    known = {line["alias"] for line in before}
    unchecked = sorted(
        alias for alias, line in _effective(after).items()
        if line["addons"] is None and alias in known and alias not in origins
    ) if left else []
    return {
        "modules": left,
        "unread": sorted(unread) if left else [],
        "unchecked": unchecked,
    }


def fit_proposal(modules, lines):
    """Return the lines that serve exactly what is installed: "Fit to installed".

    Each line lists the installed modules whose origin is its alias, in
    alphabetical order, with no ``excludes``. Odoo leaves no module
    installed without its dependencies installed, so those are in the list
    already; a dependency that is not installed (an inconsistent database)
    has no origin in the reading, which reads where installed modules come
    from alone, so it is answered apart for the dialog to show, not placed
    in a line (4-dec-2026). A line with no installed module would list
    every module with an empty list: its removal is proposed instead. Odoo
    is no line, and not in the proposal.

    :param list modules: the modules of the latest reading
    :param list lines: lines of :func:`coverage_line`, in order
    :return: ``{"lines": [...], "unplaced_dependencies": [...]}``. Each
        line: ``id``, ``alias``, ``url``, ``branch``, ``action`` (``fit``, ``remove`` or
        ``fitted``), ``modules`` (the list proposed), ``addons`` and
        ``excludes`` as the line would store them, ``added`` and
        ``removed`` against its list (None when it lists all).
        ``unplaced_dependencies``: ``{name, required_by}`` of each
        dependency not installed.
    :rtype: dict
    """
    modules = modules or []
    by_origin = {}
    for module in modules:
        if _subject(module):
            by_origin.setdefault(module["origin"], set()).add(module["name"])
    installed = {module["name"] for module in modules}
    unplaced = {}
    for module in modules:
        for dependency in module.get("depends") or ():
            if dependency not in installed:
                unplaced.setdefault(dependency, set()).add(module["name"])
    proposed_lines = []
    for line in lines:
        wanted = sorted(by_origin.get(line["alias"], ()))
        current = None if line["addons"] is None else list(line["addons"])
        if not wanted:
            action = "remove"
        elif (
            current is not None and not line["excludes"]
            and sorted(set(current)) == wanted
        ):
            action = "fitted"
        else:
            action = "fit"
        proposed_lines.append({
            "id": line["id"],
            "alias": line["alias"],
            "url": line["url"],
            "branch": line["branch"],
            "action": action,
            "modules": wanted,
            "addons": ",".join(wanted),
            "excludes": "",
            "added": (
                None if current is None
                else sorted(set(wanted) - set(current))
            ),
            "removed": (
                None if current is None
                else sorted(set(current) - set(wanted))
            ),
        })
    return {
        "lines": proposed_lines,
        "unplaced_dependencies": [
            {"name": name, "required_by": sorted(required_by)}
            for name, required_by in sorted(unplaced.items())
        ],
    }
