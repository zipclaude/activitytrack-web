# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""Home, activities and to-dos in the browser (docs/ROADMAP.md phase 4)."""

import uuid
from datetime import date, datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from accounts.models import Profile
from records import activity as A
from records.models import ActivityKind, Attachment, Client, Company, Entry, EntryStatus, Expense, Role, Segment, tag_name

from . import data, homelist, ops, reporting, states

# the longest absence: a year (the app: TodoRepository.MAX_ABSENCE_DAYS)
MAX_ABSENCE_DAYS = 366


def _parse_dt(text):
    """A datetime-local input in the server's zone."""
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text)
        if not 1970 < when.year < 9000:
            # out of what the clocks and the database can hold
            raise ValueError(text)
        return timezone.make_aware(when, timezone.get_current_timezone())
    except ValueError:
        raise ops.OpError(_("data e ora non valide")) from None


def _need_dt(text):
    """The same, required."""
    when = _parse_dt(text)
    if when is None:
        raise ops.OpError(_("data e ora non valide"))
    return when


def _keep_dt(text, stored):
    """The time typed for one [stored]: the same minute is no change, its seconds stay."""
    when = _parse_dt(text)
    if when and stored and timezone.localtime(stored).replace(tzinfo=None, second=0, microsecond=0) == when.replace(tzinfo=None, second=0, microsecond=0):
        return stored
    return when


def _pick(user, model, uid, current=None):
    """The master record chosen in a form; [current], the one the activity has, whoever's and even archived."""
    uid = data.parse_uid(uid)
    if uid is None:
        return None
    if current is not None and current.uid == uid:
        return current
    return data.masters(user, model).filter(uid=uid).first()


def _entry(request, uid, write=False):
    entry = get_object_or_404(data.readable_entries(request.user), uid=uid)
    if write and not data.writable(request.user, entry):
        raise PermissionDenied
    return entry


# the types of attachment of the model: icon and label (the app's: Foto, Nota vocale, Scontrino, File)
ATTACHMENT_KINDS = {
    "PHOTO": ("photo", gettext_lazy("Foto")), "AUDIO": ("audio", gettext_lazy("Nota vocale")),
    "RECEIPT": ("receipt", gettext_lazy("Scontrino")), "FILE": ("file", gettext_lazy("File")),
}


def _rows(entries):
    """Entries with segments, totals and expenses for a list; each gets its state (.shown)."""
    states.annotate(entries)
    segs = data.segments_of(entries)
    exps = data.expenses_of(entries)
    atts = data.attachments_of(entries)
    out = []
    for e in entries:
        s = segs.get(e.uid, [])
        d = data.durations(s)
        km = data.km_of(s)
        out.append({
            "km": km if km else None,
            # one icon for each type of attachment present, in the order of ATTACHMENT_KINDS
            "kinds": [(k, atts[e.uid][k], *ATTACHMENT_KINDS[k]) for k in ATTACHMENT_KINDS if k in atts.get(e.uid, {})],
            "e": e,
            "start": s[0].start_utc if s else None,
            "end": None if not s or any(x.end_utc is None for x in s) else max(x.end_utc for x in s),
            "work": data.hm(d["WORK"]), "travel": data.hm(d["TRAVEL"]) if d["TRAVEL"] else "", "pause": data.hm(d["PAUSE"]) if d["PAUSE"] else "",
            "minutes": d,
            "expenses": sum(x.amount_cents for x in exps.get(e.uid, [])),
        })
    return out


def _only_planned(policy):
    """The policy lets activities start from a to-do only."""
    return policy.get("entries", {}).get("source") in ("plannedOnly", "todosOnly")


def _allowed(e):
    """The commands of the activity page for [e] (annotated): states.allowed with what its segments say."""
    segs = ops.real_segments(e)
    return states.allowed(e.shown, bool(segs), ops.previous_kind(e), completable=A.can_complete(e, segs),
                          completed=A.can_uncomplete(e))


def _is_incomplete(e):
    """A closed activity that is not complete (ACTIVITY-MODEL §2.4), the "details missing"."""
    states.annotate([e])
    return e.shown == A.INCOMPLETE


