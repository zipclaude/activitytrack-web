# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""
What the browser does, as changes through sync.engine.apply: the same
records, revisions and last-writer-wins rule as a phone's push, so every
phone gets the web's work at its next pull. The lifecycle is the activity
model's (the app's docs/ACTIVITY-MODEL.md §3): TODO, RUNNING (with at most
one open segment), CLOSED; deleting puts it in the bin (deleted_utc).
"""

import functools
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings as dj
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from records import activity as A
from records.models import ActivityKind, Contact, Entry, EntryMaterial, EntryStatus, Segment
from sync import engine

WORK, TRAVEL, PAUSE = "WORK", "TRAVEL", "PAUSE"
TODO, RUNNING, CLOSED = EntryStatus.TODO, EntryStatus.RUNNING, EntryStatus.CLOSED


class OpError(Exception):
    pass


def command(fn):
    """
    One command of the browser: its changes are one transaction and the
    activity model's cross-record rules are judged when it ends, as for a
    phone's push (sync.engine.group): a switch passes through states that
    break them for a moment, a forged request that leaves one broken is an
    OpError and changes nothing.
    """
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            with engine.group():
                return fn(*args, **kwargs)
        except engine.ChangeError as e:
            raise OpError(f"{e.code}: {e.detail}") from None
    return wrapped


def ms(dt):
    return int(dt.timestamp() * 1000)


def put(user, type_, uid, fields, central=False):
    """One upsert, every field stamped now; returns the stored record's fields."""
    now = engine.now_ms()
    change = {"type": type_, "uid": str(uid), "op": "upsert", "fields": fields, "times": {k: now for k in fields}}
    try:
        result = engine.apply(user, change, now=now, central=central)
    except engine.ChangeError as e:
        raise OpError(f"{e.code}: {e.detail}") from None
    if result["status"] == "conflict" and result["record"].get("deleted"):
        raise OpError(_("la voce è stata eliminata"))
    return result["record"]


class InUse(OpError):
    """Master data other records name: archived, not deleted (docs/SYNC.md §6)."""


def delete(user, type_, uid):
    try:
        result = engine.apply(user, {"type": type_, "uid": str(uid), "op": "delete", "time": engine.now_ms()})
    except engine.ChangeError as e:
        raise OpError(f"{e.code}: {e.detail}") from None
    if result.get("detail") == engine.IN_USE:
        raise InUse(_("«%(n)s» è in uso: non si può eliminare. Archiviandola sparisce dalle scelte e resta dov'è usata.")
                    % {"n": result["record"]["fields"].get("name", "")})


def new_uid():
    return str(uuid.uuid4())


def zone():
    return dj.TIME_ZONE


# ---- entries ----

def _open_segment(entry):
    return Segment.objects.filter(entry=entry, deleted=False, end_utc__isnull=True).order_by("-start_utc").first()


def _unchanged_refs(entry, fields):
    """[fields] without the company, client and role the activity has already: one its owner cannot pick may stay."""
    now = {"companyUid": entry.company_id, "clientUid": entry.client_id, "roleUid": entry.role_id}
    return {k: v for k, v in fields.items() if k not in now or v != (str(now[k]) if now[k] else None)}


def _touch(user, entry, fields):
    fields = _unchanged_refs(entry, fields)
    fields["updatedUtcMs"] = engine.now_ms()
    return put(user, "entry", entry.uid, fields)


def _close_open(user, entry, at):
    seg = _open_segment(entry)
    if seg:
        put(user, "segment", seg.uid, {"endUtcMs": max(ms(at), ms(seg.start_utc))})


def _open(user, entry, kind, at):
    put(user, "segment", new_uid(), {"entryUid": str(entry.uid), "kind": kind, "startUtcMs": ms(at), "zoneId": entry.zone_id, "source": "MANUAL"})


