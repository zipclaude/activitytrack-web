# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""
Applying changes and listing them (docs/SYNC.md). Phones and the web use
the same apply(), so a field edited on the web and on a phone is settled by
the same rule: the later change wins, field by field.
"""

import contextlib
import contextvars
import time
import uuid
from datetime import datetime, timezone
from functools import cache

from django.core.exceptions import ValidationError
from django.db import DataError, IntegrityError, transaction
from django.db.models import F, Q

from records.models import BY_TYPE, SYNCED_MODELS, Client, Company, Entry, EntryStatus, Role, Scope, Segment, Synced

from . import invariants, wire
from .models import Counter, ScopeExit

MAX_CHANGES = 500
# a deviceTime this little behind the server's clock is the request's journey, not a slow clock (§3)
LATENCY_MS = 10_000
# why a delete was answered with the live record: other records use it (§6)
IN_USE = "in_use"


class ChangeError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(code, detail)
        self.code = code
        self.detail = detail


class CursorAhead(Exception):
    """A device's cursor is past the server's revision: the database was restored from a backup (§5)."""

    def __init__(self, rev):
        super().__init__(rev)
        self.rev = rev


class _Group:
    """
    The changes of one push, or of one web command, judged together on the
    cross-record rules (invariants.broken): which activities each change
    touched, and the rules each of them broke before the first one.
    """

    def __init__(self):
        self.index = None
        self.was = {}
        self.touched = {}
        # activity uid -> the segments of it the changes wrote or deleted
        self.segments = {}

    def snapshot(self, entry_id):
        """Before a change writes the activity [entry_id] or one of its segments."""
        if entry_id is not None and entry_id not in self.was:
            self.was[entry_id] = invariants.broken(entry_id)

    def touch(self, entry_id, segment_id=None):
        """After it wrote."""
        if entry_id is not None:
            self.touched.setdefault(entry_id, set()).add(self.index)
            if segment_id is not None:
                self.segments.setdefault(entry_id, set()).add(segment_id)

    def reconcile(self, now):
        """
        Merges what a push did not know of (§11): an open segment another node
        added meanwhile, untouched by the push, breaks a rule the push alone
        respects, and would refuse it for ever. CLOSED wins: the segment ends
        when the activity closed. RUNNING: the segment begun last stays open,
        the others end where it begins. A segment left without length goes.
        Returns the uids of the records written.
        """
        changed = set()
        for entry_id in self.touched:
            new = invariants.broken(entry_id) - self.was.get(entry_id, frozenset())
            if not new & {invariants.CLOSED_OPEN_SEGMENT, invariants.OPEN_SEGMENTS, invariants.MODE_MISMATCH}:
                continue
            e = Entry.objects.get(pk=entry_id)
            mine = self.segments.get(entry_id, set())
            opened = list(Segment.objects.filter(entry=e, deleted=False, planned=False, end_utc__isnull=True).order_by("start_utc", "uid"))
            theirs = [s for s in opened if s.pk not in mine]
            if e.status == EntryStatus.CLOSED and theirs and theirs == opened:
                closed = e.closed_utc or datetime.fromtimestamp(e.clock.get("status", now) / 1000, tz=timezone.utc)
                for s in opened:
                    _end(s, closed, now)
                    changed.add(s.pk)
                _write(e, now, mode=None, needs_review=True)
            elif e.status == EntryStatus.RUNNING and len(opened) > 1 and len(opened) - len(theirs) <= 1:
                last = opened[-1]
                for s in opened[:-1]:
                    _end(s, last.start_utc, now)
                    changed.add(s.pk)
                _write(e, now, mode=last.kind, needs_review=True)
            elif e.status == EntryStatus.RUNNING and theirs and mine:
                # suspended here, switched there: what the push closed is closed, the other goes on
                _write(e, now, mode=theirs[0].kind)
            else:
                continue
            changed.add(e.pk)
        return changed

    def offending(self):
        """Activity uid -> the rule it breaks now and did not before the group (old violations stay)."""
        out = {}
        for entry_id in self.touched:
            new = invariants.broken(entry_id) - self.was.get(entry_id, frozenset())
            if new:
                out[entry_id] = invariants.first(new)
        return out


_group = contextvars.ContextVar("sync_group", default=None)


@contextlib.contextmanager
def group():
    """
    Applies every change made inside as one: one transaction, the
    cross-record rules checked at the end; a violation raises ChangeError and
    nothing stays. Inside another group it joins that one. The web's commands
    run in one (web/ops.py); a lone apply() is a group of its own.
    """
    if _group.get() is not None:
        yield
        return
    with transaction.atomic():
        g = _Group()
        token = _group.set(g)
        try:
            yield
        finally:
            _group.reset(token)
        bad = g.offending()
        if bad:
            raise ChangeError("invalid", invariants.first(bad.values()))


def now_ms():
    return int(time.time() * 1000)


def next_rev(org):
    """
    The next revision; locks the counter until the caller's transaction ends
    (SYNC.md §4). The write comes first: SQLite makes a writer wait for the
    lock, but fails at once one that had begun by reading.
    """
    if not Counter.objects.filter(org=org).update(value=F("value") + 1):
        Counter.objects.get_or_create(org=org)
        Counter.objects.filter(org=org).update(value=F("value") + 1)
    return Counter.objects.select_for_update().get(org=org).value


def head(org):
    counter = Counter.objects.filter(org=org).first()
    return counter.value if counter else 0


def visible(user):
    """The records a user's phones receive: their own and the central ones."""
    return Q(owner=user) | Q(owner__isnull=True)


