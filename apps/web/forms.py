from typing import Any

from django import forms

from apps.accounts.models import Role
from apps.compliance.describe import CATEGORIES as AUDIT_CATEGORIES
from apps.documents.models import LegalBasis
from apps.parsing.filetypes import SUPPORTED_EXTENSIONS

ASSIGNABLE_ROLES = [(r.value, r.label) for r in Role if r != Role.OWNER]


class OrganizationForm(forms.Form):
    name = forms.CharField(max_length=200, widget=forms.TextInput(attrs={"class": "input"}))
    owner_email = forms.EmailField(
        label="Owner's email", widget=forms.EmailInput(attrs={"class": "input"})
    )


class AddMemberForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={"class": "input"}))
    role = forms.ChoiceField(
        choices=ASSIGNABLE_ROLES, widget=forms.Select(attrs={"class": "input"})
    )


class ChangeRoleForm(forms.Form):
    role = forms.ChoiceField(choices=ASSIGNABLE_ROLES)


class AuditFilterForm(forms.Form):
    category = forms.ChoiceField(
        required=False,
        label="What",
        choices=[("", "Everything")] + [(k, label) for k, (label, _) in AUDIT_CATEGORIES.items()],
        widget=forms.Select(attrs={"class": "input"}),
    )
    since = forms.DateField(
        required=False, widget=forms.DateInput(attrs={"class": "input", "type": "date"})
    )
    until = forms.DateField(
        required=False, widget=forms.DateInput(attrs={"class": "input", "type": "date"})
    )


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        kwargs.setdefault(
            "widget",
            MultipleFileInput(
                attrs={
                    "accept": ",".join(SUPPORTED_EXTENSIONS),
                    "multiple": True,
                    "class": "block w-full text-sm",
                }
            ),
        )
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):  # type: ignore[no-untyped-def]
        single = super().clean
        if isinstance(data, list | tuple):
            return [single(d, initial) for d in data]
        return [single(data, initial)]


class UploadForm(forms.Form):
    files = MultipleFileField()  # type: ignore[assignment]
    legal_basis = forms.ChoiceField(
        choices=[("", "Select the lawful basis…"), *LegalBasis.choices],
        widget=forms.Select(attrs={"class": "input"}),
        help_text="You confirm you have this lawful basis to process these candidates' data.",
    )
    attest = forms.BooleanField(
        label="I confirm the lawful basis above applies to every file in this upload."
    )


_INPUT = {"class": "input"}


class CandidateFieldsForm(forms.Form):
    full_name = forms.CharField(
        required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT)
    )
    headline = forms.CharField(required=False, max_length=300, widget=forms.TextInput(attrs=_INPUT))
    current_title = forms.CharField(
        required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT)
    )
    location_city = forms.CharField(
        required=False, max_length=120, label="City", widget=forms.TextInput(attrs=_INPUT)
    )
    location_country = forms.CharField(
        required=False, max_length=120, label="Country", widget=forms.TextInput(attrs=_INPUT)
    )
    summary = forms.CharField(required=False, widget=forms.Textarea(attrs={**_INPUT, "rows": 3}))


class ExperienceForm(forms.Form):
    title = forms.CharField(max_length=200, widget=forms.TextInput(attrs=_INPUT))
    company = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT))
    location = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT))
    start_year = forms.IntegerField(
        required=False, min_value=1950, max_value=2100, widget=forms.NumberInput(attrs=_INPUT)
    )
    start_month = forms.IntegerField(
        required=False, min_value=1, max_value=12, widget=forms.NumberInput(attrs=_INPUT)
    )
    end_year = forms.IntegerField(
        required=False, min_value=1950, max_value=2100, widget=forms.NumberInput(attrs=_INPUT)
    )
    end_month = forms.IntegerField(
        required=False, min_value=1, max_value=12, widget=forms.NumberInput(attrs=_INPUT)
    )
    is_current = forms.BooleanField(required=False)
    description = forms.CharField(
        required=False, widget=forms.Textarea(attrs={**_INPUT, "rows": 3})
    )

    def clean(self):  # type: ignore[no-untyped-def]
        from datetime import date

        data = super().clean() or {}
        s, e = data.get("start_year"), data.get("end_year")
        this_year = date.today().year
        if s and s > this_year:
            self.add_error("start_year", "Start year cannot be in the future.")
        if e and e > this_year:
            self.add_error("end_year", "End year cannot be in the future (tick Current role).")
        if data.get("is_current"):
            data["end_year"] = data["end_month"] = None  # a current role has no end date
        elif s and e and (e, data.get("end_month") or 12) < (s, data.get("start_month") or 1):
            raise forms.ValidationError("End date is before start date.")
        for k in ("company", "location", "description"):
            data[k] = data.get(k) or ""
        return data


