# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
"""Master data in the browser: central ones for admins and managers, personal ones for everyone."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from records.models import Client, Company, Entry, Material, Preset, Role, Tag, tag_name

from . import central, data, ops

# the app's palette (Colors.kt PALETTE), 0xRRGGBB
PALETTE = [
    (0x3D7BEA, gettext_lazy("blu")), (0x00A3A3, gettext_lazy("verde acqua")), (0x2E9D4E, gettext_lazy("verde")),
    (0x8BB82D, gettext_lazy("lime")), (0xF2B705, gettext_lazy("giallo")), (0xE8862A, gettext_lazy("arancione")),
    (0xD64545, gettext_lazy("rosso")), (0xC2185B, gettext_lazy("magenta")), (0x8E5CD9, gettext_lazy("viola")),
    (0x5B6BD6, gettext_lazy("indaco")), (0x8D6E63, gettext_lazy("marrone")), (0x78909C, gettext_lazy("grigio")),
]

# kind -> model, wire type, editable fields (wire name, label, input)
KINDS = {
    "aziende": (Company, "company", gettext_lazy("Aziende")),
    "clienti": (Client, "client", gettext_lazy("Clienti")),
    "ruoli": (Role, "role", gettext_lazy("Ruoli")),
    "tag": (Tag, "tag", gettext_lazy("Tag")),
    "preset": (Preset, "preset", gettext_lazy("Scelte rapide")),
    "materiali": (Material, "material", gettext_lazy("Materiali")),
}


def _kind(kind):
    if kind not in KINDS:
        raise Http404
    return KINDS[kind]


@login_required
def index(request, kind="aziende"):
    user = request.user
    model, _type, title = _kind(kind)
    q = data.masters(user, model)
    if model is Client:
        q = q.select_related("company").order_by("company__name", "name")
    elif model is Preset:
        q = q.order_by("text")
    elif model is Tag:
        q = q.order_by("position", "name")
    else:
        q = q.order_by("name")
    return render(request, "web/masters.html", {
        "kind": kind, "kinds": KINDS, "title": title, "items": q, "can_central": user.can_edit_central,
        "can_promote": user.can_edit_central and q.filter(owner=user).exists(),
    })


def _color(p, rec=None):
    """The colour chosen among the app's palette or the one [rec] has (set elsewhere), None for no colour."""
    now = rec.color if rec else None
    if "color" not in p:
        return now
    color = p["color"]
    return int(color) if color and int(color) in {now, *(c for c, _l in PALETTE)} else None


def _fields(request, model, rec=None):
    p = request.POST
    user = request.user
    if model is Company:
        return {"name": p.get("name", "").strip(), "archived": bool(p.get("archived")), "color": _color(p, rec),
                "externalCode": p.get("external_code", "").strip() or None}
    if model is Client:
        company = data.masters(user, Company).filter(uid=data.parse_uid(p.get("company"))).first() if p.get("company") else None
        chosen = {"companyUid": str(company.uid) if company else None}
        if rec and data.parse_uid(p.get("company")) == rec.company_id:
            chosen = {}
        elif company and company.owner_id and (rec.owner_id is None if rec else user.can_edit_central and p.get("central")):
            # everybody gets the client, only its owner the company
            raise ops.OpError(_("«%(n)s» è personale: va resa centrale prima, o insieme") % {"n": company.name})
        return {"name": p.get("name", "").strip(), "archived": bool(p.get("archived")), **chosen,
                "color": _color(p, rec), "externalCode": p.get("external_code", "").strip() or None}
    if model is Role:
        return {"name": p.get("name", "").strip(), "archived": bool(p.get("archived"))}
    if model is Tag:
        return {"name": tag_name(p.get("name", "")), "archived": bool(p.get("archived")), "color": _color(p, rec)}
    if model is Preset:
        return {"text": p.get("text", "").strip()}
    cost = p.get("unit_cost", "").strip()
    return {"name": p.get("name", "").strip(), "archived": bool(p.get("archived")), "unit": p.get("unit", "").strip() or None,
            "unitCostCents": data.parse_cents(cost) if cost else None}