def _pull_back(user, at, entry=None, but=None):
    """
    An activity starts, resumes or reopens at [at]: a segment that ends later still ahead of now (a declared return
    trip) makes room, of the activity [entry] itself or of the user's others [but] it (the app's
    FutureClose.pulledBack, ACTIVITY-MODEL §4.1). One not begun goes; one begun is shortened, never removed.
    """
    now = datetime.now().astimezone()
    mine = Segment.objects.filter(entry__owner=user, entry__deleted=False, entry__deleted_utc__isnull=True, entry__kind=ActivityKind.ACTIVITY)
    mine = mine.filter(entry=entry) if entry is not None else mine.exclude(entry=but)
    for seg in mine.filter(deleted=False, planned=False, end_utc__gt=max(now, at)).select_related("entry"):
        if seg.start_utc >= at and seg.start_utc > now:
            delete(user, "segment", seg.uid)
        elif seg.start_utc < at:
            put(user, "segment", seg.uid, {"endUtcMs": ms(at)})
        elif seg.start_utc == at:
            # begun right there: it ends now, as in the app and the library
            put(user, "segment", seg.uid, {"endUtcMs": ms(now)})
        else:
            continue
        if entry is None:
            _touch(user, seg.entry, {})


def complete_enough(entry):
    """What the app asks before closing: a client (or a company without clients) and a description."""
    return bool((entry.activity or "").strip()) and (entry.client_id is not None or entry.company_id is not None)


def concurrent_allowed(user):
    from policies.effective import effective
    import json

    text = effective(user)
    return True if not text else json.loads(text).get("features", {}).get("concurrentEntries", True)


def _drop_planned(user, entry):
    """The plan has served (§1.2): its segments go on start and tick."""
    for seg in Segment.objects.filter(entry=entry, deleted=False, planned=True):
        delete(user, "segment", seg.uid)


def _fields(company, client, role, activity):
    return {
        "activity": activity or None, "companyUid": str(company.uid) if company else None,
        "clientUid": str(client.uid) if client else None, "roleUid": str(role.uid) if role else None,
    }


def _new_activity(user, status, company, client, role, activity, **more):
    uid = new_uid()
    now = engine.now_ms()
    put(user, "entry", uid, {
        "kind": ActivityKind.ACTIVITY, "status": status, "mode": None, "zoneId": zone(),
        **_fields(company, client, role, activity), "createdUtcMs": now, "updatedUtcMs": now, **more,
    })
    return Entry.objects.get(uid=uid)


def _alone(user, entry, at):
    """
    Without concurrent activities what goes to work or travel suspends the user's others with an open
    segment, as a start does (the library's Work._step, app issue #132).
    """
    if concurrent_allowed(user):
        return
    others = Entry.objects.filter(owner=user, deleted=False, deleted_utc__isnull=True, status=RUNNING).exclude(mode=None)
    if entry is not None:
        others = others.exclude(uid=entry.uid)
    for other in others:
        suspend(user, other, at)


@command
def start(user, *, company=None, client=None, role=None, activity="", todo=None, mode=WORK, at=None):
    """A new running activity, or [todo] (a TODO activity) started: TODO -> RUNNING."""
    at = at or datetime.now().astimezone()
    _alone(user, todo, at)
    if todo is not None:
        if todo.status != TODO:
            raise OpError(_("la voce non è più da fare"))
        _drop_planned(user, todo)
        _touch(user, todo, {"status": RUNNING, "mode": mode, **_fields(company, client, role, activity)})
        entry = todo
    else:
        entry = _new_activity(user, RUNNING, company, client, role, activity, mode=mode)
    _open(user, entry, mode, at)
    _pull_back(user, at, but=entry)
    entry.refresh_from_db()
    return entry


