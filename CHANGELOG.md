# Changelog

Changes in behaviour, compatibility and features of ActivityTrack Web. Bug
fixes are not listed one by one (see `git log` and the issues), except
security fixes, each under "Security" with its reference.

## 1.0.0 (in pre-release)

Pre-releases so far: 1.0.0-alfa-1, 1.0.0-alfa-2, 1.0.0-beta-1, 1.0.0-beta-2, 1.0.0-beta-3, 1.0.0-rc-1, 1.0.0-rc-2, 1.0.0-rc-3. The list is cumulative until the
release. The activity model of 1.0 is the app's `docs/ACTIVITY-MODEL.md`; the breaks
with 0.9 are in its `CHANGELOG.md`.

### Compatibility

- Sync wire schema 4 (3 in alfa-1, alfa-2 and beta-1), with the compatibility window
  reset: the server speaks schema 4 only, and apps and PC interfaces of 0.9 or of a 1.0
  pre-release up to beta-1 get `426 upgrade_required` ("Aggiorna l'app per
  sincronizzare"); a newer app gets `server_too_old` from a beta-1 server. `sync/head`
  and the mirrored packages still answer them, so they learn of the new version. The
  server and every device must be updated together.
- After its own migration each device's first sync is a full realignment. Where the
  device and the server migrated a to-do differently, the phone's version wins, unless a
  server-signed policy is in force on it (then the server's does); a PC interface never
  wins. Local changes not yet synced are pushed (the app's `docs/ACTIVITY-MODEL.md` §6).
- The data migrations `records` 0007–0010 are one-way: `migrate` refuses to go back to
  0.9. The way back is the backup taken before the upgrade (`docs/INSTALL.md`).
- The to-do stops being a record: wire types `todo` and `absence` are gone (an older
  app pushing them gets `unknown_type`); `entry` drops `todoUid` and gains `kind`,
  `deletedUtcMs`, `closedUtcMs`, `externalKey`, `dueDate`, `dueTimeMin`, `planDate`,
  `planStartMin`, `durationMin`, `priority`, `absenceKind` and (schema 4)
  `completedUtcMs`; its `status` is `TODO`,
  `RUNNING` or `CLOSED` (was ACTIVE, SUSPENDED, TO_COMPLETE, CLOSED); `segment` gains
  `planned` and the kind `ABSENCE`; `attachment` gains (schema 4) `description`
  (`docs/SYNC.md` §1.1, §12.1).
- A declared completion is refused on an activity that is not `CLOSED`, and a change
  leaving `CLOSED` must clear it: `invalid` / `completed_not_closed`.
- The migration `records` 0011 adds `Entry.completed_utc` and `Attachment.description`.
- Database: the tables of `Todo`, `Absence` and `TodoAssignment` are gone; who
  assigned a to-do is kept by `ActivityAssignment`, only while the activity is `TODO`.
  Code reading the database directly must follow.
- Priority: the scale is reversed, 0 none, 1 low … 5 emergency; the old P1…P5 (1 the
  highest) are converted once by the migration.
- `externalKey` is unique with the company for each owner; a clash is refused as
  `invalid` / `duplicate`, a blank key is no key.
- Policy: `entries.source = "todosOnly"` becomes `"plannedOnly"`; the editor reads the
  old value as an alias. The features `todos`, `ignoreTodos`, `deleteTodos` keep their
  keys and now apply to `TODO` activities.
- Policy: the catalog is the app's 1.0 one. The setting `roundStoredTimes` is new (a
  phone older than 1.0.0 refuses a policy with it: the editor warns). The swipes
  `SUSPEND` and `STOP_OR_SUSPEND` of `gestureEntryToStart` and `gestureEntryToEnd` are
  gone, as in the app, whose parser refuses them: a migration turns them into `STOP`
  in the stored policies (what the app makes of its own old setting) and gives those
  policies a new revision. A stored value the catalog no longer allows is shown by the
  editor with its error, and is not saved again.
- CSV export of the reports: absences are rows of their own (status `ABSENCE`), with
  the new column `absence_min`; the earlier columns keep their positions.

### Features

- To-dos are activities with status `TODO`: plan (day, start, duration), due date and
  time, priority 0–5 with labels, external key; their segments are the plan (planned
  segments, drawn dashed, never counted), deleted when the activity starts or is ticked
  off.
- Absences are activities of kind `ABSENCE` with a kind (Assenza, Ferie, Permesso,
  Malattia), an optional company, and from–to days with optional times: one segment a
  day, over the working hours (lunch breaks cut out, days off skipped) or at the times
  given; one day with times is taken as chosen, also outside the working hours.
- The bin: an activity deleted from the web or a device is restorable; permanent delete
  only from the bin page.
- Displayed states of the activity model (Da fare, Pianificata, In ritardo, Lavoro,
  Viaggio, Pausa, Sospesa, Fatta, Incompleta, Assenza, Eliminata) with one icon and
  colour each, on every page.
- The activity page offers the commands the state allows: start, switch, resume, stop,
  reopen (with confirmation), tick and untick; the travel-from-work question; and the
  stop with a return trip (start the return, stop, or stop and add the return as long as
  the outbound travel).
- An activity made of travel only can be declared complete ("Completa", undone by
  "Annulla completamento"); reopening it clears the completion (app issue #189).
- The activity page shows the description of photos, voice notes and files typed on the
  phone (app issue #185).
- Agenda and reports: plans drawn dashed and left out of the totals; absences drawn by
  kind and counted apart from work, travel and pause, by kind (an absence without a
  company counts under any company filter).
- The pages, the messages and the emails come in German and Spanish too, as in the app,
  the library and the PC interfaces (`locale/de`, `locale/es`; the language is the
  browser's, or the one chosen in Preferences). The policy editor takes the field
  labels in the four languages.
- The language of a page is the policy's `ui.language` (the Preferences buttons are then
  disabled), else the one chosen in Preferences, else the browser's, else English (a `ui.language` that is not one of the four forces English, with a note on
  the Preferences page; the policy editor refuses to save one): a
  browser language the server does not have gets English, not Italian, as in the app.
- Reports: the summary and the activity detail are two tables (two entries of the menu) whose columns sort
  (click the head, both ways, kept in the URL) and can be chosen (kept with the user, per report and row mode, with the last sort; migration `accounts` 0011), with the same
  filters. The detail has a row for each activity and day with date, time, person, company, client, activity,
  place, tags, work, travel, km, expenses, attachments and state. Each can be exported as shown, with its filters,
  sort and columns, in CSV (semicolon, byte order mark), XML or JSON, within the policy's `export` rules (the
  feature, `export.formats`, `behaviours.exportMaxDays`; the old CSV of the entries obeys them too and now
  starts with the byte order mark like the others, same columns), and printed
  (a print stylesheet; Print / PDF uses the browser's). The detail switches between a row for each activity
  and day and a row for each segment (work, travel, pause, absence: its own times, recorded minutes and km, not
  rounded, on the day it starts), each mode with its own columns, sort, exports and print (`?rows=`).
- Attività: ordered by date (by day, as before), start time of day, company, client, duration, state or
  person, both ways, in the URL; the cards (here and on the Home) show an icon for each type of attachment
  (photo, voice note, receipt, file) and, when there is travel, its time and km.
- The agenda adds an absence or an activity already done (when the policy leaves the
  times editable), besides a to-do.
- Anagrafiche: "Rendi centrali le mie" (administrators and managers, their own personal records) shows what
  would become central and what stays personal and why, then asks to confirm. The record keeps its uid and
  changes owner in place, so the sync needs no change: the phones pull it again as central. Left alone: a record
  whose name or code a central one already has, and one that points at a personal record not promoted with it.

- Container image (amd64, arm64) and compose files for Docker and Podman, with SQLite or a PostgreSQL of their own
  (docs/CONTAINER.md). Any key of `settings.ini` can come from the environment, `ATWEB_<SECTION>_<KEY>`, or from a file with
  `_FILE`; new keys `[server] trusted_proxies` (a proxy on another machine) and `serve_static`.

- Reports: the timesheet of a period ("Rendicontazione") as ODS, XLSX or CSV, a row for each activity and day in fixed
  columns, with formulas and the total; one sheet for each person. "Mese scorso" and "Questo mese" set the period.

### Behaviour

- Names as in the app: the Home's group and filter entry "Dettagli mancanti" are "Incompleta" (the state's
  name), the priority "Urgente" is "Urgenza", and the translations of the states and groups follow the app's
  (Late, Working, Travelling, Paused, Without a date, State, Kind…).
- A trip started from the web is never anonymous: the Home's Viaggio opens a form that asks for the person,
  the company and the client, all three required (a client goes with its own company; a linked to-do brings
  its company and client; the description is optional), checked on the server against
  the policy (the `travel` feature, `entries.source` plannedOnly, locked times). For somebody else of the
  team only a trip already made is recorded, since a running one would suspend what they have open.
- An activity, its to-do and its absence have one lifecycle: TODO → RUNNING → CLOSED,
  an absence always CLOSED; there is no "Sospendi" button (an activity is suspended only
  when another one starts and concurrent activities are not allowed).
- Without concurrent activities, reopening, resuming and going back to work or travel
  suspend the user's other running activities, as a start does.
- The pages run only the commands the activity's state allows: a stale page or a forged
  request gets "azione non consentita in questo stato".
- Assigning a to-do moves it and its children (planned segments, references…) to the
  new owner; the old owner's devices drop them. Assigning to someone who already has the
  same external key with that company is refused with a message.
- The server refuses records that break the activity model (issue #55): a changed
  `kind`, an absence not `CLOSED`, `ABSENCE` segments outside absences (or other kinds
  inside them), planned segments on an activity that is not `TODO`, more than one open
  segment, a `mode` that is not the open segment's kind, an open segment in a `CLOSED`
  activity, a real segment in a `TODO` one. The push answers `invalid` with the rule as
  `detail` (`kind_changed`, `absence_not_closed`, `segment_kind`, `planned_not_todo`,
  `open_segments`, `closed_open_segment`, `todo_real_segments`, `mode_mismatch`;
  `docs/SYNC.md` §1.1). A push is one transaction and the rules across an activity and
  its segments are judged on what the whole push leaves; data stored before is not
  refused for an old violation. The web's commands follow the same rules.
- Master data in use (by activities, to-dos, other master data) cannot be deleted, from the web or a device: the
  pages offer to archive it. The migration `records` 0012 brings back, archived, what was deleted while in use:
  those deletions stopped the sync of the devices.
- Sync: two devices at work on the same activity are put together (a closing wins, the activity is to check)
  instead of being refused; a device whose cursor is ahead of the server (restored from a backup) is told so.

Various bug fixes.

Earlier versions: see the release notes of each tag.