@login_required
def home(request):
    """Running activities, then one list of to-dos and stopped entries with the app's filters (manual §3)."""
    user = request.user
    if user.profile == Profile.READER:
        return redirect("report")
    g = request.GET
    now = timezone.now()
    from policies.effective import merged

    todos_on = merged(user).get("features", {}).get("todos", True) is not False
    offered = [s for s in homelist.SHOWS if todos_on or s != homelist.TODO]
    # the choices are remembered (app: homeWindow, homeShow); "f" marks a submitted form
    saved = request.session.get("home_filters", {})
    if g.get("f"):
        try:
            window = int(g.get("period", -1))
        except ValueError:
            window = -1
        f = {"period": window if window in homelist.WINDOWS else -1, "show": [x for x in g.getlist("show") if x in homelist.SHOWS],
             "company": g.get("company", ""), "tag": g.get("tag", "")}
        request.session["home_filters"] = f
    else:
        f = {"period": -1, "show": list(homelist.DEFAULT_SHOW), "company": "", "tag": "", **saved}
    show = [x for x in f["show"] if x in offered]
    company = _pick(user, Company, f["company"])
    company = company if company and not company.archived else None

    mine = Entry.objects.filter(org=user.org, owner=user, deleted=False, deleted_utc__isnull=True, kind=ActivityKind.ACTIVITY)
    mine = mine.select_related("company", "client", "role")
    running = _rows(list(mine.filter(status=EntryStatus.RUNNING).order_by("-created_utc")))
    for r in running:
        previous = ops.previous_kind(r["e"])
        r["actions"] = states.buttons(states.allowed(r["e"].shown, previous=previous))
    window = f["period"]
    stopped_q = mine.filter(status=EntryStatus.CLOSED)
    if window != 0:
        since = now - timedelta(hours=window if window > 0 else 36)
        # the incomplete ones whatever their age (§2.4: some work, and no client or no work segment)
        real = Segment.objects.filter(entry=OuterRef("pk"), deleted=False, planned=False)
        incomplete_q = Exists(real) & (Q(client__isnull=True) | ~Exists(real.filter(kind=ops.WORK))) & Q(completed_utc__isnull=True)
        stopped_q = stopped_q.filter(incomplete_q | Q(updated_utc__gte=since))
    rows = {r["e"].uid: r for r in _rows(list(stopped_q.order_by("-updated_utc")[:300]))}
    stopped = [(r["e"], r["end"] or r["e"].closed_utc or r["e"].updated_utc) for r in rows.values()]
    todos = list(data.todos(user).filter(deleted_utc__isnull=True)) if todos_on else []
    states.annotate(todos, now)
    carry = reporting.rules_for(user).carry_over_min
    tag = f["tag"] if (homelist.MISSING in show or homelist.DONE in show) else ""
    sections = homelist.sections(todos, stopped, show, window, company=company.uid if company else None, tag=tag or None,
                                 carry_over_min=carry, now=now)
    tags = sorted({t for e, _ in stopped for t in (e.tags or [])})
    listed = [(name, [(kind, obj, extra, rows.get(obj.uid) if kind == "entry" else None) for kind, obj, extra in items]) for name, items in sections]

    def link(**kw):
        q = QueryDict(mutable=True)
        q.update({"f": "1", "period": f["period"], "company": f["company"], "tag": f["tag"]})
        for x in kw.pop("show", show):
            q.appendlist("show", x)
        q.update(kw)
        return "?" + q.urlencode()

    return render(request, "web/home.html", {
        "running": running, "sections": listed, "first": not user.devices.exists() if user.syncs else False,
        "f": f, "show": show, "offered": offered, "windows": homelist.WINDOWS, "companies": data.companies(user), "company": company,
        "tags": tags, "tag": tag, "todos_on": todos_on, "today": timezone.localdate(),
        "travel_on": merged(user).get("features", {}).get("travel", True) is not False,
        "show_changed": set(show) != set(homelist.DEFAULT_SHOW) & set(offered),
        "only_todo": link(show=[homelist.TODO]), "only_done": link(show=[homelist.DONE]), "show_all": link(show=offered),
    })


@login_required
def entry_new(request):
    user = request.user
    if not user.syncs:
        raise PermissionDenied
    fixed = data.owner_times_fixed_for(user)
    todo_uid = data.parse_uid(request.GET.get("todo") or request.POST.get("todo"))
    todo = data.todos(user).filter(uid=todo_uid).first() if todo_uid else None
    current = (todo.company, todo.client, todo.role) if todo else (None, None, None)
    if request.method == "POST":
        from policies.effective import merged

        p = request.POST
        try:
            client = _pick(user, Client, p.get("client"), current[1])
            company = client.company if client and client.company_id else _pick(user, Company, p.get("company"), current[0])
            kwargs = {"company": company, "client": client, "role": _pick(user, Role, p.get("role"), current[2]),
                      "activity": p.get("activity", "").strip(), "todo": todo}
            if todo is None and _only_planned(merged(user)):
                raise ops.OpError(_("la policy permette di iniziare solo da una voce Da fare"))
            if fixed and p.get("when") in ("started", "past"):
                raise ops.OpError(_("la policy non consente di scegliere gli orari"))
            if p.get("when") == "past":
                e = ops.record_past(user, start_at=_need_dt(p.get("start")), end_at=_need_dt(p.get("end")), **kwargs)
            else:
                e = ops.start(user, at=_need_dt(p.get("start")) if p.get("when") == "started" else None, **kwargs)
            return redirect("entry", uid=e.uid)
        except (ops.OpError, OverflowError) as e:
            messages.error(request, str(e))
    initial = {"client": str(todo.client_id or "") if todo else "", "company": str(todo.company_id or "") if todo else "",
               "role": str(todo.role_id or "") if todo else "", "activity": todo.activity or "" if todo else ""}
    # opened from the agenda for an activity already done: the form comes on "Passata", with the times of the slot
    when = request.GET.get("when") if request.GET.get("when") in ("started", "past") and not fixed else "now"
    return render(request, "web/entry_new.html", {
        "companies": data.with_current(data.companies(user), current[0]), "clients": data.with_current(data.clients(user), current[1]),
        "roles": data.with_current(data.roles(user), current[2]),
        "todo": todo, "initial": initial, "fixed": fixed, "when": when,
        "start": _iso_datetime(request.GET.get("start")), "end": _iso_datetime(request.GET.get("end")),
    })


