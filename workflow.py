"""Paper extraction, output validation and evidence checking."""

import json
import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent
PROMPTS = json.loads((ROOT / "prompts.json").read_text(encoding="utf-8"))
SAMPLE = json.loads((ROOT / "sample.json").read_text(encoding="utf-8"))
GRADES = ("Correct", "Partly correct", "Wrong", "Unverifiable")


class InputError(ValueError):
    pass


class ModelError(ValueError):
    pass


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def normalize(value):
    return " ".join(unicodedata.normalize("NFC", value).split())


def is_link(value):
    try:
        url = urlsplit(value)
        return url.scheme in {"https", "http"} and bool(url.hostname) and not url.username
    except ValueError:
        return False


def parse_paper(title, source, raw):
    if not title.strip() or len(title) > 300:
        raise InputError("Enter a paper title of up to 300 characters.")
    if len(source) > 1000 or (source and not is_link(source)):
        raise InputError("Enter a valid HTTP or HTTPS source link.")
    if not raw.strip() or len(raw) > 180_000:
        raise InputError("Enter up to 180,000 characters of paper text.")
    chunks = re.split(r"(?m)^\[Page ([^\]\r\n]+)\][ \t]*\r?$", raw.strip())
    if len(chunks) == 1:
        return {"title": title.strip(), "source": source, "pages": [{"page": "1", "text": raw.strip()}]}
    if chunks[0].strip():
        raise InputError("Place the first [Page 1] marker above the paper text.")
    pages = [{"page": normalize(chunks[i]), "text": chunks[i + 1].strip()} for i in range(1, len(chunks), 2)]
    labels = {row["page"] for row in pages}
    if len(pages) > 150 or any(not row["page"] or len(row["page"]) > 80 or not row["text"] for row in pages):
        raise InputError("Supply up to 150 labeled, nonempty pages. Page labels may contain up to 80 characters.")
    if len(labels) != len(pages):
        raise InputError("Each page label must be unique.")
    return {"title": title.strip(), "source": source, "pages": pages}


def quote_result(claim, pages):
    if not claim["quote"]:
        return False, "No supporting quote supplied."
    page = next((row for row in pages if normalize(row["page"]) == normalize(claim["page"])), None)
    if page is None:
        return False, "The cited page was not supplied."
    if normalize(claim["quote"]) not in normalize(page["text"]):
        return False, "The quote does not appear on the cited page."
    return True, "Quote found on the cited page."


def valid_text(value, length):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= length


def validate(stage, output):
    if not isinstance(output, dict):
        raise ModelError(f"Invalid JSON object for the {stage} stage.")
    field, limit = ("references", 30) if stage == "references" else ("claims", 60)
    rows = output.get(field)
    if not isinstance(rows, list) or len(rows) > limit:
        raise ModelError(f"The {stage} response failed its JSON contract.")
    kinds = {"study": ("Research question", "Method"), "findings": ("Finding",)}
    for row in rows:
        valid = isinstance(row, dict)
        if valid and stage == "references":
            valid = (
                valid_text(row.get("title"), 1000) and valid_text(row.get("authors"), 1500)
                and "doi" in row and (row["doi"] is None or valid_text(row["doi"], 500))
            )
        elif valid:
            valid = (
                row.get("kind") in kinds[stage] and valid_text(row.get("claim"), 2000)
                and "quote" in row and "page" in row
                and ((row["quote"] is None and row["page"] is None)
                     or (valid_text(row["quote"], 5000) and valid_text(row["page"], 80)))
            )
        if not valid:
            raise ModelError(f"The {stage} response failed its JSON contract.")
    fields = ("title", "authors", "doi") if stage == "references" else ("kind", "claim", "quote", "page")
    return [{key: row[key] for key in fields} for row in rows]


def configured_models():
    if not os.environ.get("LLM_API_KEY"):
        return {}
    return {mode: name for mode in ("fast", "reasoning")
            if (name := os.environ.get(f"LLM_{mode.upper()}_MODEL"))}


def completion(prompt, model, data):
    base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    if not is_link(base) or urlsplit(base).scheme != "https":
        raise ModelError("Set LLM_BASE_URL to an HTTPS API base URL.")
    body = {
        "model": model,
        "messages": [{"role": "system", "content": prompt["instruction"]},
                     {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
        "response_format": {"type": "json_object"},
    }
    request = Request(
        base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + os.environ["LLM_API_KEY"], "Content-Type": "application/json"},
    )
    try:
        with build_opener(RejectRedirect()).open(request, timeout=60) as response:
            result = json.loads(response.read(2_000_001))
        choice = result["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ModelError(f"{prompt['name']} returned an incomplete response.")
        return json.loads(choice["message"]["content"])
    except HTTPError as error:
        raise ModelError(f"The provider returned HTTP {error.code} during {prompt['name']}.") from error
    except (URLError, TimeoutError) as error:
        raise ModelError(f"Could not reach the provider during {prompt['name']}.") from error
    except (UnicodeError, json.JSONDecodeError, TypeError, IndexError, KeyError) as error:
        raise ModelError(f"{prompt['name']} returned an invalid response.") from error


def analyze(paper, mode):
    started = time.perf_counter()
    if mode == "demo":
        paper = SAMPLE["paper"]
        claims, references = SAMPLE["claims"], SAMPLE["references"]
        model = "Synthetic sample"
    else:
        model = configured_models().get(mode)
        if not model:
            raise InputError("Configure a model in .env or run the synthetic sample.")
        study = validate("study", completion(PROMPTS[0], model, paper))
        findings = validate("findings", completion(PROMPTS[1], model, {**paper, "study": study}))
        references = validate("references", completion(PROMPTS[2], model, paper))
        claims = study + findings
    checked = []
    for claim in claims:
        match, reason = quote_result(claim, paper["pages"])
        checked.append({**claim, "match": match, "reason": reason, "grade": "", "note": ""})
    return {
        "paper": paper, "mode": mode, "model": model,
        "milliseconds": round((time.perf_counter() - started) * 1000, 2),
        "claims": checked,
        "references": [{**row, "grade": "", "note": "", "review_source": ""} for row in references],
    }
