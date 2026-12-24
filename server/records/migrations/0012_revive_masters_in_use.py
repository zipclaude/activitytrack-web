# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
# Until 1.0.0-rc-1 a company, client, role, material or contact could be deleted while activities (or
# other master data) still named it (activitytrack/activitytrack#199). The deletion reached the phones, where
# the database refuses it: their sync stopped there. The records still named come back, archived where
# they can be, under a new revision: a phone that stopped finds the live record instead and goes on.
# Their fields were never cleared, so nothing is made up.

import time

from django.db import migrations

# type, the references that name it, whether it can be archived; what names others first
MASTERS = [
    ("Contact", [("Entry", "contact")], False),
    ("Material", [("EntryMaterial", "material")], True),
    ("Role", [("Entry", "role"), ("Preset", "default_role")], True),
    ("Client", [("Entry", "client"), ("Contact", "client"), ("ClientSite", "client")], True),
    ("Company", [("Entry", "company"), ("Client", "company"), ("Preset", "company"), ("Material", "company"), ("CompanySite", "company")], True),
]


def forward(apps, schema_editor):
    Counter = apps.get_model("sync", "Counter")
    now = int(time.time() * 1000)
    for name, users, archives in MASTERS:
        model = apps.get_model("records", name)
        named = set()
        for user, field in users:
            rows = apps.get_model("records", user).objects.filter(**{"deleted": False, f"{field}__deleted": True})
            named.update(rows.values_list(field, flat=True))
        for uid in sorted(named):
            rec = model.objects.get(pk=uid)
            counter, _ = Counter.objects.get_or_create(org_id=rec.org_id)
            counter.value += 1
            counter.save()
            rec.deleted, rec.rev = False, counter.value
            if archives:
                rec.archived = True
                rec.clock["archived"] = now
            rec.save()


class Migration(migrations.Migration):

    dependencies = [
        ("records", "0011_completed_and_attachment_description"),
        ("sync", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
