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
    python3 check_translations.py --stamp docs/a/b.md   # after updating the
                                           # Spanish page, record the current
                                           # English hash in its twin; it fails
                                           # if a path matches no English page
                                           # and stamps nothing without paths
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
    english = {p.relative_to(DOCS) for p in pages}
    for es in sorted(DOCS.rglob("*.es.md")):
        rel = es.relative_to(DOCS)
        if rel.with_name(es.name[: -len(".es.md")] + ".md") not in english:
            problems.append(f"{rel}: no English page at the same path")
    for line in problems:
        print(line)
    return len(problems)


def stamp(only):
    """Write the current English hash into the given Spanish twins.

    :param only: English page paths (relative to the current directory or to
        ``docs/``). Each must be an English page under ``docs/`` with a twin.
    :return: Number of paths that matched nothing (nothing is stamped then).
    """
    pages = {p.relative_to(DOCS): p for p in english_pages()}
    chosen = []
    bad = 0
    for arg in only:
        resolved = Path(arg).resolve()
        rel = None
        for candidate in (resolved, DOCS / arg):
            try:
                rel = candidate.resolve().relative_to(DOCS)
            except ValueError:
                continue
            if rel in pages:
                break
            rel = None
        if rel is None:
            print(f"{arg}: not an English page under docs/ (the path must match exactly)")
            bad += 1
        elif not twin(pages[rel]).exists():
            print(f"{arg}: no Spanish twin to stamp")
            bad += 1
        else:
            chosen.append(pages[rel])
    if bad:
        return bad
    for page in chosen:
        es = twin(page)
        body = MARKER.sub("", es.read_text(encoding="utf-8"), count=1)
        es.write_text(f"---\ntranslates: {english_hash(page)}\n---\n{body}", encoding="utf-8")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--stamp":
        if len(args) == 1:
            print("--stamp needs the English page paths to stamp; nothing was stamped.")
            sys.exit(1)
        sys.exit(1 if stamp(args[1:]) else 0)
    count = check()
    if count:
        print(f"{count} problem(s): update the Spanish page, then run --stamp on it.")
        sys.exit(1)
    print("Spanish pages match their English sources.")
