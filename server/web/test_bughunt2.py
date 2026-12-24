# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""The browser's defects of the second bug hunt (activitytrack/activitytrack#199): each test failed before its fix."""

import sqlite3
import tempfile
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import Device, User
from policies.effective import effective
from policies.models import Policy
from records.models import Client, Company, Entry, Material, Role, Segment
from web import data, ops, reporting, tests


def local(*a, fold=0):
    return datetime(*a, tzinfo=timezone.get_current_timezone(), fold=fold)


class HuntCase(TestCase):
    setUp = tests.WorkTests.setUp
    banca = "22222222-2222-4222-8222-222222222222"

    def put(self, user, type_, central=False, **fields):
        uid = ops.new_uid()
        ops.put(user, type_, uid, fields, central=central)
        return uid

    def messages(self, r):
        return [str(m) for m in r.context["messages"]]

    def policy(self, **body):
        return Policy.objects.create(org=self.org, data=body, revision=1)


class CurrentChoiceTests(HuntCase):
    """C7: a form saved for something else keeps the company, client and role the activity has."""

    def test_an_archived_client_stays_on_the_activity(self):
        client, role = self.put(self.alice, "client", name="Vecchio"), self.put(self.alice, "role", name="Capo")
        e = ops.start(self.alice, client=Client.objects.get(uid=client), role=Role.objects.get(uid=role), activity="a")
        for type_, uid in (("client", client), ("role", role)):
            ops.put(self.alice, type_, uid, {"archived": True})
        page = self.client.get(f"/attivita/{e.uid}/").content.decode()
        for uid in (client, role):
            self.assertRegex(page, f'<option value="{uid}"[^>]* selected')
        self.client.post(f"/attivita/{e.uid}/", {"action": "save", "client": client, "role": role, "activity": "b"})
        e.refresh_from_db()
        self.assertEqual((e.activity, str(e.client_id), str(e.role_id)), ("b", client, role))
        # none chosen is a choice
        self.client.post(f"/attivita/{e.uid}/", {"action": "save", "client": "", "role": "", "activity": "b"})
        e.refresh_from_db()
        self.assertEqual((e.client_id, e.role_id), (None, None))

    def test_a_managers_save_keeps_a_personal_client(self):
        client = self.put(self.alice, "client", name="Mio")
        todo = ops.save_todo(self.alice, None, {"activity": "a", "clientUid": client})
        self.client.force_login(self.boss)
        self.assertContains(self.client.get(f"/dafare/{todo}/"), "Mio")
        r = self.client.post(f"/dafare/{todo}/", {"title": "b", "client": client, "assignee": str(self.alice.pk)}, follow=True)
        e = Entry.objects.get(uid=todo)
        self.assertEqual((e.activity, str(e.client_id)), ("b", client), self.messages(r))

    def test_a_client_keeps_its_archived_company(self):
        company = self.put(self.alice, "company", name="Chiusa")
        client = self.put(self.alice, "client", name="C", companyUid=company)
        ops.put(self.alice, "company", company, {"archived": True})
        self.assertRegex(self.client.get(f"/anagrafiche/clienti/{client}/").content.decode(), f'<option value="{company}"[^>]* selected')
        self.client.post(f"/anagrafiche/clienti/{client}/", {"name": "D", "company": company})
        c = Client.objects.get(uid=client)
        self.assertEqual((c.name, str(c.company_id)), ("D", company))


class PolicyLeftTests(HuntCase):
    """C8: a phone keeps a policy until another replaces it."""

    def setUp(self):
        super().setUp()
        self.root = User.objects.create_user("root", password="x-x-x-x-x-x", org=self.org, profile="admin")
        self.client.force_login(self.root)

    def test_deleting_the_only_policy_of_a_user_unlocks_their_phone(self):
        Policy.objects.create(org=self.org, user=self.boss, data={"features": {"travel": False}}, revision=1)
        mine = Policy.objects.create(org=self.org, user=self.alice, data={"features": {"travel": False}}, revision=1)
        self.client.post(f"/policy/user-{self.alice.pk}/", {"delete": "1"})
        text = effective(User.objects.get(pk=self.alice.pk))
        self.assertTrue(text)
        self.assertNotIn("travel", text)
        mine.refresh_from_db()
        self.assertEqual((mine.data, mine.revision), ({}, 2))

    def test_leaving_a_profile_with_the_only_policy_unlocks_too(self):
        Policy.objects.create(org=self.org, profile="user", data={"features": {"travel": False}}, revision=1)
        self.client.post(f"/utenti/{self.alice.pk}/", {"username": "alice", "profile": "manager", "is_active": "on", "active": "on"})
        alice = User.objects.get(pk=self.alice.pk)
        self.assertEqual(alice.profile, "manager")
        self.assertTrue(effective(alice))
        self.assertNotIn("travel", effective(alice))