@command
def record_past(user, *, start_at, end_at, company=None, client=None, role=None, activity="", todo=None, mode=WORK):
    """A closed activity with the work done (the app's Lavoro · Passata), or [todo] closed with it; TRAVEL: a trip."""
    if end_at <= start_at:
        raise OpError(_("la fine deve seguire l'inizio"))
    if todo is not None:
        if todo.status != TODO:
            raise OpError(_("la voce non è più da fare"))
        _drop_planned(user, todo)
        _touch(user, todo, {"status": CLOSED, "closedUtcMs": engine.now_ms(), **_fields(company, client, role, activity)})
        entry = todo
    else:
        entry = _new_activity(user, CLOSED, company, client, role, activity, closedUtcMs=engine.now_ms())
    put(user, "segment", new_uid(), {
        "entryUid": str(entry.uid), "kind": mode, "startUtcMs": ms(start_at), "endUtcMs": ms(end_at),
        "zoneId": entry.zone_id, "source": "MANUAL",
    })
    entry.refresh_from_db()
    return entry


def _running(entry):
    if entry.status != RUNNING:
        raise OpError(_("l'attività non è in corso"))


@command
def switch(user, entry, mode, at=None):
    """Pause, travel or back to work (resume when none is open): the open segment closes, one of [mode] opens."""
    at = at or datetime.now().astimezone()
    _running(entry)
    if mode in (WORK, TRAVEL):
        _alone(user, entry, at)
    _close_open(user, entry, at)
    _pull_back(user, at, entry)
    _open(user, entry, mode, at)
    _pull_back(user, at, but=entry)
    _touch(user, entry, {"mode": mode})


@command
def suspend(user, entry, at=None):
    """The open segment closes, the activity stays running (no button in the app: another one started)."""
    at = at or datetime.now().astimezone()
    _running(entry)
    _close_open(user, entry, at)
    _touch(user, entry, {"mode": None})


@command
def stop(user, entry, at=None):
    at = at or datetime.now().astimezone()
    _running(entry)
    _close_open(user, entry, at)
    _touch(user, entry, {"status": CLOSED, "mode": None, "closedUtcMs": engine.now_ms()})


@command
def reopen(user, entry, mode=WORK, at=None):
    """CLOSED -> RUNNING with [mode] open; the gap since the end stays a gap."""
    at = at or datetime.now().astimezone()
    if entry.status != CLOSED or entry.kind != ActivityKind.ACTIVITY:
        raise OpError(_("l'attività non è chiusa"))
    _alone(user, entry, at)
    _pull_back(user, at, entry)
    _open(user, entry, mode, at)
    _pull_back(user, at, but=entry)
    # leaving CLOSED clears a declared completion (ACTIVITY-MODEL §2.4)
    _touch(user, entry, {"status": RUNNING, "mode": mode, "closedUtcMs": None, "completedUtcMs": None})


@command
def complete(user, entry):
    """§3 complete() (app issue #189): an activity of travel only, closed and incomplete, declared complete now."""
    if not A.can_complete(entry, Segment.objects.filter(entry=entry, deleted=False)):
        raise OpError(_("l'attività non può essere dichiarata completa"))
    _touch(user, entry, {"completedUtcMs": engine.now_ms()})


@command
def uncomplete(user, entry):
    """§3 uncomplete(): the declared completion goes; the activity is judged by §2.4 again."""
    if not A.can_uncomplete(entry):
        raise OpError(_("l'attività non è dichiarata completa"))
    _touch(user, entry, {"completedUtcMs": None})


@command
def tick(user, entry):
    """A to-do done without work: TODO -> CLOSED, the plan's segments gone."""
    if entry.status != TODO:
        raise OpError(_("la voce non è più da fare"))
    _drop_planned(user, entry)
    _touch(user, entry, {"status": CLOSED, "closedUtcMs": engine.now_ms()})


@command
def to_bin(user, entry):
    """Into the bin ("eliminata"): restorable, hidden everywhere else."""
    _touch(user, entry, {"deletedUtcMs": engine.now_ms()})


@command
def restore(user, entry):
    _touch(user, entry, {"deletedUtcMs": None})


@command
def edit_entry(user, entry, fields):
    return _touch(user, entry, fields)


def overlapping(entry):
    """Two of the entry's segments overlap (an open one runs to infinity)."""
    segs = list(Segment.objects.filter(entry=entry, deleted=False, planned=False).order_by("start_utc"))
    return any(a.end_utc is None or a.end_utc > b.start_utc for a, b in zip(segs, segs[1:]))