def can_write(user, rec):
    if rec.owner_id is None:
        return user.can_edit_central
    return rec.owner_id == user.pk


def _children(model):
    """(child model, parent field) of the CHILD types whose parent is model."""
    return [(m, m.PARENT) for m in SYNCED_MODELS if m.SCOPE == Scope.CHILD and m._meta.get_field(m.PARENT).related_model is model]


@cache
def _refs(model):
    """The fields of a model that name another synced record."""
    return [f for f in model._meta.concrete_fields if f.is_relation and issubclass(f.related_model, Synced)]


@cache
def _pointing(model, null):
    """(model, field) of the references to [model]: the optional ones, or those of what goes with it (its children, a company's lists)."""
    return [(m, f.name) for m in SYNCED_MODELS for f in _refs(m) if f.related_model is model and f.null == null]


def _is_master(model):
    """Master data, the contacts and sites of a client or company included."""
    return model.SCOPE == Scope.MASTER or (model.SCOPE == Scope.CHILD and _is_master(model._meta.get_field(model.PARENT).related_model))


def _write(rec, now, **fields):
    """A change of the server's own: fields, their clock, a new revision."""
    for name, value in fields.items():
        setattr(rec, name, value)
        if name != "deleted":
            rec.clock[name] = now
    rec.rev = next_rev(rec.org)
    rec.save()


def _end(segment, end, now):
    if end > segment.start_utc:
        _write(segment, now, end_utc=end)
    else:
        _tombstone(segment, segment.org)


def _whole(rec):
    """The record and, live, what goes with it when it is deleted."""
    out = [rec]
    for m, name in _pointing(type(rec), False):
        for c in m.objects.filter(org=rec.org, deleted=False, **{name: rec}):
            out += _whole(c)
    return out


def _users(whole):
    """(queryset, field) of the live records outside [whole] that name one of its records."""
    ids = {r.pk for r in whole}
    return [(m.objects.filter(org=r.org, deleted=False, **{name: r}).exclude(pk__in=ids), name)
            for r in whole for m, name in _pointing(type(r), True)]


def in_use(rec):
    """Master data (or what goes with it) that other live records name: deleted, those would point at nothing."""
    return _is_master(type(rec)) and any(q.exists() for q, _name in _users(_whole(rec)))


