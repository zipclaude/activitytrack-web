# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""The sync defects of the second bug hunt (activitytrack/activitytrack#199): each test failed before its fix."""

import time
from datetime import datetime, timezone as tz
from importlib import import_module
from unittest import mock

from django.apps import apps

from accounts.models import Device
from records.models import Client, Company, Contact, Entry, EntryMaterial, Expense, Role, Segment
from sync import engine
from sync.models import Counter
from sync.tests import H, T0, SyncTestCase, entry_fields, uid
from web import ops


def seg(entry, **over):
    return {"entryUid": entry, "kind": "WORK", "startUtcMs": T0, "zoneId": "Europe/Rome", "planned": False, **over}


def at(ms):
    return datetime.fromtimestamp(ms / 1000, tz=tz.utc)


class HuntCase(SyncTestCase):
    def setUp(self):
        super().setUp()
        self.phone = self.pair(self.alice)

    def delete(self, type_, uid_, t=T0 + 1):
        return {"type": type_, "uid": uid_, "op": "delete", "time": t}

    def states(self, results):
        return [(r["status"], r.get("detail")) for r in results]

    def running(self):
        e, s = uid(), uid()
        self.push(self.phone, [self.upsert("entry", e, entry_fields(mode="WORK"), T0), self.upsert("segment", s, seg(e), T0)])
        return e, s

    def segments(self, e):
        rows = Segment.objects.filter(entry=e, deleted=False).order_by("start_utc")
        return [(s.kind, engine.wire.fields_of(Segment)["startUtcMs"].get(s), engine.wire.fields_of(Segment)["endUtcMs"].get(s)) for s in rows]


class MergeOpenSegmentTests(HuntCase):
    """P1 (C1): what another node opened meanwhile is merged, not a reason to refuse for ever."""

    def pause_elsewhere(self, e, s, start):
        pause = uid()
        res = self.push(self.pair(self.alice), [
            self.upsert("segment", s, {"endUtcMs": start}, start), self.upsert("segment", pause, seg(e, kind="PAUSE", startUtcMs=start), start),
            self.upsert("entry", e, {"mode": "PAUSE"}, start)])
        self.assertEqual({r["status"] for r in res}, {"applied"})
        return pause

    def close(self, e, s, t):
        return self.push(self.phone, [self.upsert("segment", s, {"endUtcMs": t}, t),
                                      self.upsert("entry", e, {"status": "CLOSED", "mode": None, "closedUtcMs": t}, t)])

    def test_closing_ends_the_segment_opened_elsewhere(self):
        e, s = self.running()
        pause = self.pause_elsewhere(e, s, T0 + H)
        cursor = engine.head(self.org)
        res = self.close(e, s, T0 + 3 * H)
        self.assertNotIn("error", [r["status"] for r in res], res)
        entry = Entry.objects.get(uid=e)
        self.assertEqual((entry.status, entry.mode, entry.needs_review), ("CLOSED", None, True))
        self.assertIn(("PAUSE", T0 + H, T0 + 3 * H), self.segments(e))
        # the answer is the record as merged, and every node pulls both
        self.assertTrue(res[1]["record"]["fields"]["needsReview"])
        self.assertEqual({r["uid"] for r in self.pull(self.phone, cursor)["records"]}, {e, s, pause})
        self.assertGreater(Segment.objects.get(uid=pause).clock["end_utc"], T0 + 3 * H)

    def test_a_segment_begun_after_the_close_is_dropped(self):
        e, s = self.running()
        pause = self.pause_elsewhere(e, s, T0 + 3 * H)
        self.close(e, s, T0 + 2 * H)
        entry = Entry.objects.get(uid=e)
        self.assertEqual((entry.status, entry.mode), ("CLOSED", None))
        self.assertTrue(Segment.objects.get(uid=pause).deleted)

    def test_two_switches_keep_the_later_one_open(self):
        for mine, theirs in ((2 * H, H), (H, 2 * H)):
            e, s = self.running()
            self.pause_elsewhere(e, s, T0 + theirs)
            travel = uid()
            res = self.push(self.phone, [
                self.upsert("segment", s, {"endUtcMs": T0 + mine}, T0 + mine),
                self.upsert("segment", travel, seg(e, kind="TRAVEL", startUtcMs=T0 + mine), T0 + mine),
                self.upsert("entry", e, {"mode": "TRAVEL"}, T0 + mine)])
            self.assertNotIn("error", [r["status"] for r in res], res)
            last = "TRAVEL" if mine > theirs else "PAUSE"
            entry = Entry.objects.get(uid=e)
            self.assertEqual((entry.status, entry.mode, entry.needs_review), ("RUNNING", last, True))
            opened = [x for x in self.segments(e) if x[2] is None]
            self.assertEqual(opened, [(last, T0 + 2 * H, None)])
            self.assertIn(T0 + 2 * H, [x[2] for x in self.segments(e) if x[1] == T0 + H])

    def test_a_suspension_leaves_open_what_another_node_opened(self):
        e, s = self.running()
        self.pause_elsewhere(e, s, T0 + H)
        res = self.push(self.phone, [self.upsert("segment", s, {"endUtcMs": T0 + 2 * H}, T0 + 2 * H), self.upsert("entry", e, {"mode": None}, T0 + 2 * H)])
        self.assertNotIn("error", [r["status"] for r in res], res)
        self.assertEqual(res[1]["status"], "conflict")
        self.assertEqual(Entry.objects.get(uid=e).mode, "PAUSE")

    def test_a_push_inconsistent_by_itself_is_still_refused(self):
        e, s = self.running()
        res = self.push(self.phone, [self.upsert("segment", s, {"note": "x"}, T0 + 1),
                                     self.upsert("entry", e, {"status": "CLOSED", "closedUtcMs": T0 + H}, T0 + 1)])
        self.assertEqual(self.states(res), [("error", "closed_open_segment")] * 2)
        res = self.push(self.phone, [self.upsert("segment", s, {"endUtcMs": T0 + H}, T0 + 1), self.upsert("entry", e, {"mode": "PAUSE"}, T0 + 1),
                                     self.upsert("segment", uid(), seg(e, kind="PAUSE", startUtcMs=T0 + H), T0 + 1),
                                     self.upsert("segment", uid(), seg(e, kind="PAUSE", startUtcMs=T0 + 2 * H), T0 + 1)])
        self.assertEqual({r.get("detail") for r in res}, {"open_segments"})
        self.assertEqual(Entry.objects.get(uid=e).status, "RUNNING")


