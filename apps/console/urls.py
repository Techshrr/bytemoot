from django.urls import path

from . import views_community, views_core

app_name = "console"

urlpatterns = [
    path("", views_core.dashboard, name="dashboard"),
    path("reauth/", views_core.reauth, name="reauth"),
    path("settings/", views_core.settings_view, name="settings"),
    path("security/", views_core.security_view, name="security"),
    path("oauth/", views_core.oauth_view, name="oauth"),
    path("email/", views_core.email_view, name="email"),
    path("users/", views_community.users_list, name="users"),
    path("users/<int:user_id>/", views_community.user_detail, name="user-detail"),
    path("economy/", views_community.economy_view, name="economy"),
    path("nodes/", views_community.nodes_view, name="nodes"),
    path("topics/", views_community.topics_view, name="topics"),
    path("replies/", views_community.replies_view, name="replies"),
    path("reports/", views_community.reports_view, name="reports"),
    path("escrow/", views_community.escrow_view, name="escrow"),
    path("lotteries/", views_community.lotteries_view, name="lotteries"),
    path("media/", views_community.media_view, name="media"),
    path("announcements/", views_community.announcements_view, name="announcements"),
    path("directory/", views_community.directory_view, name="directory"),
    path("audit/", views_core.audit_view, name="audit"),
    path("system/", views_core.system_view, name="system"),
]
