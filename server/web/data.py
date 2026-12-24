# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""What a web user sees (docs/ARCHITECTURE.md §5) and the numbers the pages show."""

import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from accounts.models import Profile, User
from records.models import ActivityKind, Attachment, Client, Company, Entry, EntryStatus, Expense, Role, Segment, Tag


def parse_pk(value):
    """A number id from a request (?person=…), None when it is not one: a bad link is no server error."""
    value = str(value or "").strip()
    return int(value) if value.isascii() and value.isdigit() else None


def parse_uid(value):
    """A record's uid from a request, None when it is not one."""
    try:
        return uuid.UUID(str(value or "").strip())
    except ValueError:
        return None


def parse_cents(text):
    """An amount typed as "12,50" or "12.50", in cents; ValueError when it is not one."""
    try:
        amount = Decimal(text.replace(",", ".").strip())
        if not amount.is_finite() or abs(amount) > 10 ** 12:
            raise ValueError(text)
    except InvalidOperation:
        raise ValueError(text) from None
    return round(amount * 100)


def wall_minute(t, day, tz=None):
    """
    Minutes of [t] from the start of [day] on the wall clock, as the agenda and the time grid are drawn: on the days
    of the change of the hour the elapsed ones are an hour off.
    """
    local = timezone.localtime(t, tz)
    return (local.date() - day).days * 1440 + local.hour * 60 + local.minute


def with_current(choices, *current):
    """A form's choices and what the record has now, even archived or another person's: saving must not clear it."""
    choices = list(choices)
    have = {c.pk for c in choices}
    return choices + [c for c in current if c is not None and c.pk not in have]


def own_or_central(user):
    return Q(owner=user) | Q(owner__isnull=True)


def masters(user, model):
    """Master data a user picks from: central and their own, live ones."""
    return model.objects.filter(org=user.org, deleted=False).filter(own_or_central(user))


def companies(user):
    return masters(user, Company).filter(archived=False).order_by("name")


def clients(user):
    return masters(user, Client).filter(archived=False).select_related("company").order_by("company__name", "name")


def roles(user):
    return masters(user, Role).filter(archived=False).order_by("name")


def tags(user):
    """The tags a user picks from: central and their own, live ones."""
    return masters(user, Tag).filter(archived=False).order_by("position", "name")


def tag_colors(user):
    """name -> 0xRRGGBB or None of every tag the user sees; a central one wins over a personal one of the same name."""
    out = {}
    for name, color, owner in masters(user, Tag).order_by("-owner").values_list("name", "color", "owner"):
        if owner is None or name not in out:
            out[name] = color
    return out


def people(user):
    """Whose entries a user may read: own; a manager their team too; an admin everyone."""
    if user.is_admin:
        return User.objects.filter(org=user.org).exclude(profile=Profile.READER)
    if user.profile == Profile.MANAGER:
        return User.objects.filter(Q(pk=user.pk) | Q(manager=user), org=user.org)
    return User.objects.filter(pk=user.pk)


def readable_entries(user, binned=False):
    """
    The activities a user reads, out of the bin (deleted_utc): TODO ones and
    absences included; with [binned], the ones in the bin only (the bin page).
    """
    q = Entry.objects.filter(org=user.org, deleted=False, deleted_utc__isnull=not binned)
    q = q.select_related("company", "client", "role", "owner")
    if user.profile == Profile.READER:
        # a client company's administration: closed activities of its companies only
        return q.filter(company__in=user.companies.all(), status=EntryStatus.CLOSED, kind=ActivityKind.ACTIVITY)
    if user.profile == Profile.MANAGER and not user.is_admin:
        # their team's entries, and everyone's done for the companies they are responsible for
        return q.filter(Q(owner__in=people(user)) | Q(company__in=user.companies.all()))
    return q.filter(owner__in=people(user))


def readable_people(user):
    """The people a user picks in filters: whose entries they read (the team only edits)."""
    if user.profile == Profile.MANAGER and not user.is_admin:
        owners = Entry.objects.filter(org=user.org, deleted=False, company__in=user.companies.all()).values("owner")
        return User.objects.filter(Q(pk__in=people(user)) | Q(pk__in=owners), org=user.org).order_by("username")
    return people(user)