def _start_trip(user, target, p):
    """
    A trip for [target] (a person [user] may act for) from the form [p]: never anonymous, it is identified by
    the person, the company and the client (the owner's decision on issue #66), all three required among those
    the person sees; a client of a company goes with that company only (Client.company, null for a client of no
    company). A to-do of the person may be linked and brings its company and client when the form has none. Where
    the person sees no company at all, or no client at all, that one cannot be asked for and is left out. The
    policy of [target] holds for travel and for where activities start. For somebody else only a trip already
    made is recorded: a running one would suspend the activities the person has open on their phone.
    """
    from policies.effective import merged

    policy = merged(target)
    if policy.get("features", {}).get("travel", True) is False:
        raise ops.OpError(_("la policy non consente i viaggi"))
    todo = None
    if p.get("todo"):
        todo = data.todo_activities(user.org).filter(
            uid=data.parse_uid(p["todo"]), owner=target, deleted_utc__isnull=True).first()
        if todo is None:
            raise ops.OpError(_("la voce Da fare scelta non è di questa persona o non c'è più"))
    client = _pick(target, Client, p.get("client")) or (todo.client if todo else None)
    company = _pick(target, Company, p.get("company")) or (todo.company if todo and not p.get("client") else None)
    if client and client.company_id:
        if company and company.uid != client.company_id:
            raise ops.OpError(_("il cliente scelto non è di questa azienda"))
        # a client brings its company
        company = company or data.masters(target, Company).filter(uid=client.company_id).first()
    if company is None and data.companies(target).exists():
        raise ops.OpError(_("scegli l'azienda del viaggio"))
    if client is None and data.clients(target).exists():
        raise ops.OpError(_("scegli il cliente del viaggio"))
    role, activity = _pick(target, Role, p.get("role")), p.get("activity", "").strip()
    if _only_planned(policy) and todo is None:
        raise ops.OpError(_("la policy permette di iniziare solo da una voce Da fare"))
    when = p.get("when") if p.get("when") in ("now", "started", "past") else "now"
    if target != user and when != "past":
        raise ops.OpError(_("per un'altra persona si può registrare solo un viaggio già fatto"))
    if target == user and when != "now" and data.owner_times_fixed_for(user):
        raise ops.OpError(_("la policy non consente di scegliere gli orari"))
    kwargs = {"company": company, "client": client, "role": role, "activity": activity, "todo": todo,
              "mode": ops.TRAVEL}
    begin, end = _parse_dt(p.get("start")), _parse_dt(p.get("end"))
    if when == "past":
        if not (begin and end):
            raise ops.OpError(_("data e ora non valide"))
        return ops.record_past(target, start_at=begin, end_at=end, **kwargs)
    if when == "started" and not begin:
        raise ops.OpError(_("data e ora non valide"))
    return ops.start(target, at=begin if when == "started" else None, **kwargs)


@login_required
def travel_new(request):
    """The Home's Viaggio: a trip of a chosen person for a chosen activity, not an anonymous one from the web."""
    user = request.user
    if not user.syncs:
        raise PermissionDenied
    people = data.assignable(user)
    p = request.POST
    if request.method == "POST":
        target = people.filter(pk=data.parse_pk(p.get("person"))).first() if p.get("person") else user
        if target is None:
            raise PermissionDenied
        try:
            e = _start_trip(user, target, p)
            return redirect("entry", uid=e.uid)
        except ops.OpError as err:
            messages.error(request, str(err))
    todos = data.todo_activities(user.org).filter(owner__in=people, deleted_utc__isnull=True)
    todos = todos.select_related("owner", "client", "company")
    todos = todos.order_by("owner__first_name", "owner__username", "activity")
    return render(request, "web/travel_new.html", {
        "people": people if people.count() > 1 else None, "todos": todos, "companies": data.companies(user),
        "clients": data.clients(user), "roles": data.roles(user), "fixed": data.owner_times_fixed_for(user),
        "initial": {"client": p.get("client", ""), "company": p.get("company", ""), "activity": p.get("activity", "")},
        "v": p, "when": p.get("when") if p.get("when") in ("started", "past") else "now",
    })


# the orders of the Attività page: key, label, the direction it starts with
ENTRY_SORTS = (
    ("date", gettext_lazy("Data")), ("start", gettext_lazy("Ora di inizio")), ("company", gettext_lazy("Azienda")),
    ("client", gettext_lazy("Cliente")), ("work", gettext_lazy("Durata")), ("state", gettext_lazy("Stato")),
    ("person", gettext_lazy("Persona")),
)
FIRST_DESC = ("date", "work")


def _entry_order(g, people):
    """(sort, direction) of the request: ?sort=date|start|company|client|work|state|person and ?dir=asc|desc."""
    keys = [k for k, _l in ENTRY_SORTS if k != "person" or people]
    sort = g.get("sort") if g.get("sort") in keys else "date"
    direction = g.get("dir") if g.get("dir") in ("asc", "desc") else ("desc" if sort in FIRST_DESC else "asc")
    return sort, direction


def _sorted_entries(rows, sort, direction):
    """The rows in the order asked; the ones without a value stay last in either direction."""
    def key(r):
        e = r["e"]
        if sort == "date":
            return (r["day"], r["start"].timestamp() if r["start"] else timezone.localtime(e.created_utc).timestamp())
        if sort == "start":
            t = timezone.localtime(r["start"]) if r["start"] else None
            return t.hour * 60 + t.minute if t else None
        if sort == "company":
            return e.company.name.casefold() if e.company else None
        if sort == "client":
            return e.client.name.casefold() if e.client else None
        if sort == "work":
            return r["minutes"]["WORK"]
        if sort == "state":
            return str(states.label(e.shown, e)).casefold()
        return (e.owner.get_full_name() or e.owner.username).casefold()

    keyed = [(key(r), i, r) for i, r in enumerate(rows)]
    full = sorted((x for x in keyed if x[0] is not None), key=lambda x: (x[0], x[1]), reverse=direction == "desc")
    return [r for _k, _i, r in full] + [r for k, _i, r in keyed if k is None]