class EducationForm(forms.Form):
    institution = forms.CharField(
        required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT)
    )
    degree = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT))
    field = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT))
    start_year = forms.IntegerField(
        required=False, min_value=1950, max_value=2100, widget=forms.NumberInput(attrs=_INPUT)
    )
    end_year = forms.IntegerField(
        required=False, min_value=1950, max_value=2100, widget=forms.NumberInput(attrs=_INPUT)
    )

    def clean(self):  # type: ignore[no-untyped-def]
        from apps.parsing.normalize import degree_level

        data = super().clean() or {}
        s, e = data.get("start_year"), data.get("end_year")
        if s and e and e < s:
            raise forms.ValidationError("End year is before start year.")
        for k in ("institution", "degree", "field"):
            data[k] = data.get(k) or ""
        if not (data["institution"] or data["degree"] or data["field"]):
            raise forms.ValidationError("Enter at least a degree, a field or an institution.")
        data["degree_level"] = degree_level(data["degree"])
        return data


class SkillForm(forms.Form):
    name = forms.CharField(max_length=120, widget=forms.TextInput(attrs=_INPUT))
    years = forms.DecimalField(
        required=False,
        min_value=0,
        max_value=60,
        decimal_places=1,
        widget=forms.NumberInput(attrs={**_INPUT, "step": "0.5"}),
    )
    last_used_year = forms.IntegerField(
        required=False, min_value=1950, max_value=2100, widget=forms.NumberInput(attrs=_INPUT)
    )

    def clean(self):  # type: ignore[no-untyped-def]
        data = super().clean() or {}
        years = data.pop("years", None)
        if "years" in self.data:
            data["months"] = round(float(years) * 12) if years is not None else None
        if "last_used_year" not in self.data:
            data.pop("last_used_year", None)
        return data


class CertificationForm(forms.Form):
    name = forms.CharField(max_length=300, widget=forms.TextInput(attrs=_INPUT))


