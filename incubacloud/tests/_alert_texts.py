"""What a module's alerts say, read from its sources, for the tests of each repository.

An alert's text is written in one place, ``cloud.alert.raise_alert``, in the
panel's language, so what reaches it must still be unwritten (``_lt``,
``alert_text``, ``alert_join``). These read the sources of an addon and tell
the calls that hand it a text already written, and the texts with no
translation.
"""
import ast
from pathlib import Path

from odoo.modules import get_module_path
from odoo.tools.translate import LazyGettext, code_translations

#: The methods that take an alert's text, with the position of the text.
#: Everything but ``raise_alert`` hands it on to that one.
ALERT_CALLS = {
    "raise_alert": 1,
    "_alert": 1,
    "_inst_alert": 1,
    "_pitr_alert": 1,
    "_charge_alert": 1,
    "_closure_alert": 1,
    "_closure_operator_alert": 1,
    "_dunning_create_failure_alert": 1,
    "_raise_config_alert": 0,
}


def english(text):
    """Return an alert's text, not written yet, in English.

    :param text: a lazy translation; anything else is returned as it is
    :rtype: str
    """
    return text._translate("en_US") if isinstance(text, LazyGettext) else text


def panel_speaks(env, lang):
    """Give *lang* to every person who administers the panel.

    :param env: the test's environment
    :param str lang: the code of an active language
    """
    people = env["cloud.alert"].sudo()._panel_people()
    assert people, "nobody administers this panel"
    people.lang = lang
    # An alert may be raised on a cursor of its own, which reads the database.
    env.flush_all()


def _sources(module):
    """Yield the path within *module* and the tree of each of its sources."""
    root = Path(get_module_path(module))
    for path in sorted(root.rglob("*.py")):
        name = path.relative_to(root)
        if name.parts[0] not in ("tests", "migrations"):
            yield name, ast.parse(path.read_text())


def _called(node):
    """Return the name of what a call calls, without what it hangs from."""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _is_written(text):
    """Whether *text* is prose put together on the spot.

    A name, an attribute or another call says nothing here: the text may
    come lazy from elsewhere.
    """
    if isinstance(text, ast.Call):
        return _called(text) in ("_", "format", "join")
    return isinstance(text, (ast.JoinedStr, ast.Constant, ast.BinOp))


def alerts_written_on_the_spot(module):
    """Return the alert calls of *module* whose text is already written.

    :param str module: name of an installed addon
    :return: ``["models/x.py:120 raise_alert", …]``
    :rtype: list
    """
    found = []
    for name, tree in _sources(module):
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _called(node) not in ALERT_CALLS:
                continue
            at = ALERT_CALLS[_called(node)]
            text = next(
                (k.value for k in node.keywords if k.arg == "message"),
                node.args[at] if len(node.args) > at else None,
            )
            if text is not None and _is_written(text):
                found.append(f"{name}:{node.lineno} {_called(node)}")
    return found


def lazy_texts_without_spanish(module):
    """Return the ``_lt`` texts of *module* its Spanish does not have.

    :param str module: name of an installed addon
    :rtype: list
    """
    spanish = code_translations.get_python_translations(module, "es_ES")
    return sorted({
        node.args[0].value
        for _name, tree in _sources(module)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _called(node) == "_lt"
        and node.args[0].value not in spanish
    })
