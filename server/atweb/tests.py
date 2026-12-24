# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""The settings: the file, the environment over it, the container's files (docs/CONTAINER.md)."""

import configparser
import ipaddress
import os
import re
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from django.conf import settings
from django.test import RequestFactory, SimpleTestCase, override_settings

from atweb import __version__, config
from web.auth import client_address

ROOT = Path(__file__).resolve().parent.parent.parent


class EnvironmentTests(SimpleTestCase):
    def read(self, environ, text="[server]\nbase_url = https://file.example.com\n"):
        ini = configparser.ConfigParser(interpolation=None)
        ini.read_string(text)
        config.environment(ini, environ)
        return ini

    def test_a_variable_wins_over_the_file(self):
        ini = self.read({"ATWEB_SERVER_BASE_URL": "https://env.example.com", "ATWEB_DATABASE_PASSWORD": "a%b=c", "ATWEB_MAPS_MAX_ZOOM": "9"})
        self.assertEqual(ini.get("server", "base_url"), "https://env.example.com")
        self.assertEqual(ini.get("database", "password"), "a%b=c")
        self.assertEqual(ini.getint("maps", "max_zoom"), 9)

    def test_an_empty_or_foreign_one_changes_nothing(self):
        ini = self.read({"ATWEB_SERVER_BASE_URL": " ", "ATWEB_CONFIG": "/x", "ATWEB_WORKERS": "3", "ATWEB_SERVER": "x", "SERVER_BASE_URL": "y"})
        self.assertEqual({s: dict(ini[s]) for s in ini.sections()}, {"server": {"base_url": "https://file.example.com"}})

    def test_a_secret_is_read_from_its_file_and_wins(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write("s3cret\n")
            f.flush()
            ini = self.read({"ATWEB_DATABASE_PASSWORD_FILE": f.name, "ATWEB_DATABASE_PASSWORD": "other"})
        self.assertEqual(ini.get("database", "password"), "s3cret")

    def settings(self, expression, **environ):
        """[expression] on the settings of a process with these variables."""
        with tempfile.TemporaryDirectory() as data:
            env = {k: v for k, v in os.environ.items() if not k.startswith("ATWEB_")}
            env.update(environ, ATWEB_CONFIG=os.devnull, ATWEB_SERVER_DATA_DIR=data)
            code = f"from atweb import settings as s; print({expression})"
            return subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, check=True, capture_output=True, text=True).stdout.strip()

    def test_the_host_of_the_address_is_allowed_without_saying_it(self):
        self.assertEqual(self.settings("s.ALLOWED_HOSTS", ATWEB_SERVER_BASE_URL="https://at.example.com/x"), "['at.example.com', 'localhost', '127.0.0.1']")
        self.assertEqual(self.settings("s.ALLOWED_HOSTS", ATWEB_SERVER_ALLOWED_HOSTS="a.example.com"), "['a.example.com']")

    def test_whitenoise_only_when_asked(self):
        on = "any('whitenoise' in m for m in s.MIDDLEWARE)"
        self.assertEqual(self.settings(on), "False")
        self.assertEqual(self.settings(on, ATWEB_SERVER_SERVE_STATIC="true"), "True")

    @unittest.skipUnless(find_spec("whitenoise"), "needs whitenoise")
    def test_the_static_files_under_a_path_too(self):
        code = (
            "import os; os.environ['DJANGO_SETTINGS_MODULE'] = 'atweb.settings'; import django; django.setup(); "
            "from django.core.management import call_command; call_command('collectstatic', verbosity=0, interactive=False); "
            "from django.test import Client; r = Client().get('/static/web/app.css', headers={'host': 'at.example.com'}); "
            "print(r.status_code, r['Content-Type'].split(';')[0])"
        )
        for base in ("https://at.example.com", "https://at.example.com/activitytrack"):
            with tempfile.TemporaryDirectory() as data:
                env = {k: v for k, v in os.environ.items() if not k.startswith("ATWEB_")}
                env.update(ATWEB_CONFIG=os.devnull, ATWEB_SERVER_DATA_DIR=data, ATWEB_SERVER_BASE_URL=base, ATWEB_SERVER_SERVE_STATIC="true")
                r = subprocess.run([sys.executable, "-c", code], cwd=settings.BASE_DIR, env=env, capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "200 text/css", (base, r.stderr[-800:]))


class ProxyTests(SimpleTestCase):
    def address(self, remote, forwarded="198.51.100.7, 203.0.113.9"):
        return client_address(RequestFactory().get("/", REMOTE_ADDR=remote, HTTP_X_FORWARDED_FOR=forwarded))

    def test_only_a_trusted_proxy_is_believed(self):
        self.assertEqual(self.address("10.89.0.1"), "10.89.0.1")
        with override_settings(TRUSTED_PROXIES=[ipaddress.ip_network("10.89.0.0/24"), ipaddress.ip_network("fc00::/7")]):
            self.assertEqual(self.address("10.89.0.1"), "203.0.113.9")
            self.assertEqual(self.address("::ffff:10.89.0.1"), "203.0.113.9")
            self.assertEqual(self.address("fd00::1"), "203.0.113.9")
            self.assertEqual(self.address("10.90.0.1"), "10.90.0.1")
            self.assertEqual(self.address("10.89.0.1", ""), "10.89.0.1")
        self.assertEqual(self.address("127.0.0.1"), "203.0.113.9")


class ContainerFilesTests(SimpleTestCase):
    def setUp(self):
        self.folder = ROOT / "deploy" / "container"
        if not self.folder.is_dir():
            self.skipTest("not in this install")

    def test_the_example_names_this_version(self):
        self.assertIn(f"\nATWEB_VERSION={__version__}\n", (self.folder / "env.example").read_text())

    def test_the_readme_names_this_version(self):
        if not (ROOT / "README.md").is_file():
            self.skipTest("not in the package")
        self.assertIn(f"\nV={__version__}\n", (ROOT / "README.md").read_text())

    def test_every_variable_of_the_compose_files_is_in_the_example(self):
        example = (self.folder / "env.example").read_text()
        for name in ("compose.yaml", "compose.postgres.yaml"):
            used = set(re.findall(r"\$\{(\w+)", (self.folder / name).read_text())) - {"ATWEB_IMAGE"}
            self.assertEqual({v for v in used if f"{v}=" not in example}, set(), name)