class RestoredServerTests(HuntCase):
    def test_a_cursor_ahead_of_the_server_is_told(self):
        """P2 (C2): a database restored from a backup; the device must know."""
        self.running()
        head = engine.head(self.org)
        self.assertEqual(self.pull(self.phone, head)["records"], [])
        r = self.client.get(f"/api/v1/sync/pull?cursor={head + 1}", HTTP_AUTHORIZATION=f"Bearer {self.phone}")
        self.assertEqual((r.status_code, r.json()), (409, {"error": "cursor_ahead", "rev": head}))
        r = self.client.get(f"/api/v1/sync/pull?cursor={'9' * 40}", HTTP_AUTHORIZATION=f"Bearer {self.phone}")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.pull(self.phone, -5)["records"]), 2)


class PageTests(HuntCase):
    """P3 (C5, C22) and C3."""

    def pages(self, token, cursor=0, limit=1):
        out = []
        while True:
            page = self.pull(token, cursor, limit)
            out.append(page)
            self.assertGreaterEqual(page["cursor"], cursor)
            cursor = page["cursor"]
            if not page["more"]:
                return out

    def todo(self, user, **fields):
        return ops.save_todo(user, None, {"activity": "job", **fields})

    def test_a_page_brings_what_its_records_refer_to(self):
        company, client, e, s = uid(), uid(), uid(), uid()
        self.push(self.phone, [
            self.upsert("company", company, {"name": "Acme"}, T0), self.upsert("client", client, {"name": "C", "companyUid": company}, T0),
            self.upsert("entry", e, entry_fields(status="CLOSED", clientUid=client), T0), self.upsert("segment", s, seg(e, endUtcMs=T0 + H), T0)])
        # edited later, in an order that leaves every parent after its child
        self.push(self.phone, [self.upsert("entry", e, {"notes": "n"}, T0 + 1)])
        self.push(self.phone, [self.upsert("client", client, {"name": "C2"}, T0 + 1)])
        self.push(self.phone, [self.upsert("company", company, {"name": "A2"}, T0 + 1)])
        pages = self.pages(self.pair(self.alice, "nuovo"))
        self.assertEqual([r["type"] for r in pages[0]["records"]], ["company", "client", "entry", "segment"])
        have = set()
        for page in pages:
            for r in page["records"]:
                have.add(r["uid"])
                for name, value in r["fields"].items():
                    if name.endswith("Uid") and value:
                        self.assertIn(value, have, (r["type"], name))
        self.assertEqual(have, {company, client, e, s})

    def test_a_revision_is_never_cut_in_two(self):
        e = self.todo(self.alice)
        for i in range(3):
            ops.add_segment(self.alice, Entry.objects.get(uid=e), start_at=at(T0 + i * H), end_at=at(T0 + (i + 1) * H), kind="WORK")
        # rows of one revision, as an older server's reassignment left them
        Segment.objects.filter(entry=e).update(rev=engine.head(self.org))
        got = [r["uid"] for page in self.pages(self.phone, limit=2) for r in page["records"]]
        self.assertEqual(len(set(got)), 4)

    def test_a_reassignment_reaches_both_whole(self):
        e = self.todo(self.alice)
        for i in range(3):
            ops.add_segment(self.alice, Entry.objects.get(uid=e), start_at=at(T0 + i * H), end_at=at(T0 + (i + 1) * H), kind="WORK")
        cursor = engine.head(self.org)
        ops.assign(self.admin, Entry.objects.get(uid=e), self.bob)
        revs = list(Segment.objects.filter(entry=e).values_list("rev", flat=True)) + [Entry.objects.get(uid=e).rev]
        self.assertEqual(len(set(revs)), 4)
        self.assertEqual(sum(len(p["gone"]) for p in self.pages(self.phone, cursor, 2)), 4)
        got = {r["uid"] for p in self.pages(self.pair(self.bob), cursor, 2) for r in p["records"]}
        self.assertEqual(len(got), 4)

    def test_assigned_away_and_back_stays(self):
        e = self.todo(self.alice)
        cursor = engine.head(self.org)
        for to in (self.bob, self.alice):
            ops.assign(self.admin, Entry.objects.get(uid=e), to)
        for start, limit in ((cursor, 500), (0, 500), (cursor, 1)):
            pages = self.pages(self.phone, start, limit)
            self.assertEqual([g for p in pages for g in p["gone"]], [], (start, limit))
            self.assertIn(str(e), [r["uid"] for p in pages for r in p["records"]])
        self.assertEqual([g["uid"] for p in self.pages(self.pair(self.bob)) for g in p["gone"]], [str(e)])


