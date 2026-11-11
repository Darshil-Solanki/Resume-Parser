"""Generate test documents in memory (no binary fixtures in the repo)."""

import io
import zipfile

import pymupdf

RESUME_TEXT = """Jordan Rivera
jordan.rivera@example.com | +1 415 555 0134 | San Francisco, CA
Summary
Backend engineer with 6 years building Python and Django services on AWS.
Experience
Senior Software Engineer, Acme Corp, Jan 2021 - Present
Built Django REST APIs and Celery pipelines; migrated PostgreSQL to RDS.
Software Engineer, Globex, Jun 2018 - Dec 2020
Developed Python microservices with Docker and Kubernetes.
Education
B.Sc. Computer Science, State University, 2014 - 2018
Skills
Python, Django, PostgreSQL, AWS, Docker, Kubernetes, Celery, Redis"""


def make_pdf(
    text: str = RESUME_TEXT, pages: int = 1, hidden: str = "", password: str = ""
) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(50, 50, 550, 800), text, fontsize=10)
        if hidden:
            page.insert_text((50, 780), hidden, fontsize=8, color=(1, 1, 1))
    kwargs = {}
    if password:
        aes = pymupdf.PDF_ENCRYPT_AES_256  # type: ignore[attr-defined]
        kwargs = {"encryption": aes, "owner_pw": password, "user_pw": password}
    data = doc.tobytes(**kwargs)
    doc.close()
    return data


def make_docx(text: str = RESUME_TEXT, hidden: str = "", table: bool = False) -> bytes:
    import docx

    d = docx.Document()
    for line in text.split("\n"):
        d.add_paragraph(line)
    if hidden:
        run = d.add_paragraph().add_run(hidden)
        run.font.hidden = True
    if table:
        t = d.add_table(rows=1, cols=2)
        t.rows[0].cells[0].text = "Languages"
        t.rows[0].cells[1].text = "Go, Rust"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_rtf(text: str = RESUME_TEXT) -> bytes:
    body = text.replace("\n", "\\par\n")
    return ("{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Helvetica;}}\\f0\\fs20 " + body + "}").encode()


def make_zip_bomb_docx() -> bytes:
    """Valid-looking DOCX container whose payload expands far beyond the limit."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        zf.writestr("word/document.xml", b"\0" * (60 * 1024 * 1024))
    return buf.getvalue()
