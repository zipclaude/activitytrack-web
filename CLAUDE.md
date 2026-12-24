# CLAUDE.md — notes for the assistant

Technical notes to set up the environment and work on the code. Read
`docs/ARCHITECTURE.md`, `docs/SYNC.md` and `docs/ROADMAP.md` first. The
Android app is `activitytrack/activitytrack` on GitLab; project history and work in
progress live in the GitLab issues and merge requests (until 0.9.7-beta1 they
were on GitHub, see the first merge request of this repository).

## 0. Branches and releases (read first)

The whole workflow is in
[activitytrack-doc/agents/workflow.md](https://gitlab.com/activitytrack/activitytrack-doc/-/blob/main/agents/workflow.md)
(usually cloned next to this repository as `../activitytrack-doc`). In short:

- `main` is the **last released version**, `next` is the development branch. Work happens
  in `feature/<name>` or `issue/<n>-<name>`, cut from `next` and merged back into it with a
  merge request. Nobody pushes to `main` or `next`.
- Stable release: merge request `next` → `main`, merged fast-forward only; tag `vX.Y.Z` on
  `main`; then merge `main` into `next`.
- Beta: tag `vX.Y.Z-beta-N` on `next` (X.Y.Z is the *next* version); Debian version
  `X.Y.Z~beta-N-1` (the CI turns the tag's first hyphen into a tilde,
  the changelog adds the revision). Needs the unit tests and the local Wine jobs, not the paid Windows pipeline.
- Security patch: `security/<name>` cut from `main`, version `X.Y.Z.1`, released at once with
  the security report, then merged into `next`.
- Every release, beta and pre-release updates `CHANGELOG.md` (shipped in the Debian package as
  the upstream changelog): changes in behaviour, compatibility and features under
  "Compatibility", "Features", "Behaviour"; bug fixes only as one line "Various bug fixes."
  per release, except security fixes, each under "Security" with its issue.
- Test locally first. Pipelines on GitLab's shared runners start only when the owner says so;
  jobs with `tags: [local]` run on the owner's runner (see `agents/local-ci.md` in the
  documentation repository).
- The Android application id, the AppStream ids and the package names keep the
  `it.infraconsulting` names; they do not follow the GitLab group.

## 1. Working rules

- English for code, comments, commits and docs; Italian with the maintainer.
  The UI is Italian first (Django i18n; English, German and Spanish like the app, the
  library and the PC interfaces): the message ids are the Italian texts,
  `server/locale/<en|de|es>/LC_MESSAGES/django.po` are the catalogs and `django.mo` their
  compilations, which are committed (the package and a tarball install need no
  `msgfmt`). Changing a UI text:
  ```sh
  cd server
  python3 manage.py makemessages -l en -l de -l es --no-location --no-obsolete
  # translate the empty and the fuzzy entries of the three django.po (and drop "#, fuzzy")
  python3 manage.py compilemessages
  ```
  `web/test_i18n.py` fails on an untranslated or fuzzy entry, on a message the sources
  have and a catalog lacks (or the other way round: a stale one), on different
  placeholders or markup, on a text in a template outside the translation tags, on an
  `OpError` without gettext and on a `django.mo` that is not the `django.po` compiled.
  Wording: reuse the app's (`values-de`, `values-es`) for the same concept; the state
  "Da fare" is "To do" / "Zu erledigen" / "Por hacer" (`pgettext` "stato"), the list
  "Da fare" is "To-dos" / "Aufgaben" / "Pendientes". English is British
  ("organisation", "colour"); use the app's terms (To-dos, Master data, Quick picks,
  management system). German and Spanish address the user informally (du, tú). The
  language is chosen by `web/language.py`: the policy's `ui.language` for the logged-in user,
  else the one chosen in Preferences (the `django_language` cookie; the buttons are disabled
  while the policy sets one), else the browser's, else **English** (a policy `ui.language` that is present but not one of ours forces English,
  and the editor refuses to save one; never Italian: the ids are the source text, `LANGUAGE_CODE = "it"` has no catalogue). The tests' client asks for
  Italian by default (`atweb/testing.py`); a test of another language sends
  `HTTP_ACCEPT_LANGUAGE`.