@login_required
def entries(request):
    user = request.user
    q = data.readable_entries(user)
    g = request.GET
    today = timezone.localdate()
    try:
        since = date.fromisoformat(g.get("from")) if g.get("from") else today - timedelta(days=30)
        until = date.fromisoformat(g.get("to")) if g.get("to") else today
    except ValueError:
        since, until = today - timedelta(days=30), today
    # created in the period, or with time in it: one recorded later (a past activity) belongs to the period it was
    # done in
    lo, hi = data.day_bounds(since)[0], data.day_bounds(until)[1]
    inside = Segment.objects.filter(
        entry=OuterRef("pk"), deleted=False, planned=False, start_utc__gte=lo, start_utc__lt=hi)
    q = q.filter(Q(created_utc__gte=lo - timedelta(days=1), created_utc__lt=hi) | Exists(inside))
    # a filter that is not an id is left out, as a bad link
    if data.parse_uid(g.get("company")):
        q = q.filter(company__uid=data.parse_uid(g["company"]))
    if data.parse_pk(g.get("person")) is not None:
        q = q.filter(owner_id=data.parse_pk(g["person"]))
    q = q.order_by("-created_utc")
    # the state filter is the displayed state (ACTIVITY-MODEL §2.2), not the stored status: before the newest 500 are taken
    if g.get("status") in states.UI:
        found = list(q)
        states.annotate(found)
        rows = _rows([e for e in found if e.shown == g["status"]][:500])
    else:
        rows = _rows(list(q[:500]))
    rows = [r for r in rows if not r["start"] or (data.day_bounds(since)[0] <= r["start"] < data.day_bounds(until)[1])]
    people = data.readable_people(user) if user.profile in (Profile.ADMIN, Profile.MANAGER) or user.is_admin else None
    sort, direction = _entry_order(g, bool(people))
    for r in rows:
        r["day"] = timezone.localtime(r["start"] or r["e"].created_utc).date()
    rows = _sorted_entries(rows, sort, direction)
    if sort == "date":
        # by day, as it has always been; the other orders are one list, each row with its day
        days = {}
        for r in rows:
            days.setdefault(r["day"], []).append(r)
        days = list(days.items())
    else:
        days = None
    return render(request, "web/entries.html", {
        "days": days, "flat": rows if days is None else None, "sort": sort, "dir": direction,
        "sorts": [(k, v) for k, v in ENTRY_SORTS if k != "person" or people], "since": since, "until": until, "f": g,
        "companies": data.companies(user) if user.profile != Profile.READER else user.companies.all(),
        "people": people,
        "statuses": [(k, v[1]) for k, v in states.UI.items() if k != A.DELETED],
    })


def _tags_free(owner):
    """Free tags besides the master data's: unless the owner's policy locks them off (issue #133)."""
    from policies.effective import fixed_setting

    return fixed_setting(owner, "tagsFreeText") is not False


def _tags(entry, text):
    """The tags typed in the sheet, normalised as the app does; only known ones (or ones already there) when free tags are off."""
    tags = []
    for word in text.replace(",", " ").split():
        t = tag_name(word)
        if t and t not in tags:
            tags.append(t)
    if not _tags_free(entry.owner):
        known = {t.name for t in data.tags(entry.owner)} | set(entry.tags or [])
        unknown = [t for t in tags if t not in known]
        if unknown:
            raise ops.OpError(_("solo i tag dell'anagrafica: %(t)s non c'è") % {"t": ", ".join(unknown)})
    return sorted(tags)


@login_required
def busy(request):
    """
    The minutes of a day taken by the segments of whose times are being
    chosen, for the hatched cells of the time grid (pickers.js, issue #38):
    the user's own, or the entry's owner's on its sheet for who fixes its
    times; one segment, the one being changed, left out.
    """
    try:
        day = date.fromisoformat(request.GET.get("day", ""))
        entry_uid = uuid.UUID(request.GET["entry"]) if request.GET.get("entry") else None
        segment_uid = uuid.UUID(request.GET["segment"]) if request.GET.get("segment") else None
    except ValueError:
        return JsonResponse({"busy": []})
    owner = request.user
    if entry_uid:
        e = _entry(request, entry_uid)
        if e.owner_id != request.user.pk and not data.can_fix_times(request.user, e):
            # someone else's day only to who may change that entry's times: a
            # reader, or a manager for a company, sees just the entry itself
            return JsonResponse({"busy": []})
        owner = e.owner
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, datetime.min.time()), tz)
    end = start + timedelta(days=1)
    q = Segment.objects.filter(owner=owner, deleted=False, planned=False, entry__deleted=False, entry__deleted_utc__isnull=True, start_utc__lt=end).filter(Q(end_utc__isnull=True) | Q(end_utc__gt=start))
    if segment_uid:
        q = q.exclude(uid=segment_uid)
    now = timezone.now()
    out = []
    for s in q:
        a, b = max(s.start_utc, start), min(s.end_utc or now, end)
        if b > a:
            up = b.second or b.microsecond
            out.append([data.wall_minute(a, day, tz), data.wall_minute(b, day, tz) + (1 if up else 0)])
    return JsonResponse({"busy": sorted(out)})