@login_required
def edit(request, kind, uid=None):
    user = request.user
    model, type_, title = _kind(kind)
    rec = get_object_or_404(data.masters(user, model), uid=uid) if uid else None
    if rec is not None and not (rec.owner_id == user.pk or (rec.owner_id is None and user.can_edit_central)):
        raise PermissionDenied
    in_use = False
    if request.method == "POST":
        try:
            if request.POST.get("archive") and rec and hasattr(rec, "archived"):
                ops.put(user, type_, rec.uid, {"archived": True})
                messages.success(request, _("Archiviata."))
                return redirect("masters", kind=kind)
            if request.POST.get("delete") and rec:
                ops.delete(user, type_, rec.uid)
                messages.success(request, _("Eliminato."))
                return redirect("masters", kind=kind)
            fields = _fields(request, model, rec)
            if not (fields.get("name") or fields.get("text")):
                raise ops.OpError(_("il nome è obbligatorio"))
            central = rec is None and bool(request.POST.get("central")) and user.can_edit_central
            if model is Tag:
                _unique_tag(user, rec, fields["name"], central)
            ops.put(user, type_, rec.uid if rec else ops.new_uid(), fields, central=central)
            if model is Tag and rec is not None and rec.name != fields["name"]:
                rename_tag(rec, rec.name, fields["name"])
            messages.success(request, _("Salvato."))
            return redirect("masters", kind=kind)
        except (ops.OpError, ValueError) as err:
            in_use = isinstance(err, ops.InUse)
            messages.error(request, str(err))
    return render(request, "web/master_edit.html", {
        "kind": kind, "title": title, "r": rec, "model": model.__name__, "in_use": in_use and not rec.archived,
        "companies": data.with_current(data.companies(user), rec.company if model is Client and rec else None),
        "can_central": user.can_edit_central and rec is None,
        "palette": PALETTE + ([(rec.color, _("colore attuale"))] if getattr(rec, "color", None) not in (None, *(c for c, _l in PALETTE)) else []),
        "can_promote": rec is not None and rec.owner_id == user.pk and user.can_edit_central,
    })


@login_required
def make_central(request, uid=None):
    """The user's own personal master data made central: what would happen, then a confirmation (issue #70)."""
    user = request.user
    if not user.can_edit_central:
        raise PermissionDenied
    if request.method == "POST":
        done = central.promote(user, uid)
        n = len(done.eligible)
        if n:
            messages.success(request, ngettext("%(n)d voce è diventata centrale.", "%(n)d voci sono diventate centrali.", n) % {"n": n})
        if done.skipped:
            n = len(done.skipped)
            messages.warning(request, ngettext("%(n)d voce è rimasta personale.", "%(n)d voci sono rimaste personali.", n) % {"n": n})
        return redirect("masters_home")
    return render(request, "web/masters_central.html", {"plan": central.plan(user, uid), "uid": uid})


def _unique_tag(user, rec, name, central):
    """No two tags of one name where a user sees them (issue #133)."""
    central = central or (rec is not None and rec.owner_id is None)
    q = Tag.objects.filter(org=user.org, deleted=False, name=name)
    if rec is not None:
        q = q.exclude(uid=rec.uid)
    if not central:
        q = q.filter(Q(owner__isnull=True) | Q(owner=user))
    else:
        q = q.filter(owner__isnull=True)
    if q.exists():
        raise ops.OpError(_("esiste già un tag «%(n)s»") % {"n": name})


def rename_tag(tag, old, new):
    """
    A renamed tag follows on the entries that carry it: a central one on
    every user's, a personal one on its owner's; each written as its owner's
    so the phones pull it.
    """
    q = Entry.objects.filter(org=tag.org, deleted=False).select_related("owner")
    if tag.owner_id:
        q = q.filter(owner_id=tag.owner_id)
    for e in q:
        if old in (e.tags or []):
            tags = []
            for t in e.tags:
                t = new if t == old else t
                if t not in tags:
                    tags.append(t)
            ops.put(e.owner, "entry", e.uid, {"tags": sorted(tags), "updatedUtcMs": ops.engine.now_ms()})