def _tombstone(rec, org):
    whole = _whole(rec)
    users = [(x.pk, type(x), name) for q, name in _users(whole) for x in q]
    for r in whole:
        r.deleted = True
        r.rev = next_rev(org)
        r.save(update_fields=["deleted", "rev"])
    for pk, model, name in users:
        # an expense of a deleted segment or receipt stays without it, as on the phone
        _write(model.objects.get(pk=pk), now_ms(), **{name: None})


def _revive(rec):
    """Deleted here while another node still used it: back, archived, with what it names itself."""
    for f in _refs(type(rec)):
        target = getattr(rec, f.name)
        if target is not None and target.deleted:
            _revive(target)
    _write(rec, now_ms(), deleted=False, **({"archived": True} if hasattr(rec, "archived") else {}))


# the names the phones' adoption goes by (§7), for the types other records name
NATURAL_KEYS = {
    Company: [("external_code",), ("name",)],
    Client: [("company_id", "external_code"), ("company_id", "name")],
    Role: [("name",)],
}


def _merge(rec):
    """
    A duplicate a device merged into another record of the same name (§7) and
    now deletes: what still names it (made elsewhere meanwhile) passes to that
    one. False when there is none, or it has an activity of the same external key.
    """
    for key in NATURAL_KEYS.get(type(rec), ()):
        values = {name: getattr(rec, name) for name in key}
        if not all(values.values()):
            continue
        twins = type(rec).objects.filter(org=rec.org, deleted=False, **values).exclude(pk=rec.pk)
        twin = twins.filter(Q(owner__isnull=True) | Q(owner=rec.owner_id) if rec.owner_id else Q(owner__isnull=True)).order_by("owner").first()
        if twin is None:
            continue
        try:
            with transaction.atomic():
                for m, name in _pointing(type(rec), True) + _children(type(rec)):
                    for x in m.objects.filter(org=rec.org, deleted=False, **{name: rec}):
                        _write(x, now_ms(), **{name: twin})
            return True
        except IntegrityError:
            return False
    return False


def _resolve(user, org, wf, ref_uid):
    target = wf.field.related_model.objects.filter(org=org, uid=ref_uid).filter(visible(user)).first()
    if target is None:
        raise ChangeError("unknown_ref", f"{wf.name}: {ref_uid}")
    if target.deleted and _is_master(type(target)):
        _revive(target)
    return target


def _targets(recs):
    """uid -> record of what [recs] name, one query a type."""
    ids = {}
    for r in recs:
        for f in _refs(type(r)):
            if getattr(r, f.attname) is not None:
                ids.setdefault(f.related_model, set()).add(getattr(r, f.attname))
    return {pk: t for model, pks in ids.items() for pk, t in model.objects.in_bulk(pks).items()}


def as_sent(user, recs):
    """
    The records as [user]'s devices get them: a reference they cannot follow
    (a tombstone, another person's record: left by older versions) is null,
    or they would skip the whole record.
    """
    targets = _targets([r for r in recs if not r.deleted])
    out = []
    for r in recs:
        sent = wire.record(r)
        for wf in wire.fields_of(type(r)).values() if not r.deleted else ():
            if wf.kind == "ref" and wf.field.null:
                t = targets.get(getattr(r, wf.field.attname))
                if t is not None and (t.deleted or t.owner_id not in (None, user.pk)):
                    sent["fields"][wf.name] = None
        out.append(sent)
    return out


def _owner_of_new(user, model, rec, central):
    if model.SCOPE == Scope.MASTER and central:
        if not user.can_edit_central:
            raise ChangeError("forbidden", "central")
        return None
    if model.SCOPE in (Scope.MASTER, Scope.USER):
        return user.pk
    parent = getattr(rec, model.PARENT, None)
    if parent is None:
        raise ChangeError("invalid", f"{model.PARENT} required")
    if parent.owner_id == user.pk or (parent.owner_id is None and user.can_edit_central):
        return parent.owner_id
    if parent.owner_id is None and parent.SCOPE == Scope.MASTER:
        # a personal contact or site of a central client or company
        return user.pk
    raise ChangeError("forbidden", f"{model.PARENT} not writable")


