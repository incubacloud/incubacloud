# IncubaCloud user documentation

Source for [docs.incubacloud.io](https://docs.incubacloud.io).
Built with [mkdocs-material](https://squidfunk.github.io/mkdocs-material/).

## Local preview

```bash
cd docs/user
pip install -r requirements.txt
mkdocs serve   # http://127.0.0.1:8000
```

To validate without serving:

```bash
mkdocs build --strict
```

`--strict` turns warnings into errors. CI uses the same flag — keep local builds clean
to avoid CI failures.

## Structure

```
docs/user/
├── mkdocs.yml          # Site config + nav
├── requirements.txt    # mkdocs-material and i18n pins (CI uses these exact versions)
├── check_translations.py # fails when a Spanish page is out of date
└── docs/
    ├── CNAME           # Custom domain (docs.incubacloud.io) — copied to gh-pages
    ├── index.md        # Landing page
    ├── stylesheets/    # CSS overrides for IncubaCloud palette
    ├── getting-started/
    ├── projects/
    ├── instances/
    ├── hosts/
    ├── backups/
    ├── billing/
    ├── migrations/
    └── reference/      # Per-screen reference (work in progress)
```

## Translations

Every page has a Spanish twin next to it, `page.es.md`, written to the reader
as *usted*; the site serves it under `/es/` with a language selector
(`mkdocs-static-i18n`, suffix structure). The English page is the source.

- Changing an English page means updating its Spanish twin too and stamping
  it (`--stamp`, below). Otherwise `check_translations.py` fails and so does
  the Docs workflow, and the site is not published.
- A twin starts with front matter, `translates: <hash>`: the first 12 hex
  digits of the SHA-256 of the English page it was translated from.
- `python3 check_translations.py` fails when an English page has no twin at
  the same path under `docs/`, when a twin has no marker, or when the English page changed after it was
  translated. The Docs workflow runs it before the build.
- After updating a Spanish page to match its English one, run
  `python3 check_translations.py --stamp docs/<section>/<page>.md` (the path
  of the English page) to record the new hash. `--stamp` needs explicit paths,
  stamps nothing without them, and fails if a path is not an English page
  under `docs/`. Do not stamp a page whose translation you have not updated.
- Each Spanish heading carries the explicit anchor of its English heading
  (`## Título { #english-id }`), so links and the language switcher keep
  working across languages. Keep the same headings in the same order in both.
- Button and menu names are the ones the Spanish interface shows (the
  `i18n/es.po` files of the modules).

## Deployment

CI: `.github/workflows/docs.yml`. Pushes to branch `19.0` that touch `docs/user/**`
build and deploy to the `gh-pages` branch. GitHub Pages serves it at
`https://docs.incubacloud.io`.

Pull requests build the site (with `--strict`) and upload it as an artifact for review,
but do not publish.

## Writing docs

- **One site, two editions**: this site covers both the hosted SaaS and the
  self-hosted core module. Mark SaaS-only pages/sections with an
  `!!! info "IncubaCloud SaaS"` admonition. Never document private (saas repo)
  internals here — only user-visible behaviour.
- **Tone**: outcome-first. Tell the reader what they'll get done, not which library
  we use under the hood. Keep it second-person and direct.
- **Length**: most pages should fit in 500–800 words. Use admonitions
  (`!!! info`, `!!! warning`, `!!! note`, `??? note` for collapsible) liberally.
- **Code blocks**: tag the language so syntax highlighting kicks in.
- **Times**: say how long something takes as «Times in texts» in the
  repository's `.impeccable.md` says: «usually», a number only if it is measured,
  and no time for creating a panel, a server or an instance.
- **Cross-links**: prefer relative paths (`../backups/restore.md`) over absolute URLs
  for maintainability.
- **Screenshots**: place in `docs/<section>/img/` (create the folder when needed).

## Sister docs

This site is for **users**. Other docs in the same repo target other audiences:

- `docs/architecture.md` — internal architecture (developers).
- `docs/runbooks/` — operations playbooks (on-call).
- `docs/api-endpoints.md` — internal API surface (developers).
- `incubacloud/README.md` — module installation (developers).