class MasterInUseTests(HuntCase):
    """P4 (S5, C4): master data that live records use is never deleted under them."""

    def setUp(self):
        super().setUp()
        self.company, self.cl, self.contact, self.e = uid(), uid(), uid(), uid()
        self.push(self.phone, [
            self.upsert("company", self.company, {"name": "Acme"}, T0), self.upsert("client", self.cl, {"name": "C", "companyUid": self.company}, T0),
            self.upsert("contact", self.contact, {"name": "Rossi", "clientUid": self.cl}, T0),
            self.upsert("entry", self.e, entry_fields(status="CLOSED", clientUid=self.cl, contactUid=self.contact), T0)])

    def test_a_devices_delete_is_answered_with_the_live_record(self):
        for type_, uid_, model in (("contact", self.contact, Contact), ("client", self.cl, Client), ("company", self.company, Company)):
            res = self.push(self.phone, [self.delete(type_, uid_)])[0]
            self.assertEqual((res["status"], res["detail"], res["record"]["deleted"]), ("conflict", "in_use", False))
            self.assertIn("name", res["record"]["fields"])
            self.assertFalse(model.objects.get(uid=uid_).deleted)

    def test_released_in_the_same_push_it_goes_in_any_order(self):
        # the app's delete of a contact: the row goes, then the entries' reference
        res = self.push(self.phone, [self.delete("contact", self.contact), self.upsert("entry", self.e, {"contactUid": None}, T0 + 1)])
        self.assertEqual(self.states(res), [("applied", None)] * 2)
        res = self.push(self.phone, [self.delete("company", self.company), self.delete("client", self.cl), self.delete("entry", self.e)])
        self.assertEqual(self.states(res), [("applied", None)] * 3)
        self.assertTrue(all(r["record"]["deleted"] for r in res))

    def test_a_client_and_its_company_come_back_in_an_order_the_app_can_store(self):
        # the 1.0.0-rc-1 app stores the answers one by one: the client's names a company it has just deleted
        changes = [self.delete("contact", self.contact), self.delete("client", self.cl), self.delete("company", self.company)]
        res = self.push(self.phone, changes)
        self.assertEqual([r["status"] for r in res], ["error", "error", "conflict"])
        res = self.push(self.phone, changes[:2])
        self.assertEqual([r["status"] for r in res], ["error", "conflict"])
        self.assertEqual(self.push(self.phone, changes[:1])[0]["status"], "conflict")

    def test_a_merged_duplicate_hands_over_what_uses_it(self):
        # the phone adopted the central "Acme" and deletes its own; an activity made meanwhile still names it
        central = uid()
        engine.apply(self.admin, self.upsert("company", central, {"name": "Acme"}, T0), central=True)
        cursor = engine.head(self.org)
        res = self.push(self.phone, [self.delete("company", self.company)])[0]
        self.assertEqual((res["status"], res["record"]["deleted"]), ("applied", True))
        self.assertEqual(str(Client.objects.get(uid=self.cl).company_id), central)
        self.assertIn(self.cl, [r["uid"] for r in self.pull(self.phone, cursor)["records"]])

    def test_work_on_a_client_deleted_elsewhere_brings_it_back_archived(self):
        self.push(self.phone, [self.delete("entry", self.e), self.delete("client", self.cl), self.delete("company", self.company)])
        late = uid()
        res = self.push(self.phone, [self.upsert("entry", late, entry_fields(status="CLOSED", clientUid=self.cl), T0)])[0]
        self.assertEqual((res["status"], res["record"]["fields"]["clientUid"]), ("applied", self.cl))
        for model, uid_ in ((Client, self.cl), (Company, self.company)):
            rec = model.objects.get(uid=uid_)
            self.assertEqual((rec.deleted, rec.archived), (False, True))

    def test_a_child_of_a_deleted_activity_is_a_tombstone(self):
        self.push(self.phone, [self.delete("entry", self.e)])
        s = uid()
        res = self.push(self.phone, [self.upsert("segment", s, seg(self.e, endUtcMs=T0 + H), T0)])[0]
        self.assertEqual((res["status"], res["record"]["deleted"]), ("conflict", True))
        self.assertTrue(Segment.objects.get(uid=s).deleted)

    def test_a_deleted_segment_leaves_its_expense(self):
        s, x = uid(), uid()
        self.push(self.phone, [self.upsert("segment", s, seg(self.e, endUtcMs=T0 + H), T0),
                               self.upsert("expense", x, {"entryUid": self.e, "segmentUid": s, "amountCents": 1, "description": "x", "createdUtcMs": T0}, T0)])
        cursor = engine.head(self.org)
        self.push(self.phone, [self.delete("segment", s)])
        self.assertIsNone(Expense.objects.get(uid=x).segment_id)
        self.assertIn(x, [r["uid"] for r in self.pull(self.phone, cursor)["records"]])

    def test_the_web_refuses_and_offers_the_archive(self):
        self.client.force_login(self.alice)
        for kind, uid_, model in (("aziende", self.company, Company), ("clienti", self.cl, Client)):
            r = self.client.post(f"/anagrafiche/{kind}/{uid_}/", {"delete": "1"})
            self.assertContains(r, "in uso")
            self.assertContains(r, 'name="archive"')
            self.assertFalse(model.objects.get(uid=uid_).deleted)
            self.client.post(f"/anagrafiche/{kind}/{uid_}/", {"archive": "1"})
            self.assertTrue(model.objects.get(uid=uid_).archived)
        role = ops.new_uid()
        ops.put(self.alice, "role", role, {"name": "R"})
        self.assertRedirects(self.client.post(f"/anagrafiche/ruoli/{role}/", {"delete": "1"}), "/anagrafiche/ruoli/")
        self.assertTrue(Role.objects.get(uid=role).deleted)

    def test_old_tombstones_in_use_come_back_archived(self):
        # as the server before this rule left them
        for model in (Company, Client, Contact):
            model.objects.all().update(deleted=True)
        head = engine.head(self.org)
        import_module("records.migrations.0012_revive_masters_in_use").forward(apps, None)
        self.assertEqual([m.objects.get().deleted for m in (Company, Client, Contact)], [False] * 3)
        self.assertEqual((Company.objects.get().archived, Client.objects.get().archived), (True, True))
        self.assertEqual(Counter.objects.get(org=self.org).value, head + 3)
        self.assertEqual({r["type"] for r in self.pull(self.phone, head)["records"]}, {"company", "client", "contact"})

    def test_a_reference_a_device_cannot_follow_is_null(self):
        theirs = uid()
        ops.put(self.bob, "client", theirs, {"name": "Di Bob"})
        Entry.objects.filter(uid=self.e).update(client=theirs)
        got = {r["uid"]: r for r in self.pull(self.phone)["records"]}
        self.assertIsNone(got[self.e]["fields"]["clientUid"])
        self.assertEqual(got[self.e]["fields"]["contactUid"], self.contact)
        res = self.push(self.phone, [self.upsert("entry", self.e, {"notes": "n"}, T0 + 1)])[0]
        self.assertIsNone(res["record"]["fields"]["clientUid"])

    def test_central_data_never_name_personal_ones(self):
        mine = uid()
        ops.put(self.admin, "company", mine, {"name": "Mia"})
        with self.assertRaises(engine.ChangeError):
            engine.apply(self.admin, self.upsert("client", uid(), {"name": "X", "companyUid": mine}, T0), central=True)
        self.client.force_login(self.admin)
        r = self.client.post("/anagrafiche/clienti/nuova/", {"name": "Cli", "company": mine, "central": "on"})
        self.assertContains(r, "«Mia» è personale")
        self.assertFalse(Client.objects.filter(name="Cli").exists())

    def test_a_reassigned_to_do_takes_only_what_its_new_owner_sees(self):
        # a personal client: refused, nothing is lost
        t = ops.save_todo(self.alice, None, {"activity": "job", "clientUid": self.cl})
        with self.assertRaisesMessage(ops.OpError, "«C»"):
            ops.assign(self.admin, Entry.objects.get(uid=t), self.bob)
        self.assertEqual(Entry.objects.get(uid=t).owner, self.alice)
        # a personal contact of a central client is copied for them, once; a personal material leaves its description
        central, rossi, m, em = uid(), uid(), uid(), uid()
        engine.apply(self.admin, self.upsert("client", central, {"name": "Banca"}, T0), central=True)
        ops.put(self.alice, "contact", rossi, {"name": "Verdi", "clientUid": central, "phones": ["+39055"]})
        ops.put(self.alice, "material", m, {"name": "Cavo"})
        for _ in range(2):
            t = ops.save_todo(self.alice, None, {"activity": "job", "clientUid": central, "contactUid": rossi})
            em = uid()
            ops.put(self.alice, "entryMaterial", em, {"entryUid": t, "materialUid": m, "description": "Cavo", "createdUtcMs": T0})
            ops.assign(self.admin, Entry.objects.get(uid=t), self.bob)
            c = Entry.objects.get(uid=t).contact
            self.assertEqual((c.owner, c.name, c.phones), (self.bob, "Verdi", ["+39055"]))
            row = EntryMaterial.objects.get(uid=em)
            self.assertEqual((row.owner, row.material_id, row.description), (self.bob, None, "Cavo"))
        self.assertEqual(Contact.objects.filter(owner=self.bob).count(), 1)
        got = {r["uid"]: r for r in self.pull(self.pair(self.bob))["records"]}
        self.assertIn(got[t]["fields"]["contactUid"], got)