def _review(user, entry):
    """
    The "to review" mark follows the segments, as the phones' (SYNC.md §11);
    so does the mode, the open segment's kind (an edited kind, a closed or removed open segment).
    """
    entry.refresh_from_db()
    fields = {"needsReview": overlapping(entry)} if entry.needs_review or overlapping(entry) else {}
    opened = list(Segment.objects.filter(entry=entry, deleted=False, planned=False, end_utc__isnull=True).values_list("kind", flat=True)[:2])
    if len(opened) < 2 and entry.mode != (opened[0] if opened else None):
        fields["mode"] = opened[0] if opened else None
    _touch(user, entry, fields)


@command
def edit_segment(user, segment, *, start_at, end_at, kind):
    if end_at is not None and end_at <= start_at:
        raise OpError(_("la fine deve seguire l'inizio"))
    put(user, "segment", segment.uid, {"startUtcMs": ms(start_at), "endUtcMs": ms(end_at) if end_at else None, "kind": kind})
    _review(user, segment.entry)


@command
def remove_segment(user, segment):
    delete(user, "segment", segment.uid)
    _review(user, segment.entry)


@command
def add_segment(user, entry, *, start_at, end_at, kind):
    if end_at <= start_at:
        raise OpError(_("la fine deve seguire l'inizio"))
    fields = {"entryUid": str(entry.uid), "kind": kind, "startUtcMs": ms(start_at), "endUtcMs": ms(end_at), "zoneId": entry.zone_id, "source": "MANUAL"}
    if entry.status == EntryStatus.TODO:
        # the segments of a to-do are its plan (ACTIVITY-MODEL §1.2): confirmed or changed when it starts
        fields["planned"] = True
    put(user, "segment", new_uid(), fields)
    _review(user, entry)


@command
def add_expense(user, entry, *, cents, description):
    if cents <= 0 or not description.strip():
        raise OpError(_("servono un importo e una descrizione"))
    put(user, "expense", new_uid(), {"entryUid": str(entry.uid), "amountCents": cents, "description": description.strip(), "createdUtcMs": engine.now_ms()})
    _touch(user, entry, {})


# ---- to-dos: TODO activities ----

@command
def save_todo(user, uid, fields, owner=None):
    """Creates or changes a TODO activity; a manager writes a team member's as theirs ([owner])."""
    user = owner or user
    now = engine.now_ms()
    fields = dict(fields, updatedUtcMs=now)
    if uid is None:
        uid = new_uid()
        fields = {"kind": ActivityKind.ACTIVITY, "status": TODO, "mode": None, "zoneId": zone(), "createdUtcMs": now, **fields}
    else:
        fields = _unchanged_refs(Entry.objects.get(uid=uid), fields)
    put(user, "entry", uid, fields)
    return uid


@command
def untick(user, entry):
    """CLOSED without real segments -> TODO: a task ticked off by mistake (§3 untick)."""
    if entry.status != CLOSED or entry.kind != ActivityKind.ACTIVITY or real_segments(entry):
        raise OpError(_("la voce non è stata spuntata"))
    _touch(user, entry, {"status": TODO, "closedUtcMs": None, "completedUtcMs": None})


@command
def purge(user, entry):
    """Deleted for good: only an activity already in the bin (the web's bin page)."""
    if entry.deleted_utc is None:
        raise OpError(_("la voce non è nel cestino"))
    delete(user, "entry", entry.uid)


def real_segments(entry):
    segs = Segment.objects.filter(entry=entry, deleted=False, planned=False)
    return list(segs.order_by("start_utc"))


def previous_kind(entry):
    """The kind open before the pause now open (what "Riprendi" goes back to), else None."""
    before = [s for s in real_segments(entry) if s.end_utc is not None and s.kind in (WORK, TRAVEL)]
    return before[-1].kind if before else None


