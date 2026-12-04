#!/usr/bin/env python3
"""Check that every Spanish page translates the current English page.

Each ``page.es.md`` starts with a front matter line ``translates: <hash>``
holding the first 12 hex digits of the SHA-256 of the English ``page.md`` it
was translated from (line endings normalised). The check fails when:

* an English page has no ``.es.md`` twin, or a twin has no English page;
* a twin has no ``translates`` marker;
* the marker differs from the hash of the English page, that is, the English
  page changed after it was translated.

The hash depends on file content only, so it survives rebases, squashes and
fresh checkouts, which commit dates and hashes do not.

Usage (from ``docs/user``):

    python3 check_translations.py          # check, exit 1 on any problem
    python3 check_translations.py --stamp  # after reviewing the Spanish page,
                                           # record the current English hash
                                           # in every twin that lacks it or
                                           # differs (only pass it for pages
                                           # whose translation was updated)
    python3 check_translations.py --stamp docs/a/b.md   # only those pages
"""
import hashlib
import re
import sys
from pathlib import Path

DOCS = Path(__file__).resolve().parent / "docs"
MARKER = re.compile(r"\A---\ntranslates: ([0-9a-f]{12})\n---\n")


def english_hash(path):
    """Return the 12-digit content hash of an English page.

    :param path: Path of the English ``.md`` file.
    :return: First 12 hex digits of the SHA-256 of its text with LF endings.
    """
    text = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(text).hexdigest()[:12]


def twin(path):
    """Return the Spanish twin path of an English page.

    :param path: Path of an English ``.md`` file.
    :return: Path of the matching ``.es.md`` file.
    """
    return path.with_name(path.stem + ".es.md")


def english_pages():
    """Return every English page under the docs folder, sorted."""
    return sorted(p for p in DOCS.rglob("*.md") if not p.name.endswith(".es.md"))


def check():
    """Print each problem found and return the number of problems."""
    problems = []
    pages = english_pages()
    for page in pages:
        rel = page.relative_to(DOCS)
        es = twin(page)
        if not es.exists():
            problems.append(f"{rel}: no Spanish twin ({es.name})")
            continue
        found = MARKER.match(es.read_text(encoding="utf-8"))
        if not found:
            problems.append(f"{es.relative_to(DOCS)}: missing 'translates:' front matter")
        elif found.group(1) != english_hash(page):
            problems.append(
                f"{es.relative_to(DOCS)}: the English page changed after it was "
                f"translated (marker {found.group(1)}, now {english_hash(page)})"
            )
    english = {p.name for p in pages}
    for es in sorted(DOCS.rglob("*.es.md")):
        if es.name[: -len(".es.md")] + ".md" not in english:
            problems.append(f"{es.relative_to(DOCS)}: no English page")
    for line in problems:
        print(line)
    return len(problems)


def stamp(only):
    """Write the current English hash into the Spanish twins.

    :param only: Optional list of English page paths to limit the stamp to;
        empty means every page that has a twin.
    """
    wanted = {Path(p).resolve() for p in only}
    for page in english_pages():
        if wanted and page.resolve() not in wanted:
            continue
        es = twin(page)
        if not es.exists():
            continue
        body = MARKER.sub("", es.read_text(encoding="utf-8"), count=1)
        es.write_text(f"---\ntranslates: {english_hash(page)}\n---\n{body}", encoding="utf-8")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--stamp":
        stamp(args[1:])
        sys.exit(0)
    count = check()
    if count:
        print(f"{count} problem(s): update the Spanish page, then run --stamp on it.")
        sys.exit(1)
    print("Spanish pages match their English sources.")