class BadValueTests(HuntCase):
    """C17, C18."""

    def test_one_absurd_value_does_not_stop_the_others(self):
        ok = uid()
        bad = [
            self.upsert("entry", uid(), entry_fields(createdUtcMs=10 ** 25), T0), self.upsert("entry", uid(), entry_fields(durationMin=10 ** 25), T0),
            self.upsert("company", uid(), {"name": "x", "color": 2 ** 40}, T0), {"type": ["entry"], "uid": uid(), "fields": {}},
            {"type": "entry", "uid": uid(), "fields": ["x"]}, {"type": "entry", "uid": uid(), "fields": {}, "times": 5},
            self.upsert("place", uid(), {"kind": "HOME", "label": "x", "lat": float("nan"), "lon": 1.0}, T0),
            self.upsert("place", uid(), {"kind": "HOME", "label": "x", "lat": 10 ** 400, "lon": 1.0}, T0),
            self.upsert("company", uid(), {"name": "\ud800"}, T0),
        ]
        res = self.push(self.phone, bad + [self.upsert("entry", ok, entry_fields(), T0)])
        self.assertEqual([r["status"] for r in res], ["error"] * len(bad) + ["applied"])

    def test_a_blank_or_absurd_form_is_a_message(self):
        self.client.force_login(self.alice)
        e = ops.start(self.alice)
        s = Segment.objects.get(entry=e)
        for post in ({"action": "segment", "segment": str(s.uid), "start": "", "end": "2026-01-01T10:00", "kind": "WORK"},
                     {"action": "add_segment", "start": "", "end": "", "kind": "WORK"}, {"action": "add_segment", "start": "2026-01-01T10:00", "kind": "WORK"},
                     {"action": "expense", "amount": "inf", "description": "x"}, {"action": "expense", "amount": "1e300", "description": "x"}):
            r = self.client.post(f"/attivita/{e.uid}/", post, follow=True)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(list(r.context["messages"]), post)
        n = Entry.objects.count()
        for when in ("started", "past"):
            r = self.client.post("/attivita/nuova/", {"when": when, "start": ""})
            self.assertContains(r, "data e ora non valide")
        self.assertEqual(Entry.objects.count(), n)
        r = self.client.post("/anagrafiche/materiali/nuova/", {"name": "x", "unit_cost": "inf"})
        self.assertEqual(r.status_code, 200)

    def test_a_quick_second_edit_after_a_slow_push(self):
        device = Device.objects.by_token(self.phone)
        e, n = uid(), int(time.time() * 1000)
        engine.push(device, {"deviceTime": n, "changes": [self.upsert("entry", e, entry_fields(activity="a"), n)]}, now=n + 3000)
        r = engine.push(device, {"deviceTime": n + 2100, "changes": [self.upsert("entry", e, {"activity": "b"}, n + 2000)]}, now=n + 2200)
        self.assertEqual((r["results"][0]["status"], r["results"][0]["record"]["fields"]["activity"]), ("applied", "b"))

    def test_an_interrupted_upload_leaves_no_file(self):
        from pathlib import Path

        with self.settings(FILES_DIR=self.files):
            e, a = uid(), uid()
            self.push(self.phone, [self.upsert("entry", e, entry_fields(), T0),
                                   self.upsert("attachment", a, {"entryUid": e, "kind": "PHOTO", "mime": "image/jpeg", "createdUtcMs": T0}, T0)])
            with mock.patch("django.core.handlers.wsgi.WSGIRequest.read", side_effect=OSError("gone")), self.assertRaises(OSError):
                self.client.put(f"/api/v1/files/{a}", b"x", content_type="image/jpeg", HTTP_AUTHORIZATION=f"Bearer {self.phone}")
            self.assertEqual([p for p in Path(self.files).rglob("*") if p.is_file()], [])