class FutureTripTests(HuntCase):
    """C9: a declared return trip gives way to the work that starts before it ends."""

    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.e = ops.start(self.alice, activity="a", at=self.now - timedelta(hours=2))

    def trip(self, start, end):
        uid = ops.new_uid()
        ops.stop(self.alice, self.e, self.now - timedelta(minutes=30))
        ops.put(self.alice, "segment", uid, {"entryUid": str(self.e.uid), "kind": "TRAVEL", "zoneId": "Europe/Rome",
                                             "startUtcMs": ops.ms(self.now + start), "endUtcMs": ops.ms(self.now + end)})
        self.e.refresh_from_db()
        return Segment.objects.get(uid=uid)

    def test_reopening_shortens_the_trip_that_has_begun(self):
        t = self.trip(timedelta(minutes=-30), timedelta(minutes=30))
        ops.reopen(self.alice, self.e)
        t.refresh_from_db()
        self.assertFalse(t.deleted)
        self.assertLess(abs(t.end_utc - self.now), timedelta(minutes=1))
        self.assertFalse(ops.overlapping(self.e))

    def test_reopening_drops_the_trip_not_begun(self):
        t = self.trip(timedelta(minutes=10), timedelta(minutes=30))
        ops.reopen(self.alice, self.e)
        t.refresh_from_db()
        self.assertTrue(t.deleted)

    def test_another_activity_started_shortens_it_too(self):
        t = self.trip(timedelta(minutes=-30), timedelta(minutes=30))
        ops.start(self.alice, activity="b")
        t.refresh_from_db()
        self.assertLess(abs(t.end_utc - self.now), timedelta(minutes=1))

    def test_a_start_on_the_start_of_the_trip_ends_it_now(self):
        t = self.trip(timedelta(minutes=-30), timedelta(minutes=30))
        ops.start(self.alice, activity="b", at=t.start_utc)
        t.refresh_from_db()
        self.assertFalse(t.deleted)
        self.assertLess(abs(t.end_utc - self.now), timedelta(minutes=1))

    def test_past_work_and_trips_already_over_stay(self):
        t = self.trip(timedelta(minutes=-30), timedelta(minutes=-10))
        ops.start(self.alice, activity="b", at=self.now - timedelta(minutes=20))
        t.refresh_from_db()
        self.assertEqual((t.deleted, ops.ms(t.end_utc)), (False, ops.ms(self.now - timedelta(minutes=10))))


class FormTests(HuntCase):
    def test_planned_only_holds_on_the_new_activity_page(self):
        """C10."""
        self.policy(entries={"source": "plannedOnly"})
        r = self.client.post("/attivita/nuova/", {"when": "now", "activity": "x"})
        self.assertContains(r, "la policy permette di iniziare solo da una voce Da fare")
        self.assertFalse(Entry.objects.filter(activity="x").exists())
        todo = ops.save_todo(self.alice, None, {"activity": "y"})
        self.client.post("/attivita/nuova/", {"when": "now", "todo": str(todo), "activity": "y"})
        self.assertEqual(Entry.objects.get(uid=todo).status, "RUNNING")

    def test_the_minute_shown_keeps_its_seconds(self):
        """C11."""
        e = ops.start(self.alice, activity="a", at=local(2026, 3, 2, 9, 0, 40))
        ops.switch(self.alice, e, ops.PAUSE, local(2026, 3, 2, 10, 0, 50))
        ops.stop(self.alice, e, local(2026, 3, 2, 11, 0, 20))
        first, second = Segment.objects.filter(entry=e).order_by("start_utc")
        r = self.client.post(f"/attivita/{e.uid}/", {"action": "segment", "segment": str(second.uid), "kind": "PAUSE",
                                                     "start": "2026-03-02T10:00", "end": "2026-03-02T11:30"}, follow=True)
        second.refresh_from_db()
        self.assertEqual((second.start_utc, second.end_utc), (local(2026, 3, 2, 10, 0, 50), local(2026, 3, 2, 11, 30)), self.messages(r))
        self.assertFalse(Entry.objects.get(uid=e.uid).needs_review)

    def test_the_second_two_oclock_of_the_night_stays_the_second(self):
        """C11, when the clocks go back."""
        e = ops.record_past(self.alice, start_at=local(2026, 10, 25, 2, 30, fold=1), end_at=local(2026, 10, 25, 4, 0), activity="a")
        s = Segment.objects.get(entry=e)
        self.client.post(f"/attivita/{e.uid}/", {"action": "segment", "segment": str(s.uid), "kind": "WORK",
                                                 "start": "2026-10-25T02:30", "end": "2026-10-25T05:00"})
        was = s.start_utc
        s.refresh_from_db()
        self.assertEqual((s.start_utc, s.end_utc), (was, local(2026, 10, 25, 5, 0)))

    def test_a_material_keeps_its_cents(self):
        """C12."""
        uid = self.put(self.alice, "material", name="Cavo", unitCostCents=1250)
        self.assertContains(self.client.get(f"/anagrafiche/materiali/{uid}/"), 'value="12,50"')
        for typed, cents in (("12,50", 1250), ("0,29", 29), ("1.15", 115), ("0", 0), ("", None)):
            self.client.post(f"/anagrafiche/materiali/{uid}/", {"name": "Cavo", "unit_cost": typed})
            self.assertEqual(Material.objects.get(uid=uid).unit_cost_cents, cents, typed)
        self.client.post(f"/anagrafiche/materiali/{uid}/", {"name": "Cavo", "unit_cost": "0"})
        self.assertContains(self.client.get(f"/anagrafiche/materiali/{uid}/"), 'value="0,00"')

    def test_a_colour_set_on_the_phone_stays(self):
        """C15."""
        for color in (0x123456, 0):
            uid = self.put(self.alice, "company", name=f"C{color}", color=color)
            self.assertContains(self.client.get(f"/anagrafiche/aziende/{uid}/"), "colore attuale")
            self.client.post(f"/anagrafiche/aziende/{uid}/", {"name": f"D{color}", "color": str(color)})
            c = Company.objects.get(uid=uid)
            self.assertEqual((c.name, c.color), (f"D{color}", color))
            self.client.post(f"/anagrafiche/aziende/{uid}/", {"name": f"D{color}", "color": ""})
            self.assertIsNone(Company.objects.get(uid=uid).color)

    def test_the_state_filter_looks_past_the_newest_500(self):
        """C16."""
        old = ops.start(self.alice, activity="ancora in corso")
        Entry.objects.bulk_create([Entry(org=self.org, owner=self.alice, uid=ops.new_uid(), status="CLOSED", activity="x", zone_id="Europe/Rome",
                                         created_utc=timezone.now() + timedelta(seconds=i),
                                         updated_utc=timezone.now(), clock={}) for i in range(501)])
        self.assertContains(self.client.get("/attivita/?status=WORK"), old.activity)