def writable(user, rec):
    return rec.owner_id == user.pk


def owner_times_fixed_for(user):
    """The user's policy locks "editable times" off: on the web too they only add travel and pauses."""
    from policies.effective import fixed_setting

    return fixed_setting(user, "editableTimes") is False


def owner_times_fixed(entry):
    return owner_times_fixed_for(entry.owner)


def can_fix_times(user, entry):
    """
    Who edits an entry's segments: its owner unless the policy locks the
    times; an admin, or the owner's manager, always (they fix what a
    locked phone cannot, e.g. segments a sync left overlapping).
    """
    if entry.owner_id == user.pk:
        return not owner_times_fixed(entry)
    return (user.is_admin or user.profile == Profile.MANAGER) and people(user).filter(pk=entry.owner_id).exists()


def todo_activities(org):
    """TODO activities, in the bin or not."""
    return Entry.objects.filter(org=org, deleted=False, kind=ActivityKind.ACTIVITY, status=EntryStatus.TODO)


def ticked(org):
    """TODO activities and closed ones without real segments (to-dos ticked off: "done" on the to-do pages)."""
    real = Segment.objects.filter(entry=OuterRef("pk"), deleted=False, planned=False)
    return Entry.objects.filter(org=org, deleted=False, kind=ActivityKind.ACTIVITY).filter(
        Q(status=EntryStatus.TODO) | Q(status=EntryStatus.CLOSED) & ~Exists(real))


def todos(user):
    return todo_activities(user.org).filter(owner=user).select_related("company", "client")


def assignable(user):
    """Who a user gives to-dos to: a manager their team, an admin everyone with data; themselves always."""
    if user.is_admin:
        q = User.objects.filter(org=user.org).exclude(profile=Profile.READER)
    elif user.profile == Profile.MANAGER:
        q = User.objects.filter(Q(pk=user.pk) | Q(manager=user), org=user.org)
    else:
        q = User.objects.filter(pk=user.pk)
    return q.filter(is_active=True).order_by("first_name", "username")


def team_todos(user):
    """The to-dos a user reads and edits: their own and those of whom they assign to."""
    return ticked(user.org).filter(owner__in=assignable(user)).select_related("company", "client", "owner", "assignment__by")


def day_bounds(day):
    tz = timezone.get_current_timezone()
    start = datetime.combine(day, time.min, tzinfo=tz)
    return start, start + timedelta(days=1)


def durations(segments, now=None):
    """Minutes per kind, the open segment up to now; planned segments never count."""
    now = now or timezone.now()
    out = {"WORK": 0, "TRAVEL": 0, "PAUSE": 0, "ABSENCE": 0}
    for s in segments:
        if s.planned:
            continue
        end = s.end_utc or now
        out[s.kind] = out.get(s.kind, 0) + max(0, int((end - s.start_utc).total_seconds() // 60))
    return out


def segments_of(entries):
    """The real segments (not planned) of each entry."""
    by = {}
    for s in Segment.objects.filter(entry__in=entries, deleted=False, planned=False).order_by("start_utc"):
        by.setdefault(s.entry_id, []).append(s)
    return by


def expenses_of(entries):
    by = {}
    for x in Expense.objects.filter(entry__in=entries, deleted=False):
        by.setdefault(x.entry_id, []).append(x)
    return by


def attachments_of(entries):
    """{entry uid: {kind: number}} of the live attachments (PHOTO, AUDIO, RECEIPT, FILE)."""
    by = {}
    for a in Attachment.objects.filter(entry__in=entries, deleted=False):
        by.setdefault(a.entry_id, {}).setdefault(a.kind, 0)
        by[a.entry_id][a.kind] += 1
    return by


def km_of(segments):
    """Km of the travel segments: the declared ones, else the estimated ones."""
    return round(sum((s.km_declared if s.km_declared is not None else s.km_estimated or 0)
                     for s in segments if s.kind == "TRAVEL" and not s.planned), 1)


def hm(minutes):
    return f"{minutes // 60}:{minutes % 60:02d}"
