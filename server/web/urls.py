# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Flavio Visentin <flavio-activitytrack@infraconsulting.it>
from django.contrib.auth import views as auth
from django.urls import path
from django.views.generic import RedirectView

from . import agenda, auth as login, mfa, masters, reports, users, views, work

urlpatterns = [
    path("", work.home, name="home"),
    path("attivita/", work.entries, name="entries"),
    path("attivita/nuova/", work.entry_new, name="entry_new"),
    path("attivita/viaggio/", work.travel_new, name="entry_travel"),
    path("attivita/occupato/", work.busy, name="busy"),
    path("attivita/<uuid:uid>/", work.entry, name="entry"),
    path("attivita/<uuid:uid>/comando/", work.quick, name="entry_quick"),
    path("allegati/<uuid:uid>/", work.attachment, name="attachment"),
    path("agenda/", agenda.agenda, name="agenda"),
    path("cestino/", work.bin_page, name="bin"),
    path("dafare/", work.todos, name="todos"),
    path("dafare/nuova/", work.todo_edit, name="todo_new"),
    path("dafare/<uuid:uid>/", work.todo_edit, name="todo_edit"),
    path("anagrafiche/", masters.index, name="masters_home"),
    path("anagrafiche/centrali/", masters.make_central, name="masters_central"),
    path("anagrafiche/centrali/<uuid:uid>/", masters.make_central, name="masters_central_one"),
    path("anagrafiche/<str:kind>/", masters.index, name="masters"),
    path("anagrafiche/<str:kind>/nuova/", masters.edit, name="master_new"),
    path("anagrafiche/<str:kind>/<uuid:uid>/", masters.edit, name="master_edit"),
    path("report/", reports.report, name="report"),
    path("report/dettaglio/", reports.detail, name="report_detail"),
    path("report/csv/", reports.report_csv, name="report_csv"),
    path("report/rendicontazione.<str:fmt>", reports.report_sheet, name="report_sheet"),
    path("report/esporta/<str:mode>.<str:fmt>", reports.export, name="report_export"),
    path("utenti/", users.users, name="users"),
    path("utenti/nuovo/", users.user_edit, name="user_new"),
    path("utenti/<int:pk>/", users.user_edit, name="user_edit"),
    path("utenti/<int:pk>/password/", users.user_password, name="user_password"),
    path("utenti/<int:pk>/verifica/", users.user_mfa_reset, name="user_mfa_reset"),
    path("password/", users.my_password, name="my_password"),
    path("preferenze/", users.preferences, name="preferences"),
    path("login/", login.Login.as_view(), name="login"),
    path("login/codice/", mfa.login_step, name="login_code"),
    path("sicurezza/", mfa.security, name="security"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("dispositivi/", views.phones, name="phones"),
    path("dispositivi/associa/", views.pair_new, name="pair_new"),
    path("dispositivi/associa/<int:pk>/stato/", views.pair_status, name="pair_status"),
    path("dispositivi/<uuid:pk>/revoca/", views.device_revoke, name="device_revoke"),
    path("dispositivi/<uuid:pk>/gestionali/", views.device_holder, name="device_holder"),
    # before 0.9.4 the page was "Telefoni"
    path("telefoni/", RedirectView.as_view(pattern_name="phones", permanent=True)),
]