class ClockChangeTests(HuntCase):
    """C13, C14: the days of 23 and 25 hours."""

    def test_the_wall_clock_places_the_blocks(self):
        for day in (date(2026, 3, 29), date(2026, 10, 25)):
            self.assertEqual(data.wall_minute(local(day.year, day.month, day.day, 9, 15), day), 9 * 60 + 15)
            ops.record_past(self.alice, start_at=local(day.year, day.month, day.day, 9, 0), end_at=local(day.year, day.month, day.day, 10, 0, 30), activity="a")
            self.assertEqual(self.client.get(f"/attivita/occupato/?day={day}").json()["busy"], [[540, 601]])

    def test_the_hours_worked_are_the_elapsed_ones(self):
        for day, hours in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
            start = local(day.year, day.month, day.day - 1, 12)
            e = ops.record_past(self.alice, start_at=start, end_at=start + timedelta(days=2), activity="a")
            d = reporting.report(Entry.objects.filter(uid=e.uid), day, day)[day]
            self.assertEqual(d.lines[0].work, hours * 3600)


class SqliteLockTests(SimpleTestCase):
    databases = {"default"}

    def test_a_transaction_that_reads_first_waits_for_the_lock(self):
        """C21."""
        if connection.vendor != "sqlite":
            self.skipTest("SQLite only")
        from django.db import transaction
        from django.db.utils import ConnectionHandler

        with tempfile.TemporaryDirectory() as d:
            name = str(Path(d) / "x.sqlite3")
            sqlite3.connect(name).executescript("PRAGMA journal_mode=WAL; CREATE TABLE t(v); INSERT INTO t VALUES (0);")
            conn = {k: v for k, v in connection.settings_dict.items()}
            handler = ConnectionHandler({"default": {**conn, "NAME": name, "OPTIONS": {"timeout": 5}}})
            db = handler["default"]
            other = threading.Thread(target=self.write, args=(name,))
            with mock.patch.object(transaction, "get_connection", lambda using=None: db):
                with transaction.atomic(), db.cursor() as c:
                    c.execute("SELECT v FROM t")
                    c.fetchall()
                    other.start()
                    other.join(0.5)
                    c.execute("UPDATE t SET v = v + 1")
            other.join()
            with db.cursor() as c:
                c.execute("SELECT v FROM t")
                self.assertEqual(c.fetchone(), (2,))
            db.close()

    def write(self, name):
        conn = sqlite3.connect(name, timeout=5)
        conn.execute("UPDATE t SET v = v + 1")
        conn.commit()
        conn.close()


class BackAddressTest(HuntCase):
    def test_revoking_a_device_never_leaves_the_site(self):
        """Browsers read a backslash as a slash: "/\\host" is another site (found by CodeQL)."""
        self.client.force_login(self.alice)
        for back, to in (("/\\example.org", "/dispositivi/"), ("//example.org", "/dispositivi/"), ("https://example.org/", "/dispositivi/"),
                         ("/utenti/", "/utenti/")):
            device, _token = Device.create_for(self.alice, name="p")
            r = self.client.post(f"/dispositivi/{device.pk}/revoca/", {"next": back})
            self.assertEqual(to, r.url)