@command
def travel_from_work(user, entry, completed, at=None):
    """
    The question of §3: "Hai completato l'attività lavorativa?" Yes: the activity
    stops and an anonymous one starts travelling at the same instant; no: it switches.
    """
    at = at or datetime.now().astimezone()
    if not completed:
        switch(user, entry, TRAVEL, at)
        return entry
    with transaction.atomic():
        stop(user, entry, at)
        return start(user, mode=TRAVEL, at=at)


def outbound(entry):
    """
    The travel §3.2 mirrors, when the activity has a return trip to offer: a TRAVEL
    segment followed later by a WORK one, and no TRAVEL after the last WORK; the
    last TRAVEL before the first WORK that follows a travel. None otherwise.
    """
    segs = real_segments(entry)
    works = [i for i, s in enumerate(segs) if s.kind == WORK]
    if not works or any(s.kind == TRAVEL for s in segs[works[-1]:]):
        return None
    travels = [i for i, s in enumerate(segs) if s.kind == TRAVEL and i < works[-1]]
    if not travels:
        return None
    first_work = next(i for i in works if i > travels[0])
    return [s for s in segs[:first_work] if s.kind == TRAVEL][-1]


@command
def stop_with_return(user, entry, at=None):
    """
    §3.2 choice 3: close the open segment at [at], add a TRAVEL segment as long
    as the outbound one with its kilometres, and close the activity. The server
    stores no location samples, so the return has none.
    """
    at = at or datetime.now().astimezone()
    _running(entry)
    out = outbound(entry)
    if out is None or out.end_utc is None:
        raise OpError(_("non c'è un viaggio di andata da ripetere al ritorno"))
    length = out.end_utc - out.start_utc
    with transaction.atomic():
        _close_open(user, entry, at)
        fields = {
            "entryUid": str(entry.uid), "kind": TRAVEL, "startUtcMs": ms(at),
            "endUtcMs": ms(at + length), "zoneId": entry.zone_id, "source": "MANUAL",
        }
        if out.km_estimated is not None:
            fields["kmEstimated"] = out.km_estimated
        if out.km_declared is not None:
            fields["kmDeclared"] = out.km_declared
        put(user, "segment", new_uid(), fields)
        _touch(user, entry, {"status": CLOSED, "mode": None, "closedUtcMs": engine.now_ms()})


@command
def save_absence(user, uid, *, first, last, start_min=None, duration_min=None, absence_kind=A.ABSENCE, company=None, activity=None, notes=None,
                 owner=None):
    """
    An absence (§3.1): an ABSENCE activity with one segment a working day,
    with the times given or over the owner's working hours (days without
    them and days off skipped). Changing it writes its segments anew.
    """
    from records.models import DayOff, LunchBreak, WorkSchedule

    user = owner or user
    if last < first or (last - first).days >= 366:
        raise OpError(_("i giorni non sono validi"))
    now = engine.now_ms()
    fields = {"absenceKind": absence_kind, "companyUid": str(company.uid) if company else None, "activity": activity, "notes": notes,
              "updatedUtcMs": now}
    if uid is None:
        uid = new_uid()
        fields.update({"kind": ActivityKind.ABSENCE, "status": CLOSED, "mode": None, "zoneId": zone(), "createdUtcMs": now})
    with transaction.atomic():
        put(user, "entry", uid, fields)
        entry = Entry.objects.get(uid=uid)
        for seg in Segment.objects.filter(entry=entry, deleted=False):
            delete(user, "segment", seg.uid)

        def rows(model):
            # the owner's and the central ones, as the migration reads them
            mine = model.objects.filter(org=user.org, deleted=False).filter(Q(owner=user) | Q(owner__isnull=True))
            return [(r.day_of_week, r.start_min, r.end_min) for r in mine]
        off = DayOff.objects.filter(org=user.org, deleted=False, date__range=(first, last)).filter(Q(owner=user) | Q(owner__isnull=True))
        off = off.values_list("date", flat=True)
        # one day with times is taken as chosen, as the app's AbsencePlanner (a permesso on a Saturday)
        spans = A.absence_segments(first, last, ZoneInfo(dj.TIME_ZONE), start_min, duration_min, rows(WorkSchedule), rows(LunchBreak), off,
                                   with_times_every_day=first == last)
        for *_day, a, b in spans:
            put(user, "segment", new_uid(), {
                "entryUid": str(uid), "kind": A.ABSENCE, "startUtcMs": ms(a), "endUtcMs": ms(b), "zoneId": entry.zone_id, "source": "MANUAL",
            })
        put(user, "entry", uid, {"closedUtcMs": max((ms(b) for *_day, b in spans), default=now)})
    return uid