def apply(user, change, offset_ms=0, now=None, central=False):
    """
    One change of a push. Returns {"uid", "status": applied|conflict, "record"}
    (a delete of master data in use: conflict, "detail": "in_use");
    raises ChangeError for a change that cannot be applied at all. A new
    master record is personal, central only when asked (the web's forms).
    """
    if _group.get() is None:
        with group():
            return _apply(user, change, offset_ms, now, central)
    return _apply(user, change, offset_ms, now, central)


def _apply(user, change, offset_ms, now, central):
    g = _group.get()
    now = now_ms() if now is None else now
    org = user.org
    model = BY_TYPE.get(change["type"]) if isinstance(change.get("type"), str) else None
    if model is None:
        raise ChangeError("unknown_type", str(change.get("type")))
    try:
        uid = uuid.UUID(str(change.get("uid")))
    except ValueError:
        raise ChangeError("invalid", "uid") from None
    op = change.get("op", "upsert")
    with transaction.atomic():
        # the counter's lock serialises every write of the organisation
        rev = next_rev(org)
        rec = model.objects.filter(org=org, uid=uid).first()
        if op == "delete":
            if rec is None:
                return {"uid": str(uid), "status": "applied", "record": None}
            if not can_write(user, rec):
                raise ChangeError("forbidden")
            if not rec.deleted:
                if in_use(rec):
                    return {"uid": str(uid), "status": "conflict", "detail": IN_USE, "record": as_sent(user, [rec])[0]}
                if model is Segment:
                    g.snapshot(rec.entry_id)
                _tombstone(rec, org)
                if model is Segment:
                    g.touch(rec.entry_id, rec.pk)
            return {"uid": str(uid), "status": "applied", "record": wire.record(rec)}
        if op != "upsert":
            raise ChangeError("invalid", f"op {op!r}")
        if rec is not None and rec.deleted:
            return {"uid": str(uid), "status": "conflict", "record": wire.record(rec)}
        new = rec is None
        if new:
            rec = model(org=org, uid=uid)
        elif not can_write(user, rec):
            raise ChangeError("forbidden")
        fields = change.get("fields") or {}
        times = change.get("times") or {}
        if not isinstance(fields, dict) or not isinstance(times, dict):
            raise ChangeError("invalid", "fields and times: objects")
        known = wire.fields_of(model)
        refused = []
        old_parent = getattr(rec, model.PARENT + "_id") if model.PARENT and not new else None
        old = invariants.before(rec, new)
        personal = None
        for name, value in fields.items():
            wf = known.get(name)
            if wf is None:
                # unknown fields are ignored (a newer app)
                continue
            if wf.field.name in model.READ_ONLY:
                refused.append(name)
                continue
            t = times.get(name, change.get("time", now))
            if isinstance(t, bool) or not isinstance(t, int):
                raise ChangeError("invalid", f"time of {name}")
            t = min(t + offset_ms, now)
            if not new and rec.clock.get(wf.field.name, -1) >= t:
                refused.append(name)
                continue
            try:
                parsed = wf.parse(value)
            except wire.WireError as e:
                raise ChangeError("invalid", str(e)) from None
            if wf.kind == "ref":
                target = _resolve(user, org, wf, parsed) if parsed else None
                if target is not None and target.deleted:
                    # an activity's, or of one: those stay deleted
                    if wf.field.null:
                        target = None
                    elif new:
                        # added to an activity deleted meanwhile: deleted with it
                        rec.deleted = True
                    else:
                        raise ChangeError("unknown_ref", f"{wf.name}: {parsed}")
                if target is not None and target.owner_id is not None:
                    personal = name
                setattr(rec, wf.field.name, target)
            else:
                setattr(rec, wf.field.name, parsed)
            rec.clock[wf.field.name] = t
        if new:
            rec.owner_id = _owner_of_new(user, model, rec, central)
        elif model.PARENT and getattr(rec, model.PARENT + "_id") != old_parent:
            # moved under another parent (a personal client merged into a
            # central one): owned as a new child of that parent
            rec.owner_id = _owner_of_new(user, model, rec, False)
        if rec.owner_id is None and personal:
            # everybody gets the central record, only its owner the personal one it would name
            raise ChangeError("invalid", f"{personal}: personal")
        try:
            rec.full_clean(exclude=["org", "owner", "uid"], validate_unique=False)
        except ValidationError as e:
            raise ChangeError("invalid", "; ".join(f"{k}: {' '.join(v)}" for k, v in e.message_dict.items())) from None
        rule = invariants.record_rule(rec, old)
        if rule:
            raise ChangeError("invalid", rule)
        # the activities whose cross-record rules this change may break (a segment moved: both)
        activities = [rec.uid] if model is Entry else [old_parent, rec.entry_id] if model is Segment else []
        for a in activities:
            g.snapshot(a)
        rec.rev = rev
        try:
            with transaction.atomic():
                rec.save()
        except IntegrityError:
            # a natural key taken by another record (a tag's name): the phone adopts that one at its pull
            raise ChangeError("invalid", "duplicate") from None
        except (DataError, ValueError, OverflowError) as e:
            # a value the database cannot hold: this change only, not the whole push
            raise ChangeError("invalid", str(e)[:200]) from None
        for a in activities:
            g.touch(a, rec.pk if model is Segment else None)
        status = "conflict" if refused or rec.deleted else "applied"
        return {"uid": str(uid), "status": status, "record": as_sent(user, [rec])[0], **({"refused": refused} if refused else {})}


