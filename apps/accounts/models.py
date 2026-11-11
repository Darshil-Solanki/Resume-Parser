import uuid
from typing import Any

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models

from apps.core.models import TimeStampedModel, UUIDModel


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    def _create_user(self, email: str, password: str | None, **extra: Any) -> "User":
        if not email:
            raise ValueError("Email is required")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra: Any) -> "User":
        extra.setdefault("is_staff", False)
        extra.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra: Any) -> "User":
        extra.update(is_staff=True, is_superuser=True)
        return self._create_user(email, password, **extra)


class User(AbstractUser):
    """Email-identified staff user. Candidates are data subjects, never users."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = None  # type: ignore[assignment]
    email = models.EmailField(unique=True)
    # Personal preference: hide names, contact details, schools and employers on candidate
    # pages, search results and rankings until switched off (see "My account").
    blind_mode = models.BooleanField(default=False)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []  # type: ignore[misc]

    objects = UserManager()  # type: ignore[assignment,misc]

    def __str__(self) -> str:
        return self.email


def default_org_settings() -> dict[str, Any]:
    return {
        "retention_days": 180,
        "llm_enabled": True,
        "pii_redaction": True,
        "default_legal_basis": "",
        "privacy_notice_url": "",
        "gmail_enabled": False,
    }


class Organization(UUIDModel, TimeStampedModel):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=80, unique=True)
    settings = models.JSONField(default=default_org_settings)

    def __str__(self) -> str:
        return self.name

    def setting(self, key: str) -> Any:
        return {**default_org_settings(), **(self.settings or {})}.get(key)


class Role(models.TextChoices):
    OWNER = "owner", "Owner"
    ADMIN = "admin", "Admin"
    RECRUITER = "recruiter", "Recruiter"
    HIRING_MANAGER = "hiring_manager", "Hiring manager"
    AUDITOR = "auditor", "Auditor"


# Roles that must enrol TOTP before they can use the app.
MFA_REQUIRED_ROLES = frozenset({Role.OWNER, Role.ADMIN, Role.AUDITOR})


class Membership(UUIDModel, TimeStampedModel):
    """A user's place in their organization. A person belongs to one organization, and each
    organization has exactly one owner (enforced by the database)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    org = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user"], name="uniq_membership_user"),
            models.UniqueConstraint(
                fields=["org"], condition=models.Q(role="owner"), name="uniq_org_owner"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} @ {self.org} ({self.role})"

    @property
    def requires_mfa(self) -> bool:
        return self.role in MFA_REQUIRED_ROLES
