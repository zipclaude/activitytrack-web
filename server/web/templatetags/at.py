# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
from django import template
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _

from web import formats, states

register = template.Library()

MODE = {"WORK": _("lavoro"), "TRAVEL": _("viaggio"), "PAUSE": _("pausa"), "ABSENCE": _("assenza")}


@register.simple_tag
def state_pill(entry, state=None):
    """The displayed state of an annotated activity (web/states.py): icon, colour and label."""
    state = state or entry.shown
    icon_name, _label = states.UI[state]
    return format_html(
        '<span class="pill st st-{}">{}{}</span>', state, icon(icon_name),
        states.label(state, entry))


@register.simple_tag
def state_mark(entry, state=None):
    """The round mark of a list row: the state's icon in its colour, titled with its label."""
    state = state or entry.shown
    return format_html(
        '<span class="mark st st-{}" title="{}">{}</span>', state, states.label(state, entry),
        icon(states.UI[state][0]))


@register.filter
def state_label(entry):
    return states.label(entry.shown, entry)


@register.filter
def absence_label(value):
    """Assenza, Ferie, Permesso or Malattia of an absence kind."""
    return states.ABSENCE_LABELS.get(value, states.ABSENCE_LABELS["ABSENCE"])


@register.filter
def priority_label(value):
    return dict(states.PRIORITIES).get(value or 0, value)


@register.filter
def kind(value):
    return MODE.get(value, value)


@register.filter
def eur(cents):
    if cents in (None, ""):
        return ""
    return f"{cents / 100:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


@register.filter
def amount(cents):
    """Cents as typed in a field: 12,50."""
    return "" if cents is None else f"{cents / 100:.2f}".replace(".", ",")


@register.filter
def color(value):
    """#rrggbb of a 0xRRGGBB master-data colour."""
    return f"#{value & 0xFFFFFF:06x}" if isinstance(value, int) else ""


@register.filter
def minutes_hm(m):
    """Minutes from midnight as a time of day, in the user's format."""
    return formats.clock(m)


@register.filter
def hour_label(h):
    """An hour of the agenda's timeline: 09, or 9 AM."""
    if formats.current()[1] == formats.H12:
        return f"{(h + 11) % 12 + 1} {'AM' if h % 24 < 12 else 'PM'}"
    return f"{h:02d}"


@register.filter(expects_localtime=True)
def udate(value, style="date"):
    """A date in the user's format (issue #38): date, day, short, long, month_day, month_day_year."""
    return formats.date(value, style)


@register.filter(expects_localtime=True)
def utime(value):
    """A time in the user's format, 24 or 12 hours (issue #38)."""
    return formats.time(value)


@register.filter(expects_localtime=True)
def udatetime(value, style="date"):
    return f"{formats.date(value, style)} {formats.time(value)}" if value else ""


# dots of a list row; the entry sheet shows every tag (issue #133)
DOTS = 4


def _hex(value):
    return f"#{value & 0xFFFFFF:06x}" if isinstance(value, int) else ""


@register.simple_tag
def tag_dots(tags, colors):
    """Up to four coloured dots and "+N"; a tag without colour (free, or none chosen) is grey."""
    tags = list(tags or [])
    if not tags:
        return ""
    dots = format_html_join("", '<i class="dot" style="--tag: {}"></i>', ((_hex(colors.get(t)) or "var(--tag-none)",) for t in tags[:DOTS]))
    more = format_html('<span class="more">+{}</span>', len(tags) - DOTS) if len(tags) > DOTS else ""
    return format_html('<span class="dots" title="{}">{}{}</span>', " ".join(tags), dots, more)


def _ink(value):
    """Dark or light text on a colour, by its luminance."""
    r, g, b = (value >> 16) & 255, (value >> 8) & 255, value & 255
    return "#1a1c1e" if 0.299 * r + 0.587 * g + 0.114 * b > 150 else "#ffffff"


@register.filter
def ink(value):
    """Text colour readable on a 0xRRGGBB background."""
    return _ink(value) if isinstance(value, int) else "#ffffff"