# the commands the to-do page offers; its older buttons (done, ignored, open) still post their state
TODO_COMMANDS = (
    "start_work", "start_travel", "tick", "untick", "delete", "reopen_work", "reopen_travel")
LEGACY_STATES = {"done": "tick", "ignored": "delete", "open": "untick"}
# the commands of ACTIVITY-MODEL §3 the pages post; "travel" and "stop" may first ask (3 and 3.2)
SWITCH = {"pause": ops.PAUSE, "travel_no": ops.TRAVEL, "work": ops.WORK, "travel": ops.TRAVEL}
# the answers of the question pages and the older names, as the command they stand for
ASKED = {"travel_yes": "travel", "travel_no": "travel", "finish": "stop", "stop_return": "stop", "stop_travel": "stop",
         "reopen": "reopen_work"}
# what _command runs
COMMANDS_RUN = set(SWITCH) | set(ASKED) | {
    "resume", "start_work", "start_travel", "stop", "reopen_work", "reopen_travel", "tick", "untick", "delete", "complete", "uncomplete"}


def _command(request, e, action, actor=None):
    """
    Runs a command on [e] as its owner and returns where to go next, or None
    for an unknown one. Starting travel from work and stopping an activity
    with a return trip to offer first go to the question page (?ask=).
    """
    user = actor or request.user
    here = reverse("entry", args=[e.uid])
    # only what the state allows (§3), as the buttons: a stale page or a forged post runs nothing else
    if action in COMMANDS_RUN:
        states.annotate([e])
        if ASKED.get(action, action) not in _allowed(e):
            raise ops.OpError(_("azione non consentita in questo stato"))
    if action == "travel" and e.status == EntryStatus.RUNNING and e.mode == ops.WORK:
        return here + "?ask=travel"
    if action in SWITCH:
        ops.switch(user, e, SWITCH[action])
    elif action == "resume":
        ops.switch(user, e, ops.previous_kind(e) or ops.WORK)
    elif action == "travel_yes":
        return reverse("entry", args=[ops.travel_from_work(user, e, True).uid])
    elif action in ("start_work", "start_travel"):
        mode = ops.WORK if action == "start_work" else ops.TRAVEL
        ops.start(user, todo=e, mode=mode, company=e.company, client=e.client, role=e.role,
                  activity=e.activity or "")
    elif action == "stop" and ops.outbound(e) is not None and e.status == EntryStatus.RUNNING:
        return here + "?ask=stop"
    elif action in ("stop", "finish", "stop_return", "stop_travel"):
        if action == "stop_travel":
            ops.switch(user, e, ops.TRAVEL)
            return here
        if action == "stop_return":
            if data.owner_times_fixed(e):
                raise ops.OpError(_("la policy non consente di scegliere gli orari"))
            ops.stop_with_return(user, e)
        else:
            ops.stop(user, e)
        e.refresh_from_db()
        if _is_incomplete(e):
            messages.info(request, _("Mancano dei dettagli: completa l'attività."))
        return here
    elif action in ("reopen_work", "reopen_travel", "reopen"):
        ops.reopen(user, e, ops.TRAVEL if action == "reopen_travel" else ops.WORK)
    elif action == "tick":
        ops.tick(user, e)
    elif action == "untick":
        ops.untick(user, e)
    elif action == "complete":
        ops.complete(user, e)
    elif action == "uncomplete":
        ops.uncomplete(user, e)
    elif action == "delete":
        ops.to_bin(user, e)
        messages.success(request, _("Attività eliminata: è nel cestino."))
        return reverse("entries")
    else:
        return None
    return here