- Indentation: Python follows PEP 8 (4 spaces); everything else tabs (`.editorconfig`).
- A new file starts with the two SPDX lines of the others (`SPDX-License-Identifier`, `SPDX-FileCopyrightText`): see the README's License section.
- **Never use npm**, not even for tools. No CDN, no bundler: plain JS files
  in `server/web/static`.
- Ask before guessing on ambiguous requirements; answers come as numbered
  lists matching numbered questions.

## 2. Hard constraints

- Server side **only Debian stable (trixie) packages** (`docs/ARCHITECTURE.md` §2).
  Before adding a dependency check it exists in trixie:
  `curl -s "https://api.ftp-master.debian.org/madison?package=<source>&s=trixie&text=on"`.
- Code runs on trixie's Django 4.2 **and** Django 5.2 (Debian testing).
  No Django REST framework: the API is plain views.
- nginx and Apache are both supported (`deploy/`); keep the two site files
  and `[files] offload` in step.
- CI (`.gitlab-ci.yml`, job `test`) runs in `debian:trixie` with apt packages
  only, on SQLite and PostgreSQL 17; keep it green.

## 3. Development environment

On Debian trixie (or newer):

```sh
apt install python3-django python3-segno python3-argon2 python3-cryptography python3-psycopg python3-whitenoise libjs-jquery gettext
cd server
printf '[server]\ndebug = true\n' > local_settings.ini   # ignored by git
python3 manage.py migrate
python3 manage.py setup --org Test --admin admin
python3 manage.py runserver
python3 manage.py test
python3 manage.py sync_schema    # wire schema for the app side
```

Without root or on another distribution: a virtualenv with Python 3.13 and
the trixie versions pinned (Django 4.2.28, segno 1.6.6, argon2-cffi 21.1.0,
psycopg 3.2.6, cryptography 43.0.0); it only mirrors trixie, CI is the
reference. A second virtualenv with Django 5.2 checks the newer release.

Screenshots without Playwright: fetch pages with curl (cookie jar + CSRF
token), point `/static/` to the dev server and render them with
`chromium-headless-shell --screenshot`.

## 4. File map

```
docs/ARCHITECTURE.md   requirements R1–R12, stack, profiles, central/personal master data
docs/SYNC.md           protocol v1: records, triggers on the phone, clocks, revisions, endpoints, pairing
docs/ROADMAP.md        phases and estimates
CHANGELOG.md           changes per release (behaviour, compatibility, features, security)
docs/INSTALL.md        installation on trixie, nginx or Apache
docs/CONTAINER.md      Docker and Podman; a release sets ATWEB_VERSION in deploy/container/env.example and V in README.md
deploy/                settings.ini.example, systemd service + socket, nginx and Apache sites
deploy/container/      Containerfile, compose files, env.example, try (docs/CONTAINER.md); tried on GitHub (container.yml)
server/atweb/          settings (from settings.ini, the environment over it), urls
server/accounts/       Organization, User (profile, manager, companies), Device, PairingCode; manage.py setup
server/records/        synced models (Synced base: uid, org, owner, rev, deleted, clock)
server/sync/           wire.py (names/values), engine.py (apply/push/pull), views.py (API), tests.py
server/web/            browser UI (templates, static)
```

## 5. Commit format

End commit messages with:
```
Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
```

## 6. GitHub backup

GitHub (`zipclaude/activitytrack-web`) is a backup of the GitLab project: the workflow in `.github/workflows/ci.yml`
mirrors `.gitlab-ci.yml`; keep them in step. It starts by hand only ("Run workflow", or a push to a branch `ghtest/*`),
never on pushes, tags or pull requests. GitLab-only: the job `testvm` and the merge request pipelines.
GitHub-only: `container.yml`, which builds the container image (GitLab's runner has no privileges for it) on `ghtest/*` and on
every version tag, and pushes it to ghcr.io on a tag (or from `ghtest/publish-*`, to try it before the tag); the GitLab job `container` copies it to the project's registry.
