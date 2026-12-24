# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""The timesheet of the reports (web/timesheet.py, issue #74)."""

import io
import re
import zipfile
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from django.test import TestCase

from accounts.models import Organization, Profile, User
from policies.models import Policy
from records.models import Client, Company, Entry, Segment
from web import timesheet

ROME = ZoneInfo("Europe/Rome")
URL = "/report/rendicontazione.{}?from=2026-09-01&to=2026-09-30"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
T, OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}", "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"


class TimesheetTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Infra")
        self.alice = self.person("alice", Profile.MANAGER)
        self.company = Company.objects.create(org=self.org, name="Ditta & Figli")
        self.customer = Client.objects.create(org=self.org, name="Cliente <1>", company=self.company)
        self.client.force_login(self.alice)

    def person(self, name, profile=Profile.USER, **kw):
        return User.objects.create_user(name, password="x-x-x-x-x-x", org=self.org, profile=profile, **kw)

    def entry(self, *segments, day=2, owner=None, **kw):
        """An activity with the segments (kind, "9:07", "10:52"); an hour of 24 or more is of the next day."""
        now = datetime(2026, 9, day, 12, tzinfo=ROME)
        e = Entry.objects.create(**{"org": self.org, "owner": owner or self.alice, "company": self.company, "client": self.customer,
                                    "activity": "Lavori", "status": "CLOSED", "created_utc": now, "updated_utc": now, **kw})
        for kind, a, b in segments:
            at = [datetime(2026, 9, day, tzinfo=ROME) + timedelta(hours=int(t.split(":")[0]), minutes=int(t.split(":")[1])) for t in (a, b)]
            Segment.objects.create(org=self.org, owner=e.owner, entry=e, kind=kind, start_utc=at[0], end_utc=at[1], source="MANUAL",
                                   km_declared=12.5 if kind == "TRAVEL" else None)
        return e

    def csv(self, query=""):
        text = self.client.get(URL.format("csv") + query).content.decode("utf-8-sig")
        return [line.split(";") for line in text.splitlines()]

    def times(self):
        """Dalle, Alle, Pause, Viaggio, Tempo, Orario Dec. of the only row."""
        (_head, r) = self.csv()
        return r[2:7] + r[14:15]

    def test_the_head_and_a_plain_row(self):
        self.entry(("WORK", "9:00", "11:15"), notes="Nota", tags=["F", "urgente"])
        head, r = self.csv()
        self.assertEqual(";".join(head), "Day;Data;Dalle;Alle;Pause;Viaggio;Tempo;Spese;Km;Flag;Azienda;Cliente;Desc;Note;Orario Dec.")
        self.assertEqual(r, ["mer", "02/09/2026", "09:00", "11:15", "", "", "02:15", "", "", "F urgente", "Ditta & Figli", "Cliente <1>", "Lavori",
                             "Nota", "2,25"])

    def test_the_times_shown_agree_with_the_rounded_ones(self):
        # 1:45 of work: from 9:07 the row says from 9:00 to 10:45
        self.entry(("WORK", "9:07", "10:52"))
        self.assertEqual(self.times(), ["09:00", "10:45", "", "", "01:45", "1,75"])

    def test_a_pause_is_taken_off(self):
        self.entry(("WORK", "12:00", "13:00"), ("PAUSE", "13:00", "15:00"), ("WORK", "15:00", "19:00"))
        self.assertEqual(self.times(), ["12:00", "19:00", "02:00", "", "05:00", "5"])

    def test_travels_are_outside_of_the_span_and_added(self):
        self.entry(("TRAVEL", "8:00", "9:00"), ("WORK", "9:00", "12:00"), ("TRAVEL", "12:00", "13:00"))
        self.assertEqual(self.times(), ["09:00", "12:00", "", "02:00", "05:00", "5"])

    def test_a_travel_between_two_works_counts_once(self):
        self.entry(("WORK", "9:00", "10:00"), ("TRAVEL", "10:00", "10:30"), ("WORK", "10:30", "12:00"))
        self.assertEqual(self.times(), ["09:00", "12:00", "00:30", "00:30", "03:00", "3"])

    def test_a_travel_alone_and_a_night(self):
        e = self.entry(("TRAVEL", "8:00", "9:00"))
        self.assertEqual(self.times(), ["08:00", "08:00", "", "01:00", "01:00", "1"])
        self.assertEqual(self.csv()[1][8], "12,5")
        Segment.objects.filter(entry=e).delete()
        e.delete()
        self.entry(("WORK", "22:00", "26:00"))
        self.assertEqual(self.times(), ["22:00", "02:00", "", "", "04:00", "4"])

    def test_every_row_is_the_reported_time_and_the_absences_stay_out(self):
        for day, segments in enumerate((
                [("WORK", "8:03", "9:31"), ("TRAVEL", "9:31", "9:58"), ("WORK", "10:04", "12:59")],
                [("TRAVEL", "7:41", "8:13"), ("WORK", "8:13", "8:20")], [("WORK", "9:59", "18:01"), ("PAUSE", "18:01", "18:40")]), 1):
            self.entry(*segments, day=day)
        self.entry(("ABSENCE", "9:00", "18:00"), day=9, kind="ABSENCE", absence_kind="HOLIDAY")
        from web import reporting

        days = reporting.report(Entry.objects.all(), date(2026, 9, 1), date(2026, 9, 30))
        lines = [x for d in sorted(days) for x in days[d].lines]
        self.assertEqual(len(lines), 3)
        self.assertEqual([r[6] for r in self.csv()[1:]], [timesheet.hm(x.reported) for x in lines])

    def test_xlsx_has_the_formulas_their_values_and_the_total(self):
        self.entry(("WORK", "9:00", "10:15"), activity="=1+1\x07 & <b>", tags=["F"])
        self.entry(("WORK", "9:00", "10:00"), day=3)
        r = self.client.get(URL.format("xlsx") + f"&company={self.company.uid}")
        self.assertEqual(r["Content-Disposition"], 'attachment; filename="Rendicontazione_DittaFigli_2026-09.xlsx"')
        z = zipfile.ZipFile(io.BytesIO(r.content))
        for n in z.namelist():
            ET.fromstring(z.read(n))
        cells = {c.get("r"): c for c in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(S + "c")}
        self.assertEqual(cells["G2"].find(S + "f").text, 'IF($D2-$C2-$E2+$F2=0,"",$D2-$C2-$E2+$F2)')
        self.assertEqual(float(cells["G2"].find(S + "v").text), 1.25 / 24)
        self.assertEqual(float(cells["D2"].find(S + "v").text), 615 / 1440)
        self.assertEqual(cells["B2"].find(S + "v").text, "46267")
        self.assertEqual("".join(cells["J2"].itertext()), "F")
        # a text, never a formula
        self.assertEqual((cells["M2"].get("t"), "".join(cells["M2"].itertext())), ("inlineStr", "=1+1 & <b>"))
        self.assertEqual((cells["O100"].find(S + "f").text, cells["O100"].find(S + "v").text), ("SUM(O2:O99)", "2.25"))
        self.assertIn("O99", cells)

    def test_ods_has_the_formulas_their_values_and_the_total(self):
        self.entry(("WORK", "9:00", "10:15"), activity="=1+1  due\nrighe", tags=["F"])
        r = self.client.get(URL.format("ods"))
        self.assertEqual(r["Content-Type"], "application/vnd.oasis.opendocument.spreadsheet")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertEqual((z.namelist()[0], z.infolist()[0].compress_type), ("mimetype", zipfile.ZIP_STORED))
        # another version and LibreOffice reads every formula as an error
        self.assertIn(b'xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2"', z.read("content.xml"))
        rows = list(ET.fromstring(z.read("content.xml")).iter(T + "table-row"))
        self.assertEqual(len(rows), 100)
        cells = list(rows[1])
        self.assertEqual(cells[1].get(OFFICE + "date-value"), "2026-09-02")
        self.assertEqual("".join(cells[9].itertext()), "F")
        self.assertEqual((cells[6].get(OFFICE + "time-value"), cells[6].get(T + "formula")),
                         ("PT01H15M00S", 'of:=IF([.$D2]-[.$C2]-[.$E2]+[.$F2]=0;"";[.$D2]-[.$C2]-[.$E2]+[.$F2])'))
        self.assertEqual((cells[14].get(OFFICE + "value"), rows[99][1].get(T + "formula")), ("1.25", "of:=SUM([.O2:.O99])"))

    def test_a_long_month_moves_the_total_down(self):
        rows = [timesheet.Row(date(2026, 9, 1), 540, 600, 0, 0, 0, None, "", "", "", "")] * 150
        z = zipfile.ZipFile(io.BytesIO(timesheet.xlsx(rows)))
        self.assertIn(b"SUM(O2:O160)", z.read("xl/worksheets/sheet1.xml"))

    def test_a_sheet_for_each_person(self):
        self.entry(("WORK", "9:00", "10:00"))
        self.entry(("WORK", "9:00", "10:00"), owner=self.person("bob", manager=self.alice, first_name="Bob/Rossi"))
        self.entry(("WORK", "9:00", "10:00"), owner=self.person("bob2", manager=self.alice, first_name="Bob/Rossi"))
        z = zipfile.ZipFile(io.BytesIO(self.client.get(URL.format("xlsx")).content))
        self.assertEqual(re.findall(r'sheet name="([^"]*)"', z.read("xl/workbook.xml").decode()), ["alice", "Bob Rossi", "Bob Rossi (bob2)"])
        self.assertEqual(self.csv()[0][-1], "Persona")
        self.assertEqual(len(self.csv(f"&person={self.alice.pk}")[0]), 15)

    def test_the_policy_and_unknown_formats(self):
        self.assertEqual(self.client.get(URL.format("pdf")).status_code, 404)
        self.assertContains(self.client.get("/report/"), "rendicontazione.ods")
        self.assertEqual(self.client.get("/report/rendicontazione.ods?from=2024-01-01&to=2026-09-30").status_code, 403)
        Policy.objects.create(org=self.org, data={"export": {"formats": ["json"]}})
        self.assertEqual(self.client.get(URL.format("ods")).status_code, 403)
        self.assertNotContains(self.client.get("/report/"), "rendicontazione.ods")

    def test_the_months_of_the_page(self):
        page = self.client.get("/report/dettaglio/?rows=segment").content.decode()
        self.assertRegex(page, r'<a href="\?[^"]*rows=segment[^"]*">Mese scorso</a> · <a href="[^"]*">Questo mese</a>')

    def test_the_name_of_the_file(self):
        self.assertEqual(timesheet.filename("Ditta Srl", date(2026, 12, 1), date(2026, 12, 31)), "Rendicontazione_DittaSrl_2026-12")
        self.assertEqual(timesheet.filename("", date(2026, 12, 1), date(2026, 12, 30)), "Rendicontazione_2026-12-01_2026-12-30")