def push(device, body, now=None):
    now = now_ms() if now is None else now
    changes = body.get("changes")
    if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
        raise ChangeError("invalid", f"changes: a list of at most {MAX_CHANGES}")
    device_time = body.get("deviceTime")
    offset = now - device_time if isinstance(device_time, int) and not isinstance(device_time, bool) else 0
    if 0 < offset <= LATENCY_MS:
        # counted as a slow clock it would date a change after the next one, made on a quicker request
        offset = 0
    # changes refused by the cross-record rules: index -> rule
    refused = {}
    while True:
        try:
            results = _push_once(device.user, changes, offset, now, refused)
        except _Again:
            continue
        return {"serverTime": now_ms(), "results": results}


class _Again(Exception):
    pass


def _push_once(user, changes, offset, now, refused):
    """
    The push in one transaction. Commands pass through states that break the
    cross-record rules (a switch: one segment closed, one opened, the mode;
    in any order), so those rules are judged on the activities as the whole
    push leaves them. When one is broken anew the push is rolled back and
    applied again without the changes that touched that activity: they are
    answered `invalid` with the rule, the rest goes through. Before that, what
    another node opened meanwhile is merged (_Group.reconcile).
    """
    with transaction.atomic():
        g = _Group()
        token = _group.set(g)
        try:
            results = []
            for i, change in enumerate(changes):
                if not isinstance(change, dict):
                    results.append({"status": "error", "error": "invalid"})
                    continue
                if i in refused:
                    results.append({"uid": str(change.get("uid")), "status": "error", "error": "invalid", "detail": refused[i]})
                    continue
                g.index = i
                try:
                    results.append(apply(user, change, offset, now))
                except ChangeError as e:
                    results.append({"uid": str(change.get("uid")), "status": "error", "error": e.code, "detail": e.detail})
            _deletes(user, changes, results, offset, now)
            merged = g.reconcile(now)
            bad = g.offending()
        finally:
            _group.reset(token)
        if bad:
            # each round refuses at least one more change: it ends
            for entry_id, rule in bad.items():
                for i in g.touched[entry_id]:
                    refused.setdefault(i, rule)
            raise _Again
        for change, result in zip(changes, results):
            if result.get("record") and uuid.UUID(result["uid"]) in merged:
                _refresh(user, change, result)
    return results


def _refresh(user, change, result):
    """The answer to a change whose record the merge wrote afterwards: as it is now, a conflict when it is not as sent."""
    rec = BY_TYPE[change["type"]].objects.get(uid=result["uid"])
    result["record"] = as_sent(user, [rec])[0]
    stored = result["record"].get("fields", {})
    if any(stored.get(name, value) != value for name, value in (change.get("fields") or {}).items()) or rec.deleted:
        result["status"] = "conflict"