@register.simple_tag
def tag_chips(tags, colors):
    """Every tag as a coloured chip; free and colourless ones in the neutral chip."""
    out = []
    for t in tags or []:
        c = colors.get(t)
        if isinstance(c, int):
            out.append(format_html('<span class="tag" style="background: {}; color: {}">{}</span>', _hex(c), _ink(c), t))
        else:
            out.append(format_html('<span class="tag none">{}</span>', t))
    return mark_safe(" ".join(out))


@register.simple_tag
def icon(name, label=""):
    """An icon of web/_icons.html (the app's drawables); decorative unless labelled."""
    if label:
        return format_html('<svg class="i" role="img" aria-label="{}"><use href="#i-{}"/></svg>', label, name)
    return format_html('<svg class="i" aria-hidden="true"><use href="#i-{}"/></svg>', name)


@register.simple_tag
def query(params, **changes):
    """The query string of [params] (a QueryDict) with the changes: a value set, an empty one dropped."""
    q = params.copy()
    for key, value in changes.items():
        q.pop(key, None)
        if value != "":
            q[key] = value
    return q.urlencode()


@register.simple_tag(takes_context=True)
def nav_on(context, *names):
    """"on" when the page is one of the named views (namespace:name for apps)."""
    match = getattr(context.get("request"), "resolver_match", None)
    return "on" if match and match.view_name in names else ""


@register.simple_tag(takes_context=True)
def nav_master(context, kind):
    """"on" when the page is a list, a form or the start of the master data of [kind] (the first one is the start)."""
    match = getattr(context.get("request"), "resolver_match", None)
    if match and match.view_name in ("masters_home", "masters", "master_new", "master_edit"):
        return "on" if match.kwargs.get("kind", "aziende") == kind else ""
    return ""


SEGMENT_ICONS = {"WORK": "play", "TRAVEL": "travel", "PAUSE": "pause", "ABSENCE": "dot"}


@register.simple_tag
def segment_mark(s):
    """The round mark of a segment's row: the kind's icon in its colour, as the app's SegmentBadge; dashed when only planned."""
    return format_html(
        '<span class="mark st st-{}{}" title="{}">{}</span>', s.kind, " planned" if s.planned else "",
        states.UI[s.kind][1], icon(SEGMENT_ICONS.get(s.kind, "dot")))


@register.filter
def segment_range(s):
    """"08:05 – 12:15" as the app's segment row: the day first when it is not today, "…" while it is open."""
    start = timezone.localtime(s.start_utc)
    day = "" if start.date() == timezone.localdate() else formats.date(start, "short") + " "
    if s.end_utc is None:
        return f"{day}{formats.time(start)} – …"
    end = timezone.localtime(s.end_utc)
    other = "" if end.date() == start.date() else formats.date(end, "short") + " "
    return f"{day}{formats.time(start)} – {other}{formats.time(end)}"


@register.filter
def segment_duration(s):
    """"3:15" of a closed segment, nothing while it is open."""
    if s.end_utc is None:
        return ""
    minutes = int((s.end_utc - s.start_utc).total_seconds() // 60)
    return f"{minutes // 60}:{minutes % 60:02d}"


@register.filter
def segment_extra(s):
    """The small print under a segment: km, planned or manual, the note (the app's SegmentRow)."""
    parts = []
    km = s.km_declared if s.km_declared is not None else s.km_estimated
    if km is not None:
        parts.append(f"{km:.1f} km")
    if s.planned:
        parts.append(str(_("pianificato")))
    elif s.source == "MANUAL" and s.kind != "ABSENCE":
        parts.append(str(_("manuale")))
    if s.note:
        parts.append(s.note)
    return " · ".join(parts)


ATTACHMENT_ICONS = {"PHOTO": "photo", "AUDIO": "audio", "RECEIPT": "receipt"}


@register.filter
def attachment_icon(kind):
    """The icon of an attachment's kind (photo, voice note, receipt; a file otherwise)."""
    return ATTACHMENT_ICONS.get(kind, "file")


ATTACHMENT_LABELS = {"PHOTO": _("Foto"), "AUDIO": _("Nota vocale"), "RECEIPT": _("Scontrino"), "FILE": _("File")}


@register.filter
def attachment_label(kind):
    return ATTACHMENT_LABELS.get(kind, kind)