class JobForm(forms.Form):
    title = forms.CharField(max_length=200, widget=forms.TextInput(attrs=_INPUT))
    description = forms.CharField(widget=forms.Textarea(attrs={**_INPUT, "rows": 12}))
    location = forms.CharField(required=False, max_length=200, widget=forms.TextInput(attrs=_INPUT))
    remote_policy = forms.ChoiceField(
        required=False,
        choices=[("", "—"), ("onsite", "On-site"), ("hybrid", "Hybrid"), ("remote", "Remote")],
        widget=forms.Select(attrs=_INPUT),
    )
    min_years = forms.FloatField(
        required=False, min_value=0, max_value=50, widget=forms.NumberInput(attrs=_INPUT)
    )
    status = forms.ChoiceField(
        required=False,
        choices=[("open", "Open"), ("draft", "Draft"), ("closed", "Closed")],
        initial="open",
        widget=forms.Select(attrs=_INPUT),
        help_text="Draft: still being written. Open: hiring now. Closed: no new match runs.",
    )

    def __init__(self, *args: Any, creating: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if creating:
            # A new job is either being drafted or open; it cannot start out closed.
            status = self.fields["status"]
            assert isinstance(status, forms.ChoiceField)  # noqa: S101  # nosec B101
            status.choices = [("open", "Open"), ("draft", "Draft")]
            status.help_text = "Draft: still being written. Open: hiring now."

    def clean(self):  # type: ignore[no-untyped-def]
        data = super().clean() or {}
        data["status"] = data.get("status") or "open"
        from apps.search.query_parser import PROTECTED

        if PROTECTED.search(data.get("description", "")):
            self.add_error(
                "description",
                "Remove references to protected characteristics "
                "(age, gender, nationality, religion, …).",
            )
        data["location"] = data.get("location") or ""
        data["remote_policy"] = data.get("remote_policy") or ""
        return data


class RequirementForm(forms.Form):
    kind = forms.ChoiceField(
        choices=[
            ("skill", "Skill"),
            ("experience", "Years of experience"),
            ("education", "Education level"),
            ("certification", "Certification"),
            ("keyword", "Keyword"),
        ]
    )
    value = forms.CharField(max_length=200)
    importance = forms.ChoiceField(choices=[("must", "Must have"), ("nice", "Nice to have")])
    min_years = forms.FloatField(required=False, min_value=0, max_value=50)
    weight = forms.FloatField(required=False, min_value=0.1, max_value=5)

    def clean(self):  # type: ignore[no-untyped-def]
        data = super().clean() or {}
        if data.get("kind") == "experience" and data.get("min_years") is None:
            self.add_error("min_years", "A years-of-experience requirement needs a number.")
        if data.get("weight") is None:
            data["weight"] = 2.0 if data.get("importance") == "must" else 1.0
        return data


class MatchRunForm(forms.Form):
    must_have_mode = forms.ChoiceField(
        choices=[
            ("penalize", "Penalize missing must-haves"),
            ("filter", "Only candidates with all must-have skills"),
            ("show_only", "Show gaps, no penalty"),
        ],
        widget=forms.Select(attrs=_INPUT),
    )
    shortlist_size = forms.IntegerField(
        min_value=1, max_value=100, initial=30, widget=forms.NumberInput(attrs=_INPUT)
    )
    use_ai = forms.BooleanField(required=False, initial=True, label="AI ranking")
    stability_check = forms.BooleanField(required=False, label="Stability check (top 10, 2x)")
    w_requirements = forms.FloatField(required=False, min_value=0, max_value=1)
    w_experience = forms.FloatField(required=False, min_value=0, max_value=1)
    w_semantic = forms.FloatField(required=False, min_value=0, max_value=1)
    w_title = forms.FloatField(required=False, min_value=0, max_value=1)


class OrgSettingsForm(forms.Form):
    retention_days = forms.IntegerField(
        min_value=30,
        max_value=1095,
        widget=forms.NumberInput(attrs=_INPUT),
        help_text="Candidate data is deleted this many days after the last activity.",
    )
    default_legal_basis = forms.ChoiceField(
        required=False, choices=[("", "—"), *LegalBasis.choices], widget=forms.Select(attrs=_INPUT)
    )
    privacy_notice_url = forms.URLField(
        required=False, assume_scheme="https", widget=forms.URLInput(attrs=_INPUT)
    )
    llm_enabled = forms.BooleanField(required=False, label="Use the LLM (Gemini)")
    pii_redaction = forms.BooleanField(
        required=False, label="Redact contact details before LLM calls"
    )
    gmail_enabled = forms.BooleanField(
        required=False, label="Allow members to connect Gmail (read-only, one label)"
    )


class MailboxForm(forms.Form):
    name = forms.CharField(max_length=100, initial="Resumes", widget=forms.TextInput(attrs=_INPUT))
    allowed_senders = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={**_INPUT, "rows": 2, "placeholder": "recruiter@yourco.com, one per line"}
        ),
    )
    allowed_domains = forms.CharField(
        required=False, widget=forms.TextInput(attrs={**_INPUT, "placeholder": "yourco.com"})
    )
    daily_limit = forms.IntegerField(
        min_value=1, max_value=2000, initial=200, widget=forms.NumberInput(attrs=_INPUT)
    )
    enabled = forms.BooleanField(required=False)