def _shared(entry, to):
    """
    What [entry] names as its new owner [to] will: a personal record of the old one would be missing on their
    devices, which would then skip the activity. A contact is copied for them (or theirs of the same name taken),
    a material's row keeps its description; a personal company, client or role is refused, so nothing is lost.
    """
    def seen(rec):
        return rec is None or rec.owner_id in (None, to.pk)

    for rec in (entry.company, entry.client, entry.role):
        if not seen(rec):
            raise OpError(_("«%(n)s» è personale di chi ha la voce: va resa centrale, o tolta dalla voce, prima di assegnarla") % {"n": rec.name})
    contact = entry.contact
    if not seen(contact):
        if not seen(contact.client):
            raise OpError(_("«%(n)s» è personale di chi ha la voce: va resa centrale, o tolta dalla voce, prima di assegnarla") % {"n": contact.client.name})
        theirs = Contact.objects.filter(org=entry.org, deleted=False, client=contact.client, name=contact.name).filter(Q(owner=to) | Q(owner__isnull=True))
        copy = theirs.first()
        if copy is None:
            fields = {"clientUid": str(contact.client_id), "name": contact.name, "email": contact.email, "externalKey": contact.external_key,
                      "phones": contact.phones}
            copy = Contact.objects.get(uid=put(to, "contact", new_uid(), fields)["uid"])
        # its revision comes with the new owner (_moved)
        entry.contact, entry.clock["contact"] = copy, engine.now_ms()
        entry.save(update_fields=["contact", "clock"])
    for row in EntryMaterial.objects.filter(entry=entry, deleted=False).select_related("material"):
        if not seen(row.material):
            put(entry.owner, "entryMaterial", row.uid, {"materialUid": None})


def _moved(rec, to):
    """
    [rec] and its children change owner: the old owner's phones drop them ("gone"). A revision each, parents first,
    as every record written.
    """
    from sync.models import ScopeExit

    old, rev = rec.owner_id, engine.next_rev(rec.org)
    type(rec).objects.filter(pk=rec.pk).update(owner=to, rev=rev)
    ScopeExit.objects.create(org=rec.org, user_id=old, type=rec.SYNC_TYPE, uid=rec.uid, rev=rev)
    for child, parent in engine._children(type(rec)):
        for c in child.objects.filter(org=rec.org, deleted=False, owner_id=old, **{parent: rec}):
            _moved(c, to)


def assign(by, todo, to):
    """
    Gives a TODO activity to [to]: the new owner's phones pull it (and its
    planned segments, references...), the old owner's drop them ("gone",
    docs/SYNC.md §5); the server remembers who assigned it.
    """
    from records.models import ActivityAssignment

    try:
        with transaction.atomic():
            engine.next_rev(todo.org)
            # as it is under the lock: a phone may have started it meanwhile
            todo.refresh_from_db()
            if todo.status != TODO:
                raise OpError(_("la voce non è più da fare"))
            if todo.owner_id != to.pk:
                _shared(todo, to)
                _moved(todo, to)
                todo.refresh_from_db()
            if to.pk == by.pk:
                ActivityAssignment.objects.filter(entry=todo).delete()
            else:
                ActivityAssignment.objects.update_or_create(entry=todo, defaults={"by": by})
    except IntegrityError:
        # the external key is unique with the company for each owner: the new one has it already
        raise OpError(_("chi la riceve ha già un'attività con la stessa chiave esterna")) from None
