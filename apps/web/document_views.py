from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_http_methods, require_POST

from apps.accounts.permissions import Action
from apps.core.types import OrgRequest
from apps.documents import selectors, services
from apps.documents.models import DocumentState, ExtractedText
from apps.integrations.models import InboundMailbox
from apps.web.decorators import org_required
from apps.web.forms import UploadForm


def _get(request: OrgRequest, document_id: object):  # type: ignore[no-untyped-def]
    doc = selectors.get_document(request.organization, document_id)
    if doc is None:
        raise Http404
    return doc


@org_required(Action.DOCUMENT_UPLOAD)
@require_http_methods(["GET", "POST"])
def upload(request: OrgRequest) -> HttpResponse:
    default_basis = request.organization.setting("default_legal_basis") or ""
    form = UploadForm(
        request.POST or None, request.FILES or None, initial={"legal_basis": default_basis}
    )
    results = []
    status = 200
    if request.method == "POST" and form.is_valid():
        try:
            results = services.ingest_uploads(
                org=request.organization,
                uploads=request.FILES.getlist("files"),
                legal_basis=form.cleaned_data["legal_basis"],
                user=request.user,
                request=request,
            )
        except services.BackpressureError as exc:
            form.add_error(None, str(exc))
            status = 429
        except ValueError as exc:
            form.add_error("files", str(exc))
    template = (
        "web/documents/partials/upload_results.html"
        if request.htmx
        else "web/documents/upload.html"
    )
    return render(
        request,
        template,
        {
            "form": form,
            "results": results,
            "max_files": settings.UPLOAD_MAX_FILES,
            "max_mb": settings.UPLOAD_MAX_BYTES // (1024 * 1024),
            "forward_addresses": [
                mb.address
                for mb in InboundMailbox.objects.for_org(request.organization).filter(enabled=True)
            ],
        },
        status=status,
    )


@org_required(Action.CANDIDATE_VIEW)
def document_list(request: OrgRequest) -> HttpResponse:
    tab = request.GET.get("tab", "")
    docs = selectors.org_documents(request.organization, tab=tab)[:200]
    ctx = {
        "documents": docs,
        "tab": tab,
        "counts": selectors.state_counts(request.organization),
        "polling": any(not d.is_terminal for d in docs),
    }
    template = (
        "web/documents/partials/document_rows.html" if request.htmx else "web/documents/list.html"
    )
    return render(request, template, ctx)


@org_required(Action.CANDIDATE_VIEW)
def document_detail(request: OrgRequest, document_id: str) -> HttpResponse:
    doc = _get(request, document_id)
    text = ExtractedText.objects.for_org(request.organization).filter(document=doc).first()
    return render(
        request,
        "web/documents/detail.html",
        {
            "doc": doc,
            "runs": doc.runs.all(),
            "extracted": text,
            "reprocessable": doc.state
            in {DocumentState.FAILED, DocumentState.READY, DocumentState.NEEDS_REVIEW},
            "download_url": reverse("web:document_download", args=[doc.pk])
            + "?t="
            + services.download_token(doc, request.user),
        },
    )


@org_required(Action.DOCUMENT_DOWNLOAD)
def document_download(request: OrgRequest, document_id: str) -> HttpResponse:
    doc = _get(request, document_id)
    try:
        if services.verify_download_token(request.GET.get("t", ""), request.user) != str(doc.pk):
            raise signing.BadSignature
    except signing.BadSignature:
        return HttpResponse("Download link expired or invalid.", status=403)
    data = services.read_blob(doc)
    services.record_download(doc, request.user, request)
    response = HttpResponse(data, content_type="application/octet-stream")
    response["Content-Disposition"] = content_disposition_header(
        as_attachment=True, filename=doc.original_filename
    )
    response["Cache-Control"] = "no-store"
    return response


@org_required(Action.DOCUMENT_UPLOAD)
@require_POST
def document_reprocess(request: OrgRequest, document_id: str) -> HttpResponse:
    doc = _get(request, document_id)
    try:
        services.reprocess(doc, actor=request.user, request=request)
        messages.success(request, f"Reprocessing {doc.original_filename}.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("web:document_detail", document_id=doc.pk)


@org_required(Action.CANDIDATE_EDIT)
@require_POST
def document_delete(request: OrgRequest, document_id: str) -> HttpResponse:
    doc = _get(request, document_id)
    services.delete_document(doc, actor=request.user, request=request)
    messages.success(request, "Document deleted and its encryption key destroyed.")
    return redirect("web:documents")
