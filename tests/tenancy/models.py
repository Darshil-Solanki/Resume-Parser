"""Test-only tenant model used to exercise TenantQuerySet (installed in test settings only)."""

from django.db import models

from apps.core.models import TenantModel


class Widget(TenantModel):
    name = models.CharField(max_length=50)

    class Meta(TenantModel.Meta):
        app_label = "tenancy"
