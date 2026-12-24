# ActivityTrack Web

The web companion and sync server of
[ActivityTrack](https://gitlab.com/activitytrack/activitytrack), the Android
app for freelancers and technicians who work for several companies, on
their clients, in different roles.

The app stays fully usable offline; ActivityTrack Web adds a second copy
of each phone's data on a server of your own, kept in sync both ways, and
the things a single phone cannot do: central master data, several users
with profiles, read-only access for client companies, and policies for the
phones edited from a browser.

Status: release candidate of 1.0, released together with the app and the PC interfaces (the server and every
device must be on the same version of 1.0). What changed: [CHANGELOG.md](CHANGELOG.md).

**Install it**: [with Docker or Podman](#with-docker-or-podman), or [with a package](#with-a-package-debian-and-ubuntu)
on Debian and Ubuntu; other systems in [docs/INSTALL.md](docs/INSTALL.md).

## Purpose

- **A cloud for the app, on your server.** Every phone's activities,
  to-dos, expenses, consumables, attachments and master data reach the
  server, and changes made on the server or on another phone reach the
  phone. Losing or replacing a phone loses nothing.
- **Work from the browser.** The same work as the app from a computer:
  start and stop activities, complete the details, plan to-dos, look at
  the agenda and the reports.
- **One organisation, many users.** Central companies, clients, roles,
  presets and consumables for everyone; each user may still add their own
  when the policy allows it. Managers see their team; a client company's
  administration gets a read-only account for its reports.
- **Phones managed centrally.** The administrator edits the phones' policy
  (which features, fields and settings, locked or hidden) on a web page;
  every phone applies it at its next sync.
- **Management systems stay on the phone.** The app's plugins (Antares,
  ServiceDesk Plus…) run on the phone; their tickets and the activities
  done on them travel through the server like any other data and can be
  worked on the web, then the phone sends them to the management system.

## Features

| Area | What it does |
|---|---|
| Sync | Both ways, offline-first: the phone logs every change (SQLite triggers), pushes only the fields that changed and pulls what changed on the server since its last cursor. The later change wins field by field, with the phone's clock offset corrected. Deletes travel as tombstones. |
| Pairing | The web page shows a one-time QR code (10 minutes); the app reads it with its camera, or the link is pasted. With a self-signed certificate the code carries the server key's fingerprint, and the phone pins it. Phones can be revoked from the web. |
| Profiles | Administrator, Manager, User, Company reader. |
| Master data | Central (made on the web, read-only for users) or personal (made on a phone, synced only to that user's phones), marked in the app's lists. A central record adopts a personal one with the same name or code. |
| Browser pages | Home, activities, to-dos (assigned to others too), agenda, absences, trash, master data, phones and PCs, users; on a phone's screen too. Italian, English, German, Spanish; dates, times, theme and colour as each user prefers. |
| Reports | Summary by company and client, detail by activity or segment, columns to choose and sort, print, export in CSV, XML and JSON; the **timesheet** of a month as ODS, XLSX or CSV, with its formulas. |
| Security | Second factor at login (authenticator app or email), limit on wrong passwords, strict Content-Security-Policy ([docs/SECURITY.md](docs/SECURITY.md)). |
| Updates | The server follows the signed update manifest, keeps the packages and offers them to the phones and PCs. |
| Offline maps | Prepared from OpenStreetMap data and sent to the phones ([docs/OFFLINE-MAPS.md](docs/OFFLINE-MAPS.md)). |
| Attachments | Photos, receipts, voice notes and files travel after their record, checked by SHA-256; downloads on Wi-Fi or when an attachment is opened. Size limit set on the server. |
| Plugins | One phone per user sends to the management systems (chosen on the Phones page); entries closed or deleted on the web are sent or deleted there by that phone. |
| Conflicts | Two running activities, overlapping segments after a merge ("to check"), and records the server refused are shown on the phone, with "discard the change". |
| Policies | Per organisation, per profile, per user, merged key by key; a graphical editor built from the app's own policy catalog, checked before saving; optional signature with the organisation's certificate. |
| Push | None: the phone syncs after its changes, while the app is open and every 15 minutes (no Firebase). |

What does not travel: location samples (km and travel times do), the call
log, the plugins' secrets and their export bookkeeping.

## Technical specification

| | |
|---|---|
| Platform | Debian 13 "trixie": **only packages from the Debian stable repositories**, in the container image too (amd64, arm64); also Debian 14, Ubuntu 24.04 / 26.04, RHEL / Oracle Linux 9, Arch, FreeBSD |
| Language and framework | Python 3.13, Django 4.2 LTS (`python3-django`, kept by Debian security); runs on Django 5.2 too |
| Application server | gunicorn 23 under systemd (socket activation, hardened unit) |
| Web server | nginx 1.26 or Apache 2.4 (reverse proxy); at the root of a host or under a path of an existing site. In front of the container any reverse proxy: the server sends the static files itself (`python3-whitenoise`) |
| Database | PostgreSQL 17 (`python3-psycopg`) or SQLite 3.46 for small installations |
| Passwords | Argon2id (`python3-argon2`) |
| QR codes | `python3-segno` (SVG) |
| Cryptography | `python3-cryptography`: policy signatures, certificate fingerprints |
| Browser side | server-rendered HTML, plain JavaScript files; no npm, no bundler, no CDN |
| API | JSON over HTTPS, bearer device tokens stored hashed; `api/v1/pair`, `sync/push`, `sync/pull`, `sync/head`, `files/<uid>`, `policy` |
| Attachments | stored under the data folder; sent by Django, or by nginx (`X-Accel-Redirect`) / Apache (`X-Sendfile`) after the permission check |
| Tenancy | one organisation per installation; every record carries its organisation, ready for several |
| Languages | Italian first, English, German, Spanish |
| License | GPL-3.0-or-later |

The Android side (schema, triggers, sync engine, pairing, QR reader) lives
in the app's repository; its tests run the sync engine against a real
ActivityTrack Web.

## Documentation

| Document | |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | requirements, stack, components, profiles, central and personal master data, policies, plugins |
| [docs/SYNC.md](docs/SYNC.md) | sync protocol v1: records, change log, clocks, revisions, endpoints, first sync, pairing, conflicts |
| [activitytrack-doc](https://gitlab.com/activitytrack/activitytrack-doc) | administrator's manual, Italian and English (`manual/server`): users and profiles, phones, policies, reports, backups; PDF in the documentation release and in the package `activitytrack-doc` |
| [docs/SECURITY.md](docs/SECURITY.md) | what protects the server, what the administrator does, the security review |
| [docs/INSTALL.md](docs/INSTALL.md) | installation: packages for Debian 13/14 and Ubuntu 24.04/26.04, tarball or clone for those and RHEL / Oracle Linux, Arch, FreeBSD; nginx or Apache, at a host's root or under a path |
| [docs/CONTAINER.md](docs/CONTAINER.md) | Docker and Podman: compose files, HTTPS, settings, backup, updates, building the image |
| [CHANGELOG.md](CHANGELOG.md) | changes of every release |

## Installation

Phones need an **HTTPS** address, so every way ends with a reverse proxy in front of the server.

### With Docker or Podman

The image is `registry.gitlab.com/activitytrack/activitytrack-web`, with a copy at `ghcr.io/zipclaude/activitytrack-web`,
from 1.0.0-rc-3 on. Take the compose files of the release you want:

```sh
V=1.0.0-rc-3
mkdir activitytrack && cd activitytrack
for f in compose.yaml compose.postgres.yaml env.example; do
	curl -fLO "https://gitlab.com/activitytrack/activitytrack-web/-/raw/v$V/deploy/container/$f"
done
cp env.example .env && chmod 600 .env
editor .env                      # ATWEB_SERVER_BASE_URL; with PostgreSQL also POSTGRES_PASSWORD
```

**SQLite**, for one organisation and a few people: the only thing to choose is the folder of the data, `DATA_DIR`.

```sh
mkdir -p data
docker compose up -d
docker compose exec web activitytrack-web-manage setup --org "My company" --admin admin
```

**PostgreSQL**, in a container of its own: its database, user, password, version and folder are in the same `.env`.

```sh
mkdir -p data postgres
docker compose -f compose.postgres.yaml up -d
docker compose -f compose.postgres.yaml exec web activitytrack-web-manage setup --org "My company" --admin admin
```

With Podman write `podman-compose` instead of `docker compose`; it needs no root. The server listens on `127.0.0.1:8000`:
with Caddy, `reverse_proxy 127.0.0.1:8000` is the whole site. To update, change `ATWEB_VERSION` in `.env`, then
`docker compose pull` and `docker compose up -d`. nginx, a PostgreSQL you already have, secrets in files, backup and
start at boot: [docs/CONTAINER.md](docs/CONTAINER.md).

### With a package: Debian and Ubuntu

Debian 13 and 14, Ubuntu 24.04 and 26.04, from the [releases](https://gitlab.com/activitytrack/activitytrack-web/-/releases):

```sh
apt install ./activitytrack-web_<version>-1-deb13_all.deb        # or -deb14, -ubuntu24.04, -ubuntu26.04
editor /etc/activitytrack-web/settings.ini
activitytrack-web-manage setup --org "My company" --admin admin
systemctl enable --now activitytrack-web.socket
```

then nginx or Apache with the examples in `/usr/share/activitytrack-web/deploy/`. The settings, PostgreSQL, the
certificate and the other systems (tarball or clone): [docs/INSTALL.md](docs/INSTALL.md).

## Development

```sh
apt install python3-django python3-segno python3-argon2 python3-cryptography python3-psycopg python3-whitenoise libjs-jquery gettext
cd server
printf '[server]\ndebug = true\n' > local_settings.ini
python3 manage.py migrate
python3 manage.py setup --org Test --admin admin
python3 manage.py runserver
python3 manage.py test
python3 manage.py sync_schema      # the wire schema the app is checked against
```

CI runs the tests in a `debian:trixie` container with apt packages only,
on SQLite and PostgreSQL; the container image is built and tried on GitHub with Docker and Podman.
`docs/ROADMAP.md` keeps the phases of the first development.

## License

Copyright © 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>.

ActivityTrack Web is free software under the GNU General Public License, version 3 or (at your option) any later version (`GPL-3.0-or-later`, text in [LICENSE](LICENSE)), without any warranty. Every file that can carry a comment starts with its `SPDX-License-Identifier` and `SPDX-FileCopyrightText` lines; the others (JSON, test data, images) are under the same licence.

Part of the icons have the shape of Material Icons (Google, Apache License 2.0, text in [LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt)): `server/web/templates/web/_icons.html` names them. The offline maps are made from data © OpenStreetMap contributors (ODbL) with the Protomaps basemap.
