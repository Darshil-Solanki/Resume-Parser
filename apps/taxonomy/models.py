from django.db import models

from apps.core.fields import ListField


class Skill(models.Model):
    """Global (not tenant-scoped) canonical skill."""

    canonical_name = models.CharField(max_length=120, unique=True)
    slug = models.SlugField(max_length=140, unique=True)
    category = models.CharField(max_length=40, db_index=True)
    aliases = ListField()
    esco_uri = models.URLField(blank=True)

    class Meta:
        ordering = ["canonical_name"]

    def __str__(self) -> str:
        return self.canonical_name


class SkillRelation(models.Model):
    """Directed "implies partial knowledge of" edge, e.g. Django -> Python (0.6)."""

    skill = models.ForeignKey(Skill, on_delete=models.CASCADE, related_name="relations")
    related = models.ForeignKey(Skill, on_delete=models.CASCADE, related_name="+")
    weight = models.FloatField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["skill", "related"], name="uniq_skill_relation")
        ]
