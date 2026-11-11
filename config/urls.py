from allauth.account.decorators import secure_admin_login
from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from apps.core import views as core_views
from apps.integrations import views as integration_views
from apps.web.metrics import metrics_view

# Admin sign-in goes through allauth, so rate limits, lockout and TOTP apply there too.
admin.site.login = secure_admin_login(admin.site.login)  # type: ignore[method-assign]

urlpatterns = [
    path("healthz", core_views.healthz, name="healthz"),
    path("readyz", core_views.readyz, name="readyz"),
    path("metrics", metrics_view, name="metrics"),
    path(settings.ADMIN_URL, admin.site.urls),
    path("accounts/", include("allauth.urls")),
    path(
        "integrations/inbound/cloudflare",
        integration_views.cloudflare_inbound,
        name="inbound-cloudflare",
    ),
    path("", include("apps.web.urls")),
]