@login_required
def entry(request, uid):
    user = request.user
    e = _entry(request, uid)
    can = data.writable(user, e)
    fix = data.can_fix_times(user, e)
    if request.method == "POST":
        p = request.POST
        action = p.get("action")
        if action in ("segment", "add_segment") and fix:
            # an admin or a manager writes the owner's records as the owner
            user = e.owner
        elif not (can and (action != "segment" and (action != "add_segment" or p.get("kind") in (ops.TRAVEL, ops.PAUSE)))):
            # with the times locked the owner only adds forgotten travel and pauses, as on the phone
            raise PermissionDenied
        try:
            if action in ("segment", "add_segment") and e.kind != ActivityKind.ACTIVITY:
                # an absence has its own segments only (ACTIVITY-MODEL §1.2); a to-do's are its plan (ops.add_segment)
                raise ops.OpError(_("azione non consentita in questo stato"))
            if action == "save":
                client = _pick(user, Client, p.get("client"), e.client)
                company = client.company if client and client.company_id else _pick(user, Company, p.get("company"), e.company)
                role = _pick(user, Role, p.get("role"), e.role)
                tags = _tags(e, p.get("tags", ""))
                ops.edit_entry(user, e, {
                    "companyUid": str(company.uid) if company else None, "clientUid": str(client.uid) if client else None,
                    "roleUid": str(role.uid) if role else None,
                    "activity": p.get("activity", "").strip() or None, "notes": p.get("notes", "").strip() or None,
                    "locality": p.get("locality", "").strip() or None, "tags": tags,
                })
                messages.success(request, _("Attività salvata."))
            elif action not in ("segment", "add_segment", "expense", "remove_expense"):
                to = _command(request, e, action)
                if to is None:
                    raise ops.OpError(_("azione sconosciuta"))
                return redirect(to)
            elif action == "segment":
                seg = get_object_or_404(Segment, entry=e, uid=data.parse_uid(p.get("segment")), deleted=False)
                if p.get("remove"):
                    ops.remove_segment(user, seg)
                else:
                    start = _keep_dt(p.get("start"), seg.start_utc)
                    if start is None:
                        raise ops.OpError(_("data e ora non valide"))
                    ops.edit_segment(user, seg, start_at=start, end_at=_keep_dt(p.get("end"), seg.end_utc), kind=p.get("kind", seg.kind))
            elif action == "add_segment":
                ops.add_segment(user, e, start_at=_need_dt(p.get("start")), end_at=_need_dt(p.get("end")), kind=p.get("kind", ops.WORK))
            elif action == "expense":
                cents = data.parse_cents(p.get("amount", "0"))
                ops.add_expense(user, e, cents=cents, description=p.get("description", ""))
            elif action == "remove_expense":
                x = get_object_or_404(Expense, entry=e, uid=data.parse_uid(p.get("expense")), deleted=False)
                ops.delete(user, "expense", x.uid)
            else:
                raise ops.OpError(_("azione sconosciuta"))
        except (ops.OpError, ValueError, OverflowError) as err:
            messages.error(request, str(err))
        return redirect("entry", uid=e.uid)
    e.refresh_from_db()
    if e.kind == ActivityKind.ABSENCE or e.status == EntryStatus.TODO:
        return redirect("todo_edit", uid=e.uid)
    segs = list(Segment.objects.filter(entry=e, deleted=False).order_by("start_utc"))
    states.annotate([e])
    ask = request.GET.get("ask") if can and e.status == EntryStatus.RUNNING else None
    return render(request, "web/entry.html", {
        "ask": ask if ask in ("travel", "stop") else None,
        "return_trip": ask == "stop" and not data.owner_times_fixed(e),
        "actions": states.buttons(_allowed(e)),
        "form_url": "",
        "e": e, "can": can, "fix": fix, "segments": segs, "tags_free": _tags_free(e.owner), "tag_names": [t.name for t in data.tags(e.owner)], "d": {k: data.hm(v) for k, v in data.durations(segs).items()},
        "expenses": Expense.objects.filter(entry=e, deleted=False).order_by("created_utc"),
        "attachments": Attachment.objects.filter(entry=e, deleted=False).order_by("created_utc"),
        "companies": data.with_current(data.companies(user), e.company), "clients": data.with_current(data.clients(user), e.client),
        "roles": data.with_current(data.roles(user), e.role),
        "complete": A.complete(e, segs), "kinds": [ops.WORK, ops.TRAVEL, ops.PAUSE] if fix else [ops.TRAVEL, ops.PAUSE],
    })


@login_required
def bin_page(request):
    """
    The bin (ACTIVITY-MODEL §3 delete): deleted activities, restorable; the
    only place where one is deleted for good. Only an owner changes theirs.
    """
    user = request.user
    if user.profile == Profile.READER:
        raise PermissionDenied
    if request.method == "POST":
        uid = data.parse_uid(request.POST.get("uid"))
        e = get_object_or_404(data.readable_entries(user, binned=True), uid=uid)
        if not data.writable(user, e):
            raise PermissionDenied
        try:
            if request.POST.get("action") == "restore":
                ops.restore(user, e)
                messages.success(request, _("Attività ripristinata."))
            elif request.POST.get("action") == "purge":
                ops.purge(user, e)
                messages.success(request, _("Attività eliminata definitivamente."))
        except ops.OpError as err:
            messages.error(request, str(err))
        return redirect("bin")
    items = list(data.readable_entries(user, binned=True).order_by("-deleted_utc")[:500])
    states.annotate(items)
    return render(request, "web/bin.html", {
        "items": [(e, data.writable(user, e)) for e in items],
        "restore": states.buttons(["restore"])[0], "purge": states.buttons(["purge"])[0],
    })


@login_required
def attachment(request, uid):
    att = get_object_or_404(Attachment, uid=uid, deleted=False, has_file=True)
    _entry(request, att.entry_id)
    from sync.views import file_path, serve_file

    return serve_file(att, file_path(att))


@login_required
def todos(request):
    user = request.user
    if not user.syncs:
        raise PermissionDenied
    now = timezone.now()
    show = request.GET.get("show", "open")
    # a manager or an admin: their own, one person's, or everyone's they assign to ("all")
    people = data.assignable(user)
    who = request.GET.get("person", "")
    q = data.team_todos(user)
    if who == "all" and people.count() > 1:
        pass
    elif who and people.filter(pk=data.parse_pk(who)).exists():
        q = q.filter(owner_id=who)
    else:
        who = ""
        q = q.filter(owner=user)
    # in the bin they are not listed (the bin page has them); absences have their own tab
    q = q.filter(deleted_utc__isnull=True)
    rows = list(q.order_by("due_date", "plan_date", "activity"))
    if show in ("absences", "all"):
        owners = people if who == "all" else [user] if not who else [who]
        absences = Entry.objects.filter(
            org=user.org, deleted=False, deleted_utc__isnull=True, kind=ActivityKind.ABSENCE,
            owner__in=owners)
        rows += list(absences.select_related("company", "owner").order_by("-created_utc"))
    states.annotate(rows, now)
    wanted = {"open": states.OPEN, "done": (A.DONE,), "absences": (A.ABSENCE,)}.get(show)
    items = [(t, t.shown) for t in rows if wanted is None or t.shown in wanted]
    return render(request, "web/todos.html", {
        "items": items, "show": show, "people": people if people.count() > 1 else None, "who": who,
        "person_q": f"&person={who}" if who else "",
    })


