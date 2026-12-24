# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""
Django's SQLite backend with transactions that take the write lock when they begin. One that reads first and writes
later fails at once with "database is locked" when another wrote in between, whatever the timeout; taking the lock
first, it waits. Django 5.1 has the option transaction_mode for this, trixie's 4.2 has not.
"""

from django.db.backends.sqlite3 import base


class DatabaseWrapper(base.DatabaseWrapper):
    def _start_transaction_under_autocommit(self):
        self.cursor().execute("BEGIN IMMEDIATE")
