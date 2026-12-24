# Container: Docker and Podman

The image `registry.gitlab.com/activitytrack/activitytrack-web` (a copy is at `ghcr.io/zipclaude/activitytrack-web`)
holds the server on Debian stable packages, for amd64 and arm64. A tag is a version (`1.0.0`); `latest` is the last
stable release, never a pre-release. The images start with the release after 1.0.0-rc-2: before it, or for a
version of your own, [build it](#building-the-image).

Everything is tried by the CI with `docker compose` and with rootless `podman-compose`; `podman compose` runs
one of the two. Below, write the one you have.

## Starting

Take the files of `deploy/container` in a folder of their own:

| Database | File | Persistent folders |
|---|---|---|
| SQLite: one organisation, a few people | `compose.yaml` | `DATA_DIR` |
| PostgreSQL, in a container of its own | `compose.postgres.yaml` | `DATA_DIR` and `POSTGRES_DATA_DIR` |

```sh
cp env.example .env && chmod 600 .env
editor .env                            # the address; with PostgreSQL also POSTGRES_PASSWORD
mkdir -p data postgres                 # Podman does not make them by itself
docker compose up -d                   # SQLite
docker compose -f compose.postgres.yaml up -d         # or PostgreSQL
```

Then the organisation and its first administrator (it asks for the password):

```sh
docker compose exec web activitytrack-web-manage setup --org "My company" --admin admin
```

With `compose.postgres.yaml` every command takes `-f compose.postgres.yaml`.

- `DATA_DIR` holds the attachments, the offline maps, the secret key and, with SQLite, the database. Keep it on a local
  disk: SQLite's locks do not work on NFS or SMB.
- `POSTGRES_DB`, `POSTGRES_USER` and `POSTGRES_PASSWORD` make the database at its first start and tell the server how
  to reach it. Changing them later does not change a database that exists.
- The folders end up owned by the users inside the containers (with rootless Podman by one of your sub-uids: look into
  them with `podman unshare`).

A PostgreSQL you already have: `compose.yaml`, with `ATWEB_DATABASE_ENGINE=postgresql`, `ATWEB_DATABASE_HOST`,
`ATWEB_DATABASE_NAME`, `ATWEB_DATABASE_USER` and `ATWEB_DATABASE_PASSWORD` in `.env`.

## HTTPS

Phones need an HTTPS address. The container speaks plain HTTP on `127.0.0.1:8000` (`HTTP_BIND`, `HTTP_PORT`), for a
reverse proxy on the same machine. It must pass `Host` and set `X-Forwarded-For` and `X-Forwarded-Proto`. Caddy does
so by itself, and gets the certificate:

```
at.example.com {
	reverse_proxy 127.0.0.1:8000
}
```

nginx: the `location /` of `deploy/nginx-site.conf` with `proxy_pass http://127.0.0.1:8000;`, and `client_max_body_size`.
The other locations are not needed: the server sends the static files and the attachments itself.

The limit on wrong passwords counts them by address, which it takes from `X-Forwarded-For` when the request
comes from `ATWEB_SERVER_TRUSTED_PROXIES`. The example trusts the private networks, where the engines put the host: if
you publish the port on the local network (`HTTP_BIND=0.0.0.0`), narrow it to the proxy's address.

## Settings

Any key of [`settings.ini`](../deploy/settings.ini.example) is a variable of `.env`: `ATWEB_<SECTION>_<KEY>`, for example
`ATWEB_MAIL_HOST` for `[mail] host`. An empty one counts as not set. With `_FILE` at the end the value is read from
a file, for a secret: `ATWEB_DATABASE_PASSWORD_FILE=/run/secrets/db`. The variables win over a `settings.ini` mounted at
`/etc/activitytrack-web/settings.ini`, which is not needed.

After a change: `docker compose up -d`.

## Updating and backup

Back up first: stopping the server is the simple way, and with SQLite `DATA_DIR` is all there is.

```sh
docker compose stop && sudo tar -czf activitytrack-$(date +%F).tar.gz data && docker compose start
# PostgreSQL, besides DATA_DIR:
docker compose -f compose.postgres.yaml exec -T db pg_dump -U activitytrack activitytrack > activitytrack.sql
```

Then set the new `ATWEB_VERSION` in `.env`, `docker compose pull` and `docker compose up -d`: the database is
updated at the start. PostgreSQL's major version (`POSTGRES_VERSION`) cannot just be changed: dump, start with an empty
`POSTGRES_DATA_DIR`, restore.

## Starting at boot

Docker restarts the containers by itself. Rootless Podman: `loginctl enable-linger` for the user and
`systemctl --user enable podman-restart.service`, with `restart: always` in the compose file.

## Building the image

From the root of the repository:

```sh
docker build -t localhost/activitytrack-web:dev -f deploy/container/Containerfile .
deploy/container/try "docker compose" compose.yaml localhost/activitytrack-web dev      # tries it
```

and in `.env` `ATWEB_IMAGE=localhost/activitytrack-web`, `ATWEB_VERSION=dev`.