def _absence_days(entry):
    """(first day, last day, start "HH:MM", end "HH:MM") of an absence's segments, as the form has."""
    tz = timezone.get_current_timezone()
    segs = list(Segment.objects.filter(entry=entry, deleted=False).order_by("start_utc"))
    if not segs:
        return "", "", "", ""
    local = [(timezone.localtime(x.start_utc, tz), x.end_utc and timezone.localtime(x.end_utc, tz))
             for x in segs]
    first, last = local[0][0].date(), local[-1][0].date()
    days = {a.date() for a, _ in local}
    # times: one segment a day, all from the same time to the same time
    same = len(days) == len(local) and all(b and b.date() == a.date() for a, b in local) \
        and len({(a.strftime("%H:%M"), b.strftime("%H:%M")) for a, b in local}) == 1
    start, end = ("", "")
    if same:
        start, end = local[0][0].strftime("%H:%M"), local[0][1].strftime("%H:%M")
    return first.isoformat(), last.isoformat() if last != first else "", start, end


@login_required
def todo_edit(request, uid=None):
    """
    A to-do (a TODO activity) or an absence (an ABSENCE activity), new or
    changed; the form of the to-do of before 1.0.
    """
    user = request.user
    if not user.syncs:
        raise PermissionDenied
    people = data.assignable(user)
    todo = None
    if uid:
        absences = Entry.objects.filter(
            org=user.org, deleted=False, deleted_utc__isnull=True, kind=ActivityKind.ABSENCE,
            owner__in=people)
        absences = absences.select_related("company", "client", "owner", "assignment__by")
        todos = data.team_todos(user).filter(deleted_utc__isnull=True)
        todo = get_object_or_404(todos | absences, uid=uid)
    absence = (todo.kind if todo else request.POST.get("kind") or request.GET.get("kind")) == ActivityKind.ABSENCE
    # opened from the agenda: back there afterwards
    back = request.POST.get("next") or request.GET.get("next") or ""
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        back = ""
    back = back or reverse("todos")
    days = _absence_days(todo) if todo and absence else ("", "", "", "")
    if request.method == "POST":
        p = request.POST
        try:
            command = p.get("action") or LEGACY_STATES.get(p.get("state"))
            if command and todo:
                if command not in TODO_COMMANDS or (absence and command != "delete"):
                    raise ops.OpError(_("azione sconosciuta"))
                if command not in ("tick", "untick", "delete") and todo.owner_id != user.pk:
                    raise PermissionDenied
                to = _command(request, todo, command, actor=todo.owner)
                return redirect(to if command.startswith(("start", "reopen")) else back)
            title = p.get("title", "").strip()
            if not title and not absence:
                raise ops.OpError(_("il titolo è obbligatorio"))
            owner = todo.owner if todo else user
            to = people.filter(pk=data.parse_pk(p.get("owner"))).first() if p.get("owner") else owner
            if to is None:
                raise PermissionDenied

            def minutes(t):
                hh, mm = t.split(":")
                return int(hh) * 60 + int(mm)
            plan_time = p.get("plan_time") or None
            if absence:
                if not p.get("plan_date"):
                    raise ops.OpError(_("la data è obbligatoria"))
                first = date.fromisoformat(p["plan_date"])
                last = date.fromisoformat(p["plan_end"]) if p.get("plan_end") else first
                if not 0 <= (last - first).days < MAX_ABSENCE_DAYS:
                    raise ops.OpError(_("l'ultimo giorno non è valido"))
                start, duration = None, None
                if plan_time:
                    start = minutes(plan_time)
                    if p.get("end_time"):
                        duration = minutes(p["end_time"]) - start
                        if duration <= 0:
                            raise ops.OpError(_("l'ora di fine deve seguire quella di inizio"))
                    elif p.get("duration"):
                        duration = int(p["duration"])
                kind = p.get("absence_kind") if p.get("absence_kind") in A.ABSENCE_KINDS else \
                    A.absence_kind_of(title) or (todo.absence_kind if todo else A.ABSENCE)
                label = None if A.absence_kind_of(title) else title or None
                company = _pick(user, Company, p.get("company"), todo.company if todo else None)
                if todo and to != todo.owner:
                    raise PermissionDenied
                # the segments are written anew only when the days or times change
                end_text = p.get("end_time") or ""
                if not end_text and plan_time and duration:
                    end_text = hhmm_add(plan_time, duration)
                last_text = p.get("plan_end", "") if p.get("plan_end") != p.get("plan_date") else ""
                same = todo and (p.get("plan_date", ""), last_text,
                                 plan_time or "", end_text if plan_time else "") == days
                notes = p.get("notes", "").strip() or None
                if same:
                    ops.edit_entry(to, todo, {
                        "absenceKind": kind, "notes": notes, "activity": label,
                        "companyUid": str(company.uid) if company else None})
                else:
                    ops.save_absence(user, todo.uid if todo else None, first=first, last=last, start_min=start, duration_min=duration,
                                     absence_kind=kind, activity=label, company=company,
                                     notes=notes, owner=to)
                messages.success(request, _("Voce salvata.") if to == user else _("Voce assegnata a %(name)s.") % {"name": to.get_full_name() or to.username})
                return redirect(back)
            client = _pick(user, Client, p.get("client"), todo.client if todo else None)
            company = client.company if client and client.company_id else _pick(user, Company, p.get("company"), todo.company if todo else None)
            due_time = p.get("due_time") or None
            fields = {
                "activity": title, "notes": p.get("notes", "").strip() or None,
                "companyUid": str(company.uid) if company else None, "clientUid": str(client.uid) if client else None,
                "dueDate": p.get("due_date") or None, "dueTimeMin": minutes(due_time) if due_time else None,
                "planDate": p.get("plan_date") or None, "planStartMin": minutes(plan_time) if plan_time and p.get("plan_date") else None,
                "durationMin": int(p["duration"]) if p.get("duration") else None,
                # 0 none .. 5 emergency (ACTIVITY-MODEL §5)
                "priority": min(max(int(p["priority"]), 0), A.PRIORITY_MAX) if p.get("priority") else 0,
            }
            with transaction.atomic():
                # saved as its owner's, then given: what they chose for it is what the new owner must see.
                # A reassignment that fails leaves the to-do as it was
                saved = ops.save_todo(user, todo.uid if todo else None, fields, owner=todo.owner if todo else to)
                if todo and to != todo.owner:
                    ops.assign(user, todo, to)
            if not todo and to != user:
                ops.assign(user, Entry.objects.get(uid=saved), to)
            messages.success(request, _("Voce salvata.") if to == user else _("Voce assegnata a %(name)s.") % {"name": to.get_full_name() or to.username})
            return redirect(back)
        except (ops.OpError, ValueError, OverflowError) as err:
            messages.error(request, str(err))

    def hhmm(m):
        return f"{m // 60:02d}:{m % 60:02d}" if m is not None else ""
    end_time = ""
    if absence and todo:
        plan_date, plan_end, plan_time, end_time = days
        duration = ""
    elif absence:
        plan_date, plan_end, duration = _iso_date(request.GET.get("plan_date")), "", ""
        plan_time = _hhmm(request.GET.get("plan_time"))
    else:
        plan_date = todo.plan_date.isoformat() if todo and todo.plan_date else "" if todo else _iso_date(request.GET.get("plan_date"))
        plan_end, duration = "", todo.duration_min if todo and todo.duration_min else ""
        plan_time = hhmm(todo.plan_start_min) if todo else _hhmm(request.GET.get("plan_time"))
    mine = todo is None or todo.owner_id == user.pk
    actions = []
    if todo:
        states.annotate([todo])
        keys = states.allowed(todo.shown, bool(ops.real_segments(todo)))
        actions = states.buttons(
            [k for k in keys if k in TODO_COMMANDS and (mine or k in ("tick", "untick", "delete"))])
    return render(request, "web/todo_edit.html", {
        "can_start": bool(todo and mine and todo.shown in states.OPEN),
        "actions": actions, "form_url": "", "field": "action",
        "absence_kinds": [(k, states.ABSENCE_LABELS[k]) for k in A.ABSENCE_KINDS],
        "priorities": states.PRIORITIES, "end_time": end_time, "t": todo,
        "companies": data.with_current(data.companies(user), todo.company if todo else None),
        "clients": data.with_current(data.clients(user), todo.client if todo else None),
        "due_time": hhmm(todo.due_time_min) if todo else "",
        "absence": absence, "plan_end": plan_end, "plan_date": plan_date, "plan_time": plan_time, "duration": duration,
        "done": bool(todo and todo.status == EntryStatus.CLOSED and not absence),
        "next": back if back != reverse("todos") else "",
        "people": people if people.count() > 1 else None,
        "owner_pk": todo.owner_id if todo else int(request.GET["person"]) if request.GET.get("person", "").isdigit() else user.pk,
        "mine": mine,
    })


