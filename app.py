"""Local PaperPulse website. Run with python3 app.py."""

import csv
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

from workflow import GRADES, PROMPTS, InputError, ModelError, analyze, configured_models, is_link, parse_paper

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "paperpulse.sqlite3"
TOKEN = secrets.token_urlsafe(32)
STYLE = (ROOT / "style.css").read_bytes()
NAV = {
    "/": "Workspace", "/matrix": "Literature matrix", "/audit": "Citation audit",
    "/flagged": "Flagged claims", "/history": "Run history", "/prompts": "Prompt library",
}


def esc(value):
    return escape(str(value if value is not None else ""), quote=True)


@contextmanager
def database():
    conn = sqlite3.connect(str(DB_PATH))
    try:
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY, data TEXT NOT NULL
            )""")
            yield conn
    finally:
        conn.close()


def runs():
    with database() as conn:
        return [(key, json.loads(data)) for key, data in conn.execute("SELECT id, data FROM runs ORDER BY id DESC")]


def save_run(data):
    with database() as conn:
        return conn.execute("INSERT INTO runs(data) VALUES (?)", (json.dumps(data),)).lastrowid


def review(run_id, section, index, grade, note, source):
    if section not in {"claims", "references"} or index < 0:
        raise InputError("Invalid review row.")
    if grade not in ("",) + GRADES or len(note) > 4000 or len(source) > 1000:
        raise InputError("Choose a review result and enter a note of up to 4,000 characters.")
    with database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        found = conn.execute("SELECT data FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not found:
            raise InputError("The selected run no longer exists.")
        data = json.loads(found[0])
        if index >= len(data[section]):
            raise InputError("The selected row no longer exists.")
        row = data[section][index]
        if section == "claims" and grade == "Correct" and not row["match"]:
            raise InputError("A verified claim needs a quote on the cited page.")
        if section == "references":
            if source and not is_link(source):
                raise InputError("Enter a valid HTTP or HTTPS verification link.")
            if grade == "Correct" and not source:
                raise InputError("Add the verification link before approving the reference.")
            row["review_source"] = source
        row.update(grade=grade, note=note)
        conn.execute("UPDATE runs SET data=? WHERE id=?", (json.dumps(data), run_id))


def hidden(**fields):
    return "".join(f'<input type="hidden" name="{esc(key)}" value="{esc(value)}">' for key, value in fields.items())


def form(action, content, **fields):
    return f'<form method="post" action="{esc(action)}">{hidden(token=TOKEN, **fields)}{content}</form>'


def button(label, class_name="secondary"):
    return f'<button class="{class_name}">{esc(label)}</button>'


def link(url, label, class_name=""):
    return f'<a class="{class_name}" href="{esc(url)}">{esc(label)}</a>'


def panel(title, body):
    return f'<section class="panel"><div class="panel-head"><h2>{esc(title)}</h2></div>{body}</section>'


def shell(path, body, error=""):
    nav = "".join(link(url, label, "nav-link active" if url == path else "nav-link") for url, label in NAV.items())
    label = NAV.get(path, "Workspace")
    demo = form("/analyze", button("Run sample"), mode="demo")
    notice = f'<p class="alert" role="alert">{esc(error)}</p>' if error else ""
    return f'''<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(label)} · PaperPulse</title><link rel="stylesheet" href="/style.css"></head>
<body><div class="app"><aside class="sidebar">
<div class="brand"><span class="logo">∿</span><div>PaperPulse<small>Research workspace</small></div></div>
<nav aria-label="Workspace">{nav}</nav></aside><main>
<header class="top"><span>{esc(label)}</span>{demo}</header>
<div class="content">{notice}{body}</div></main></div></body></html>'''


def review_fields(run_id, section, index, row):
    options = ['<option value="">Pending review</option>']
    for grade in GRADES:
        selected = " selected" if grade == row["grade"] else ""
        disabled = " disabled" if section == "claims" and grade == "Correct" and not row["match"] else ""
        options.append(f"<option{selected}{disabled}>{grade}</option>")
    fields = f'<label>Review result<select name="grade">{"".join(options)}</select></label>'
    fields += f'<label>Reason<input name="note" value="{esc(row["note"])}" maxlength="4000"></label>'
    if section == "references":
        fields += f'<label>Verification link<input type="url" name="source" value="{esc(row["review_source"])}" maxlength="1000" placeholder="https://…"></label>'
    return form("/review", f'<div class="review-fields">{fields}</div><div class="save">{button("Save review")}</div>',
                run_id=run_id, section=section, index=index)


def badge(match):
    return '<span class="badge good">Quote found</span>' if match else '<span class="badge bad">Flagged</span>'


def claim_card(run_id, index, row):
    proof = f'<blockquote>“{esc(row["quote"])}” <span>{esc(row["page"])}</span></blockquote>' if row["quote"] else ""
    return f'''<article class="review"><div class="review-head"><span class="type">{esc(row["kind"])}</span>{badge(row["match"])}</div>
<h3>{esc(row["claim"])}</h3>{proof}<p class="hint">{esc(row["reason"])}</p>
{review_fields(run_id, "claims", index, row)}</article>'''


def workspace(items, selection=None, draft=None):
    current = next((item for item in items if str(item[0]) == selection), None) if selection else (items[0] if items else None)
    if draft is None:
        paper = current[1]["paper"] if current else {"title": "", "source": "", "pages": []}
        raw = "\n\n".join(f'[Page {part["page"]}]\n{part["text"]}' for part in paper["pages"])
        draft = {**paper, "text": raw}
    models = configured_models()
    choices = "".join(f'<option value="{mode}">{mode.title()} · {esc(name)}</option>' for mode, name in models.items())
    model_fields = (
        f'<label>Model<select name="mode">{choices}</select></label>{button("Analyze paper →", "primary")}'
        if choices else '<p class="hint">Configure a live model in .env to analyze your own paper, or run the sample.</p>'
    )
    fields = f'''<fieldset>
<label>Paper title<input name="title" required maxlength="300" value="{esc(draft["title"])}" placeholder="Enter the paper title"></label>
<label>Publisher link <span class="optional">Optional</span><input type="url" name="source" maxlength="1000" value="{esc(draft["source"])}" placeholder="https://doi.org/…"></label>
<label>Paper text<textarea name="text" required maxlength="180000" rows="12" placeholder="[Page 1]&#10;Paste text from page 1…">{esc(draft["text"])}</textarea></label>
<p class="hint">Start each page with a marker such as [Page 1]. Include the reference pages for the citation audit.</p>
{model_fields}</fieldset>'''
    if current:
        run_id, data = current
        cards = "".join(claim_card(run_id, i, row) for i, row in enumerate(data["claims"]))
        evidence = f'<h3>{esc(data["paper"]["title"])}</h3><p class="hint">{esc(data["model"])} · {len(data["claims"])} claims · {len(data["references"])} references</p>'
        evidence += cards or '<p class="empty">No claims were extracted from these pages.</p>'
        evidence += link(f"/audit?run={run_id}", "Open this run’s citation audit →")
    else:
        evidence = '<div class="empty workspace-empty"><h3>No paper analyzed yet</h3><p>Run the synthetic sample to try quote checks and human review.</p></div>'
    hero = '<div class="hero"><div class="hero-content"><span class="eyebrow">LITERATURE REVIEW</span><h1>Evidence for every claim.</h1><p>Summarize a paper, check the quoted lines, and review what they support.</p></div><div class="hero-art" aria-hidden="true"><span></span><span></span><span></span></div></div>'
    return hero + '<div class="workspace-grid">' + panel("Paper input", form("/analyze", fields)) + panel("Evidence review", evidence) + "</div>"


def table(columns, rows, empty):
    if not rows:
        return f'<p class="empty">{esc(empty)}</p>'
    headers = "".join(f"<th>{esc(column)}</th>" for column in columns)
    records = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-scroll"><table><thead><tr>{headers}</tr></thead><tbody>{records}</tbody></table></div>'


def claim_rows(path, items):
    for run_id, run in items:
        for row in run["claims"]:
            in_matrix = row["match"] and row["grade"] == "Correct"
            flagged = not row["match"] or row["grade"] in GRADES[1:]
            if (path == "/matrix" and in_matrix) or (path == "/flagged" and flagged):
                yield run_id, run, row


def summary(path, items):
    rows = [
        (link(f"/?run={run_id}", run["paper"]["title"]) + f"<small>{esc(run['model'])} · Run {run_id}</small>",
         esc(row["claim"]) + f"<small>{esc(row['kind'])}</small>",
         esc(row["quote"]) + f"<small>{esc(row['page'])}</small>",
         badge(row["match"]) + f"<small>{esc(row['grade'] or 'Pending review')}</small>"
         + f"<small>{esc(row['reason'])}</small><small>{esc(row['note'])}</small>")
        for run_id, run, row in claim_rows(path, items)
    ]
    export = link("/export" + path, "Export CSV", "secondary export") if rows else ""
    return panel(NAV[path], export + table(("Paper", "Claim", "Quote", "Review"), rows, "No claims in this view yet."))


def reference_rows(items, selected=None):
    for run_id, run in items:
        if not selected or str(run_id) == selected:
            for index, row in enumerate(run["references"]):
                yield run_id, run, index, row


def audit(items, selected):
    rows = []
    for run_id, run, index, row in reference_rows(items, selected):
        scholar = "https://scholar.google.com/scholar?" + urlencode({"q": row["title"] + " " + row["authors"]})
        doi = re.sub(r"^(https?://doi\.org/|doi:\s*)", "", row["doi"] or "", flags=re.I)
        doi_link = link("https://doi.org/" + quote_plus(doi, safe="/"), "Open DOI ↗") if re.fullmatch(r"10\.\d{4,9}/.+", doi) else ""
        ref_links = "" if run["mode"] == "demo" else f'<div class="links">{link(scholar, "Find in Scholar ↗")}{doi_link}</div>'
        rows.append((esc(row["title"]) + f'<small>{esc(row["authors"])}</small>' + ref_links,
                     link(f"/?run={run_id}", run["paper"]["title"]) + f'<small>{esc(run["model"])}</small>',
                     review_fields(run_id, "references", index, row)))
    export = link("/export/audit" + (f"?run={selected}" if selected and selected.isdigit() else ""), "Export CSV", "secondary export") if rows else ""
    return panel("Citation audit", export + table(("Cited work", "Source paper", "Review"), rows, "Include a reference-list page to extract references."))


def history(items):
    rows = [(link(f"/?run={key}", run["paper"]["title"]), esc(run["model"]), str(run["milliseconds"]),
             str(len(run["claims"])), str(sum(row["match"] for row in run["claims"])),
             str(sum(row["grade"] == "Correct" for row in run["claims"]))) for key, run in items]
    return panel("Run history", table(("Paper", "Model", "Time (ms)", "Claims", "Quote matches", "Approved"), rows, "No runs yet."))


def prompt_library():
    entries = "".join(f'<details class="prompt"><summary>{esc(p["name"])} · v{esc(p["version"])}</summary><pre>{esc(p["instruction"])}</pre></details>' for p in PROMPTS)
    return panel("Prompt library", entries + '<p class="hint">The citation audit is reviewed against an independent publisher or scholarly source.</p>')


def csv_text(path, items, selected=None):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    def row(values):
        writer.writerow(["'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value for value in values])
    if path == "/audit":
        row(("Run", "Paper", "Model", "Reference", "Authors", "DOI", "Grade", "Verified source", "Note"))
        for key, run, _, ref in reference_rows(items, selected):
            row((key, run["paper"]["title"], run["model"], ref["title"], ref["authors"], ref["doi"], ref["grade"], ref["review_source"], ref["note"]))
    else:
        row(("Run", "Paper", "Source", "Model", "Kind", "Claim", "Quote", "Page", "Evidence check", "Grade", "Note"))
        for key, run, claim in claim_rows(path, items):
            row((key, run["paper"]["title"], run["paper"]["source"], run["model"], claim["kind"], claim["claim"], claim["quote"], claim["page"], claim["reason"], claim["grade"], claim["note"]))
    return buffer.getvalue().encode("utf-8-sig")


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, body=b"", mime="text/html; charset=utf-8", **headers):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def allowed_host(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in {f"localhost:{port}", f"127.0.0.1:{port}"}

    def do_GET(self):
        if not self.allowed_host():
            return self.respond(400, "Use the local address shown in the terminal.")
        url = urlsplit(self.path)
        path = url.path
        selected = parse_qs(url.query).get("run", [None])[0]
        if path == "/style.css":
            return self.respond(200, STYLE, "text/css; charset=utf-8")
        items = runs()
        if path.startswith("/export/") and path[7:] in {"/matrix", "/flagged", "/audit"}:
            target = path[7:]
            return self.respond(200, csv_text(target, items, selected), "text/csv; charset=utf-8",
                                **{"Content-Disposition": f'attachment; filename="paperpulse-{target[1:]}.csv"'})
        if path == "/":
            body = workspace(items, selected)
        elif path in {"/matrix", "/flagged"}:
            body = summary(path, items)
        elif path == "/audit":
            body = audit(items, selected)
        elif path == "/history":
            body = history(items)
        elif path == "/prompts":
            body = prompt_library()
        else:
            return self.respond(404, "Page not found.")
        self.respond(200, shell(path, body))

    def do_POST(self):
        if not self.allowed_host():
            return self.respond(400, "Use the local address shown in the terminal.")
        draft = None
        path = "/"
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 2_000_000:
                raise InputError("Invalid form size.")
            fields = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True, max_num_fields=15)
            def field(name):
                return fields.get(name, [""])[0]
            if not hmac.compare_digest(field("token").encode(), TOKEN.encode()):
                return self.respond(403, "Reload PaperPulse and try again.")
            if self.path == "/analyze":
                mode = field("mode")
                draft = {key: field(key).strip() for key in ("title", "source", "text")}
                paper = parse_paper(draft["title"], draft["source"], draft["text"]) if mode != "demo" else None
                target = f"/?run={save_run(analyze(paper, mode))}"
            elif self.path == "/review":
                run_id = int(field("run_id"))
                section = field("section")
                path = "/audit" if section == "references" else "/"
                review(run_id, section, int(field("index")), field("grade"), field("note").strip(), field("source").strip())
                target = f"{path}?run={run_id}"
            else:
                return self.respond(404, "Page not found.")
            self.respond(303, Location=target)
        except (ValueError, UnicodeError) as error:
            items = runs()
            body = audit(items, None) if path == "/audit" else workspace(items, draft=draft)
            message = str(error) if isinstance(error, (InputError, ModelError)) else "Could not read the submitted form."
            self.respond(400, shell(path, body, message))


def load_env():
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and re.fullmatch(r"LLM_(API_KEY|BASE_URL|FAST_MODEL|REASONING_MODEL)", key):
                os.environ.setdefault(key, value.strip().strip('"').strip("'"))


if __name__ == "__main__":
    load_env()
    port = int(os.environ.get("PAPERPULSE_PORT", "8765"))
    ThreadingHTTPServer.allow_reuse_address = True
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with server:
        print(f"Open http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