def _deletes(user, changes, results, offset, now):
    """
    The deletes of master data refused as in use, judged on what the whole
    push leaves: its other changes may release them (the app deletes a contact,
    then clears it from the activities). The sites and contacts deleted with a
    client or company that stays, stay too.
    """
    left = [i for i, r in enumerate(results) if r.get("detail") == IN_USE]
    progress = bool(left)
    while progress:
        progress = False
        for i in list(left):
            again = apply(user, changes[i], offset, now)
            if again.get("detail") == IN_USE and _merge(BY_TYPE[changes[i]["type"]].objects.get(uid=again["uid"])):
                again = apply(user, changes[i], offset, now)
            results[i] = again
            if again.get("detail") != IN_USE:
                left.remove(i)
                progress = True
    kept = {uuid.UUID(results[i]["uid"]): i for i in left}
    for i, change in enumerate(changes):
        result = results[i]
        if not kept or not isinstance(change, dict) or change.get("op") != "delete" or not result.get("record"):
            continue
        model = BY_TYPE[change["type"]]
        if model.SCOPE == Scope.CHILD and i not in left and _is_master(model):
            rec = model.objects.get(uid=result["uid"])
            if getattr(rec, rec.PARENT + "_id") in kept:
                _write(rec, now, deleted=False)
                results[i] = {"uid": result["uid"], "status": "conflict", "detail": IN_USE, "record": as_sent(user, [rec])[0]}
                left.append(i)
    for i in left:
        rec = BY_TYPE[changes[i]["type"]].objects.get(uid=results[i]["uid"])
        if any(kept.get(getattr(rec, f.attname), -1) > i for f in _refs(type(rec))):
            # the device stores the answers in order and has just deleted what this one names, answered later:
            # it sends this delete again, once it has that back
            results[i] = {"uid": results[i]["uid"], "status": "error", "error": "invalid", "detail": IN_USE}


def pull(user, cursor, limit=500):
    """
    A page of what changed after [cursor] (§5): about [limit] records, never
    part of a revision only, and before them those they name whose own
    revision comes later. CursorAhead when the server never got to [cursor].
    """
    org = user.org
    top = head(org)
    if cursor > top:
        raise CursorAhead(top)
    cursor = max(cursor, 0)
    exits = ScopeExit.objects.filter(user=user, rev__gt=cursor, rev__lte=top)
    sources = [m.objects.filter(org=org, rev__gt=cursor, rev__lte=top).filter(visible(user)) for m in SYNCED_MODELS]
    revs = sorted(rev for q in [*sources, exits] for rev in q.order_by("rev").values_list("rev", flat=True)[: limit + 1])
    upto = revs[limit - 1] if len(revs) > limit else top
    recs = sorted((r for q in sources for r in q.filter(rev__lte=upto)), key=lambda r: r.rev)
    # one that came back to the user is no longer gone, whatever its revision
    gone = [e for e in exits.filter(rev__lte=upto).order_by("rev")
            if e.type not in BY_TYPE or not BY_TYPE[e.type].objects.filter(org=org, uid=e.uid).filter(visible(user)).exists()]
    return {
        "serverTime": now_ms(),
        "cursor": upto,
        "more": upto < top,
        "records": as_sent(user, _named_later(user, recs, upto) + recs),
        "gone": [{"type": e.type, "uid": str(e.uid)} for e in gone],
    }


def _named_later(user, recs, upto):
    """The live records [recs] name, and those these name, that no page up to the revision [upto] has: parents first."""
    found = {}
    look = recs
    while look:
        look = [t for t in _targets([r for r in look if not r.deleted]).values()
                if t.rev > upto and not t.deleted and t.owner_id in (None, user.pk) and t.pk not in found]
        found.update((t.pk, t) for t in look)
    return sorted(found.values(), key=lambda r: SYNCED_MODELS.index(type(r)))
