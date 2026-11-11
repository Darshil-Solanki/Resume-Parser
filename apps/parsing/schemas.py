"""Structured resume extraction schema, shared by the LLM and rule parsers.

Kept deliberately simple (strings, lists, optionals) so it maps onto Gemini's
``response_schema`` subset. Protected attributes (age, gender, nationality, religion, marital
status, photo) are intentionally absent: we never extract them.
"""

from pydantic import BaseModel, Field


class Contact(BaseModel):
    name: str | None = None
    emails: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    city: str | None = None
    country: str | None = None
    links: list[str] = Field(default_factory=list)


class ExperienceItem(BaseModel):
    title: str
    company: str | None = None
    location: str | None = None
    start: str | None = Field(None, description="As written, e.g. 'Jan 2021' or '2019'")
    end: str | None = Field(None, description="As written, or 'Present'")
    bullets: list[str] = Field(default_factory=list)
    evidence: str = Field("", description="Verbatim quote from the resume for this role")


class EducationItem(BaseModel):
    institution: str | None = None
    degree: str | None = None
    field_of_study: str | None = None
    start: str | None = None
    end: str | None = None
    evidence: str = ""


class SkillItem(BaseModel):
    name: str
    evidence: str = Field("", description="Verbatim quote where the skill appears")


class ResumeExtraction(BaseModel):
    contact: Contact = Field(default_factory=Contact)
    headline: str | None = None
    summary: str | None = None
    experiences: list[ExperienceItem] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    skills: list[SkillItem] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
