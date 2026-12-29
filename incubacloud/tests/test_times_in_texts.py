"""The English texts say how long something takes in one form.

``.impeccable.md`` («Times in texts») gives the rule: «It usually takes…» and
«is usually unavailable for…», a number only where it has been measured, never
a promise. This test keeps the mechanical part of it: a sentence of a
translation file that puts a quantity on how long something takes, or on how
long something is unavailable, carries «usually». It does not know whether a
number is measured (the review reads that), nor does it read the Spanish, the
documentation or the pages that are not translated.

The English text of core's translation files is the source: core keeps no
``.pot``, and a ``.po`` lists every string the modules ship.
"""
import pathlib
import re

import polib

from odoo.tests.common import BaseCase

_CORE = pathlib.Path(__file__).resolve().parents[2]

#: Numbers written in words, as ``two`` or ``ten``.
_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|"
    "twenty|thirty|forty|sixty"
)
_UNIT = r"(?:s|secs?|seconds?|minutes?|mins?|hours?)"
#: A figure: ``2``, a range (``10–30``), a placeholder (``%(n)s``, ``%s``,
#: ``{n}``) or a number in words (``two``, ``two to three``).
_AMOUNT = (
    r"(?:\d+(?:\s*[-–]\s*\d+)?"
    r"|%\(\w+\)[sd]|%[sd]|\{\w*\}"
    rf"|(?:{_WORDS})(?:\s*(?:-|–|to)\s*(?:{_WORDS}))?)"
)
_QUANTITY = (
    r"(?:about |around |up to |less than |under |over |at least |almost |"
    r"nearly |roughly |only |just )?"
    rf"(?:{_AMOUNT}\s*{_UNIT}"
    rf"|(?:a few|a couple of|a|an|one|several|some)\s+{_UNIT})\b"
)
#: «it takes about a minute», «may take 5 minutes».
_TAKES = re.compile(r"\b(?:takes?|may take|can take)\s+" + _QUANTITY, re.IGNORECASE)
#: «unavailable for a few seconds», «back in 2 minutes», «ready within an hour».
_UNAVAILABLE = re.compile(
    r"\b(?:unavailable|unreachable|offline|back|live|ready)\s+"
    r"(?:for|in|within)\s+" + _QUANTITY,
    re.IGNORECASE,
)

#: Sentences that are not a wait the person sees, each with its reason. Extend
#: consciously: a new wait is written with «usually» instead.
_EXCEPTIONS = {
    # The boot test's duration depends on the disk, and the documentation
    # says where the figure comes from.
    "With large databases on ext4 the copy takes about 30 minutes for every "
    "500 GB.",
    "with large databases on ext4 it takes about 30 minutes for every 500 GB.",
    # A technical fact about the metrics' latency, in a field's help.
    "the job took the container's series away, and the new one takes about a "
    "minute to arrive.",
    # The diagnosis quotes the measured p95 of the requests; it estimates no
    # wait.
    "Requests take %(p95)s s (p95) without using CPU or the database:",
}


def _sentences(msgid):
    """Split a message into sentences.

    :param str msgid: the English text of a translation entry.
    :return: the sentences, without surrounding blanks.
    :rtype: list[str]
    """
    return [s.strip() for s in re.split(r"(?<=[.;:!?])\s+", msgid) if s.strip()]


def _offenders():
    """List the sentences that give a quantity of time without «usually».

    :return: ``module: sentence`` of each, outside the exceptions.
    :rtype: list[str]
    """
    found = []
    for path in sorted(_CORE.glob("*/i18n/es.po")):
        for entry in polib.pofile(str(path)):
            for sentence in _sentences(entry.msgid):
                if sentence in _EXCEPTIONS or "usually" in sentence.lower():
                    continue
                if _TAKES.search(sentence) or _UNAVAILABLE.search(sentence):
                    found.append(f"{path.parent.parent.name}: {sentence[:140]}")
    return sorted(set(found))


class TestTimesInTexts(BaseCase):

    def test_a_quantity_of_time_says_usually(self):
        """«It takes about a minute» is «It usually takes about a minute»."""
        offenders = _offenders()
        self.assertFalse(
            offenders,
            "a time said as a promise (write «usually», or «a few minutes» "
            "where nothing is measured):\n  " + "\n  ".join(offenders),
        )

    def test_the_patterns_catch_what_they_are_for(self):
        """Canary: the patterns see the forms they exist to refuse."""
        for bad in (
            "It takes about a minute.",
            "The panel is back in 2 minutes.",
            "Every instance is unavailable for a few seconds.",
            "Ready within 10 minutes.",
            # A placeholder for the figure.
            "It takes about %(n)s minutes.",
            # A range.
            "It takes 10–30 minutes.",
            "The panel is back in 5-10 s.",
            # «A couple of» and numbers in words.
            "It takes a couple of minutes.",
            "Ready within ten minutes.",
            "It takes two to three minutes.",
        ):
            self.assertTrue(
                _TAKES.search(bad) or _UNAVAILABLE.search(bad), bad
            )
        for fine in (
            "It takes as long as loading the backup does.",
            "The link expires in 15 minutes.",
            "It takes a while to load.",
        ):
            self.assertFalse(
                _TAKES.search(fine) or _UNAVAILABLE.search(fine), fine
            )

    def test_the_scan_sees_the_translation_files(self):
        """Canary: an empty scan would make the guard vacuous."""
        total = sum(
            len(polib.pofile(str(path)))
            for path in _CORE.glob("*/i18n/es.po")
        )
        self.assertGreater(total, 1000)
