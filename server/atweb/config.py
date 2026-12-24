# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""settings.ini, the only file an administrator edits (docs/INSTALL.md), and the environment over it (docs/CONTAINER.md)."""

import configparser
import os
from pathlib import Path

DEFAULT_PATH = "/etc/activitytrack-web/settings.ini"
# ATWEB_<SECTION>_<KEY> sets [section] key, ATWEB_<SECTION>_<KEY>_FILE the file it is read from (a secret)
SECTIONS = ("server", "database", "files", "maps", "policy", "updates", "mail")
DEV_PATH = Path(__file__).resolve().parent.parent / "local_settings.ini"


def load():
    path = os.environ.get("ATWEB_CONFIG")
    if not path:
        path = DEFAULT_PATH if os.path.exists(DEFAULT_PATH) else str(DEV_PATH)
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(path, encoding="utf-8")
    environment(ini, os.environ)
    return ini


def environment(ini, environ):
    """The variables win over the file; an empty one counts as not set (compose files pass those)."""
    # sorted: the plain name comes before its _FILE, which wins
    for name in sorted(environ):
        section, _, key = name.removeprefix("ATWEB_").lower().partition("_")
        value = environ[name]
        if not name.startswith("ATWEB_") or section not in SECTIONS or not key or not value.strip():
            continue
        if key.endswith("_file"):
            key, value = key.removesuffix("_file"), Path(value).read_text(encoding="utf-8").strip()
        if not ini.has_section(section):
            ini.add_section(section)
        ini.set(section, key, value)


def secret_key(ini, data_dir):
    """The key from the ini, else a file under the data folder made on first start."""
    key = ini.get("server", "secret_key", fallback="").strip()
    if key:
        return key
    path = Path(data_dir) / "secret_key"
    if not path.exists():
        import secrets
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(50))
    return path.read_text().strip()
