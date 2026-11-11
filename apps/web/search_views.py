from typing import Any
from urllib.parse import parse_qsl, urlencode

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.permissions import Action
from apps.compliance.services import record_event
from apps.core.types import OrgRequest
from apps.search import query_parser
from apps.search.models import SavedSearch
from apps.search.services import hybrid_search
from apps.taxonomy.services import canonicalize, skill_name
from apps.web.decorators import org_required

DEGREE_CHOICES = ["", "high_school", "diploma", "associate", "bachelor", "master", "doctorate"]
CHIP_KEYS = (
    "skills_all",
    "skills_any",
    "min_years",
    "max_years",
    "country",
    "city",
    "degree_level",
    "title",
)


def _skill_ids(raw: str) -> tuple[list[int], list[str]]:
    ids, unknown = [], []
    for part in [p.strip() for p in raw.split(",") if p.strip()]:
        sid = canonicalize(part)
        (ids.append(sid) if sid is not None else unknown.append(part))
    return list(dict.fromkeys(ids)), unknown


def _clean_querystring(raw: str) -> str:
    """Re-encode a saved query string: only known search parameters, no paging."""
    allowed = {"q", "mode", "semantic", "interpret", "needs_review", "rerank", *CHIP_KEYS}
    pairs = [(k, v) for k, v in parse_qsl(raw[:2000]) if k in allowed]
    return urlencode(pairs)


def _float(v: str | None) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


@org_required(Action.CANDIDATE_VIEW)
def search(request: OrgRequest) -> HttpResponse:
    g = request.GET
    q = g.get("q", "").strip()
    warnings: list[str] = []
    parser = ""
    semantic_text = g.get("semantic", q)
    if q and g.get("interpret") == "1":
        interp, parser, warnings = query_parser.interpret(q, org=request.organization)
        f = query_parser.to_filters(interp)
        semantic_text = interp.residual_text or q
        chips: dict[str, Any] = {
            "skills_all": ", ".join(skill_name(s) for s in f["skills_all"]),
            "skills_any": ", ".join(skill_name(s) for s in f["skills_any"]),
            "min_years": f["min_years"] or "",
            "max_years": f["max_years"] or "",
            "country": f["country"],
            "city": f["city"],
            "degree_level": f["degree_level"],
            "title": f["title"],
        }
    else:
        chips = {k: g.get(k, "") for k in CHIP_KEYS}
    all_ids, unknown_all = _skill_ids(str(chips["skills_all"]))
    any_ids, unknown_any = _skill_ids(str(chips["skills_any"]))
    filters = {
        "skills_all": all_ids,
        "skills_any": any_ids,
        "min_years": _float(str(chips["min_years"])),
        "max_years": _float(str(chips["max_years"])),
        "country": chips["country"],
        "city": chips["city"],
        "title": chips["title"],
        "degree_level": chips["degree_level"],
        "needs_review": g.get("needs_review") == "1",
    }
    lo, hi = filters["min_years"], filters["max_years"]
    if lo is not None and hi is not None and lo > hi:
        filters["min_years"], filters["max_years"] = hi, lo
        warnings.append("Minimum years was larger than maximum years")
    if unknown_all or unknown_any:
        warnings.append(
            "Not in the skills taxonomy (searched as text instead): "
            + ", ".join(unknown_all + unknown_any)
        )
        q = " ".join([q, *unknown_all, *unknown_any]).strip()
    mode = (
        g.get("mode", "hybrid") if g.get("mode") in {"hybrid", "keyword", "semantic"} else "hybrid"
    )
    try:
        page = max(int(g.get("page", 1)), 1)
    except ValueError:
        page = 1
    rerank = settings.SEARCH_RERANK_ENABLED and g.get("rerank") == "1"
    result = hybrid_search(
        request.organization,
        q=q,
        semantic_text=semantic_text,
        filters=filters,
        mode=mode,
        page=page,
        rerank=rerank,
    )
    if q or any(v for k, v in filters.items() if k != "needs_review"):
        record_event(
            org=request.organization,
            actor=request.user,
            action="search.performed",
            request=request,
            metadata={"q": q[:200], "mode": mode, "results": result.total},
        )
    ctx = {
        "q": g.get("q", ""),
        "semantic_text": semantic_text,
        "chips": chips,
        "parser": parser,
        "warnings": warnings,
        "result": result,
        "mode": mode,
        "page": page,
        "has_next": result.total > page * 20,
        "degree_choices": DEGREE_CHOICES,
        "needs_review": g.get("needs_review") == "1",
        "saved": SavedSearch.objects.for_org(request.organization).filter(user=request.user),
        "querystring": _clean_querystring(g.urlencode()),
        "rerank": rerank,
        "rerank_available": settings.SEARCH_RERANK_ENABLED,
    }
    template = (
        "web/search/partials/results.html"
        if request.htmx and request.htmx.target == "search-results"
        else "web/search/search.html"
    )
    return render(request, template, ctx)


@org_required(Action.CANDIDATE_VIEW)
@require_POST
def save_search(request: OrgRequest) -> HttpResponse:
    name = request.POST.get("name", "").strip()[:120] or "Saved search"
    params = dict(parse_qsl(_clean_querystring(request.POST.get("querystring", ""))))
    q = params.pop("q", "")[:500]
    SavedSearch.all_objects.create(
        org=request.organization,
        user=request.user,
        name=name,
        query_text=q,  # free text
        filters=params,  # mode, filter chips and options as structured data
    )
    messages.success(request, f"Saved “{name}”.")
    return redirect(f"{reverse('web:search')}?{urlencode({'q': q, **params} if q else params)}")


@org_required(Action.CANDIDATE_VIEW)
@require_POST
def delete_saved_search(request: OrgRequest, search_id: str) -> HttpResponse:
    get_object_or_404(
        SavedSearch.objects.for_org(request.organization), pk=search_id, user=request.user
    ).delete()
    return redirect("web:search")