def hhmm_add(text, minutes):
    """The time of day [minutes] after "HH:MM" (within the day)."""
    hh, mm = text.split(":")
    total = int(hh) * 60 + int(mm) + minutes
    return f"{total // 60 % 24:02d}:{total % 60:02d}"


def _iso_date(text):
    try:
        return date.fromisoformat(text).isoformat() if text else ""
    except ValueError:
        return ""


def _iso_datetime(text):
    """A datetime-local value ("2026-11-15T09:00") from the query string, else empty."""
    try:
        return datetime.fromisoformat(text).strftime("%Y-%m-%dT%H:%M") if text else ""
    except ValueError:
        return ""


def _hhmm(text):
    try:
        return datetime.strptime(text, "%H:%M").strftime("%H:%M") if text else ""
    except ValueError:
        return ""


@login_required
@require_POST
def quick(request, uid):
    """The commands of the Home cards."""
    e = _entry(request, uid, write=True)
    try:
        to = _command(request, e, request.POST.get("action"))
    except ops.OpError as err:
        messages.error(request, str(err))
        return redirect("home")
    if to and "?ask=" in to:
        return redirect(to)
    e.refresh_from_db()
    stopped = request.POST.get("action") in ("stop", "finish", "stop_return")
    if stopped and e.status == EntryStatus.CLOSED and _is_incomplete(e):
        return redirect("entry", uid=e.uid)
    return redirect("home")
