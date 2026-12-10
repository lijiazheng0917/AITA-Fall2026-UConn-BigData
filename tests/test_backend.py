import asyncio
import io
import json
import time

import pytest
from openpyxl import Workbook

from conftest import staff_login


# ------------------------------------------------------------------ helpers

def make_pdf(pages: list[str]) -> bytes:
    """A minimal valid PDF with one line of Helvetica text per page (ASCII only)."""
    objs: dict[int, bytes] = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
                              3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    page_ids, next_id = [], 4
    for text in pages:
        esc = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content = f"BT /F1 12 Tf 72 720 Td ({esc}) Tj ET".encode()
        objs[next_id] = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        objs[next_id + 1] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {next_id} 0 R >>"
        ).encode()
        page_ids.append(next_id + 1)
        next_id += 2
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for i in range(1, next_id):
        offsets[i] = len(out)
        out += f"{i} 0 obj\n".encode() + objs[i] + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {next_id}\n0000000000 65535 f \n".encode()
    for i in range(1, next_id):
        out += f"{offsets[i]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {next_id} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


NOTEBOOK = {
    "nbformat": 4, "nbformat_minor": 5,
    "metadata": {"kernelspec": {"language": "python", "name": "python3"}},
    "cells": [
        {"cell_type": "markdown", "metadata": {}, "source": ["# Lecture 2: Data cleaning\n", "Handling missing values with pandas."]},
        {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": ["import pandas as pd\n", "df = pd.read_csv('data.csv')\n", "df.dropna()"],
         "outputs": [{"output_type": "stream", "name": "stdout", "text": ["done\n"]}]},
    ],
}

MARKDOWN = "# Syllabus\n\nThe midterm exam is in week 8. The gradient descent update rule is w = w - lr * grad.\n"


def chat_events(c, message, conversation_id=None):
    r = c.post("/api/chat", json={"message": message, "conversation_id": conversation_id})
    assert r.status_code == 200, r.text
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


def add_student(c, name="Jane Doe", no="2024001", budget=None):
    r = c.post("/api/admin/students", json={"name": name, "student_no": no, "budget_usd": budget})
    assert r.status_code == 200, r.text


def show_budget(c, on=True):
    r = c.put("/api/admin/settings", json={"show_budget": on})
    assert r.status_code == 200 and r.json()["show_budget"] is on


STUDENT_PASSWORD = "course-pass-123"


def login_student(c, name="Jane Doe", no="2024001"):
    """Sign in as a student (the name isn't part of sign-in); the first time, choose the password."""
    c.post("/api/logout")
    r = c.post("/api/login", json={"student_no": no, "password": STUDENT_PASSWORD})
    if r.status_code == 200 and r.json().get("needs_password"):
        r = c.post("/api/password/setup", json={"student_no": no, "password": STUDENT_PASSWORD})
    assert r.status_code == 200 and r.json()["role"] == "student", r.text


def wait_for_index(c, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = c.get("/api/admin/materials").json()["index"]
        if not status["building"] and status["state"] in ("ready", "error"):
            return status
        time.sleep(0.05)
    raise AssertionError("index did not finish building")


def upload_materials(c):
    files = [
        ("files", ("syllabus.md", MARKDOWN.encode("utf-8"), "text/markdown")),
        ("files", ("lecture02.ipynb", json.dumps(NOTEBOOK).encode("utf-8"), "application/json")),
        ("files", ("lecture01.pdf", make_pdf(["Linear regression minimizes squared error", "Overfitting and regularization"]), "application/pdf")),
        ("files", ("evil.exe", b"MZ", "application/octet-stream")),
    ]
    r = c.post("/api/admin/materials", files=files)
    assert r.status_code == 200, r.text
    body = r.json()
    assert sorted(body["saved"]) == ["lecture01.pdf", "lecture02.ipynb", "syllabus.md"]
    assert len(body["rejected"]) == 1
    return wait_for_index(c)


# ------------------------------------------------------------------ pure units

def test_tokenize_english_code_and_chinese():
    from app.search import tokenize
    toks = tokenize("梯度下降 read_csv DataFrame the")
    assert "梯度" in toks and "下降" in toks and "梯" in toks
    assert "read_csv" in toks and "read" in toks and "csv" in toks
    assert "dataframe" in toks and "frame" in toks
    assert "the" not in toks
    # a hyphenated term is also one word, so "k-means" finds code that says KMeans, and "t-SNE" finds TSNE
    assert "kmeans" in tokenize("utilities of k-means") and "kmeans" in tokenize("KMeans(n_clusters=3)")
    assert "tsne" in tokenize("t-SNE plot")


def test_words_about_the_materials_dont_drown_the_topic():
    """"Was k-means covered in the lecture slides or the ipynbs? It was an exam question": the code that uses KMeans
    comes first, not whatever mentions slides, lectures or the exam."""
    import asyncio
    from app.ingest import Chunk
    from app.search import Index
    chunks = [
        Chunk("intro.pdf", "page 7", "In this lecture: the slides cover the course, the exam and how questions are graded."),
        Chunk("final-exam-scope.md", "text", "The exam covers the whole course. Questions can cover anything taught in class."),
        Chunk("unsupervised.ipynb", "cells 1–4", "from sklearn.cluster import KMeans\nkmeans = KMeans(n_clusters=5).fit(X)\n"
                                                    "segmented_img = kmeans.cluster_centers_[kmeans.labels_]"),
    ]
    q = "For the utilities of k-means, was it covered anywhere? In the ipynbs or lecture slides? It was an exam question."
    hits = asyncio.run(Index(chunks, None, None).search(q, 3))
    assert hits[0].source == "unsupervised.ipynb"
    assert asyncio.run(Index(chunks, None, None).search("the exam?", 3))      # nothing but such words: still searched


def test_parse_sse_lines_usage_and_errors():
    from app import llm

    async def lines(items):
        for item in items:
            yield item

    async def collect(items):
        return [e async for e in llm.parse_sse_lines(lines(items))]

    ok = [
        ": OPENROUTER PROCESSING", "",
        'data: {"id":"gen-1","choices":[{"delta":{"content":"Hello"}}]}', "",
        'data: {"id":"gen-1","choices":[{"delta":{"content":"!"},"finish_reason":"stop"}]}',
        'data: {"id":"gen-1","choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":2,"cost":0.0042}}',
        "data: [DONE]",
        'data: {"choices":[{"delta":{"content":"ignored"}}]}',
    ]
    events = asyncio.run(collect(ok))
    assert events[0].kind == "id"
    assert "".join(e.value for e in events if e.kind == "delta") == "Hello!"
    usage = [e.value for e in events if e.kind == "usage"][0]
    assert llm.cost_from_usage(usage, None) == pytest.approx(0.0042)

    bad = [
        'data: {"id":"gen-2","choices":[{"delta":{"content":"partial"}}]}',
        'data: {"error":{"code":502,"message":"Provider disconnected unexpectedly"},"choices":[{"delta":{"content":""},"finish_reason":"error"}]}',
    ]
    with pytest.raises(llm.LLMError) as info:
        asyncio.run(collect(bad))
    assert info.value.status == 502


def test_cost_estimate_without_reported_cost():
    from app import llm
    info = {"pricing": {"prompt": "0.000001", "completion": "0.000005"}}
    assert llm.cost_from_usage({"prompt_tokens": 1000, "completion_tokens": 200}, info) == pytest.approx(0.002)


def test_ingest_pdf_ipynb_markdown(tmp_path):
    from app.ingest import extract_file
    pdf = tmp_path / "l1.pdf"
    pdf.write_bytes(make_pdf(["First page about regression", "Second page about overfitting"]))
    res = extract_file(pdf)
    assert [c.location for c in res.chunks] == ["page 1", "page 2"]
    assert "regression" in res.chunks[0].text

    nb = tmp_path / "l2.ipynb"
    nb.write_text(json.dumps(NOTEBOOK), encoding="utf-8")
    res = extract_file(nb)
    assert len(res.chunks) == 1
    assert res.chunks[0].location == "cells 1–2 (Lecture 2: Data cleaning)"
    assert "pd.read_csv" in res.chunks[0].text and "done" in res.chunks[0].text

    md = tmp_path / "syllabus.md"
    md.write_text(MARKDOWN, encoding="utf-8")
    assert extract_file(md).chunks[0].location == "section “Syllabus”"




def test_roster_formats():
    from app.roster import parse_roster
    # Separate first/last name columns, a budget with a currency sign
    csv_bytes = b"Last Name,First Name,Student ID,Budget (USD)\nDoe,Jane,1234567,$3\nSmith,John,7654321,\n"
    parsed = parse_roster("roster.csv", csv_bytes)
    assert [(r.name, r.student_no, r.budget) for r in parsed.rows] == [("Jane Doe", "1234567", 3.0), ("John Smith", "7654321", None)]

    # Canvas gradebook export: "Student" is "Last, First"; prefer SIS User ID over Canvas's internal ID
    canvas = b"Student,ID,SIS User ID,SIS Login ID,Section\n    Points Possible,,,,\n\"Doe, Jane\",88123,1234567,jdoe,001\n"
    parsed = parse_roster("export.csv", canvas)
    assert [(r.name, r.student_no) for r in parsed.rows] == [("Doe, Jane", "1234567")]
    assert any("Row 2" in m for m in parsed.messages)

    # Chinese headers in a GB18030 CSV, duplicates and missing IDs reported
    cn = "学号,姓名,额度\n2024001,张三,3\n2024002,李四,\n2024002,重复,\n,缺学号,\n".encode("gb18030")
    parsed = parse_roster("roster.csv", cn)
    assert [(r.name, r.student_no, r.budget) for r in parsed.rows] == [("张三", "2024001", 3.0), ("李四", "2024002", None)]
    assert len(parsed.messages) == 2

    # Excel with numeric IDs stored as floats
    wb = Workbook()
    ws = wb.active
    ws.append(["Name", "Student ID"])
    ws.append(["Zhang San", 2024003.0])
    buf = io.BytesIO()
    wb.save(buf)
    parsed = parse_roster("roster.xlsx", buf.getvalue())
    assert [(r.name, r.student_no) for r in parsed.rows] == [("Zhang San", "2024003")]


# ------------------------------------------------------------------ API flows

def test_pages_and_security_headers(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "content-security-policy" in r.headers
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert "cache-control" not in client.get("/static/vendor/purify.min.js").headers
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?role=staff"
    assert client.get("/api/admin/students").status_code == 401
    assert client.get("/api/me").json() == {"role": None}


def test_day_or_night_is_chosen_before_the_page_is_drawn(client):
    """Both pages load theme.js in <head>, ahead of the CSS, as a file (the CSP blocks inline scripts),
    and have a sun / moon button."""
    staff_login(client)
    for path in ("/", "/admin"):
        html = client.get(path).text
        head = html[:html.index("</head>")]
        assert '<script src="/static/theme.js' in head, path
        assert head.index("theme.js") < head.index("style.css"), path
        assert 'class="theme-toggle' in html, path
    assert client.get("/static/theme.js").headers["cache-control"] == "no-cache"


def test_staff_login_and_roster_import(client):
    assert client.post("/api/staff/login", json={"password": "wrong"}).status_code == 401
    staff_login(client)
    assert client.get("/admin").status_code == 200
    me = client.get("/api/me").json()
    assert me["role"] == "staff" and me["unlimited"] is True

    csv_bytes = "﻿Name,Student ID,Budget\nJane Doe,2024001,3\nJohn Smith,2024002,\n".encode("utf-8")
    r = client.post("/api/admin/students/import", files={"file": ("roster.csv", csv_bytes, "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json()["added"] == 2
    by_no = {s["student_no"]: s for s in client.get("/api/admin/students").json()["students"]}
    assert by_no["2024001"]["budget_usd"] == 3 and by_no["2024001"]["custom_budget"]
    assert by_no["2024002"]["budget_usd"] == 2 and not by_no["2024002"]["custom_budget"]

    r = client.post("/api/admin/students/bulk-budget", json={"mode": "add", "amount": 1})
    assert r.json()["updated"] == 2
    by_no = {s["student_no"]: s for s in client.get("/api/admin/students").json()["students"]}
    assert by_no["2024001"]["budget_usd"] == 4 and by_no["2024002"]["budget_usd"] == 3


def test_student_login_chat_and_history(client):
    staff_login(client)
    add_student(client, "Doe, Jane", "a2024001")
    status = upload_materials(client)
    assert status["chunks"] >= 4

    login_student(client, "jane doe", " A2024001 ")
    me = client.get("/api/me").json()
    assert me["role"] == "student" and me["budget_visible"] is False
    assert not {"budget_usd", "spent_usd", "remaining_usd"} & me.keys()   # hidden by default
    assert client.get("/api/admin/students").status_code == 401   # students can't reach admin APIs

    events = chat_events(client, "Which week is the midterm exam?")
    meta = events[0]
    assert meta["type"] == "meta" and meta["sources"]
    assert meta["sources"][0]["source"] == "syllabus.md"
    assert any(e["type"] == "delta" for e in events)
    done = events[-1]
    assert done["type"] == "done" and done["status"] == "ok" and done["quota"] is None

    convs = client.get("/api/conversations").json()
    assert len(convs) == 1 and convs[0]["title"].startswith("Which week")
    conv = client.get(f"/api/conversations/{convs[0]['id']}").json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]
    assert conv["messages"][1]["sources"]

    events = chat_events(client, "and gradient descent?", conversation_id=convs[0]["id"])
    assert events[-1]["type"] == "done"
    assert len(client.get("/api/conversations").json()) == 1

    assert client.get("/api/notebooks").json() == [
        {"name": "lecture02.ipynb", "title": "Lecture 2: Data cleaning", "folder": "", "unsupported": []}]
    nb = client.get("/api/notebooks/lecture02.ipynb").json()
    assert [c["type"] for c in nb["cells"]] == ["markdown", "code"]
    assert nb["cells"][1]["outputs"] == [{"kind": "text", "data": "done"}]
    assert client.get("/api/notebooks/..%2Fapp.db").status_code == 404

    client.post("/api/logout")
    r = client.post("/api/login", json={"student_no": "A2024009", "password": STUDENT_PASSWORD})
    assert r.status_code == 401 and "isn't on the class roster" in r.json()["detail"]


def test_students_choose_their_own_password(client):
    from fastapi.testclient import TestClient
    from app import main

    staff_login(client)
    add_student(client, "Jane Doe", "abc12345")
    client.post("/api/logout")

    # First sign-in: no password yet, so the student chooses one.
    r = client.post("/api/login", json={"student_no": "ABC12345", "password": "anything"})
    assert r.status_code == 200 and r.json() == {"needs_password": True}
    assert client.get("/api/me").json() == {"role": None}                           # not signed in yet
    assert client.post("/api/password/setup", json={"student_no": "abc12345", "password": "short"}).status_code == 400
    assert client.post("/api/password/setup", json={"student_no": "abc12345", "password": "ABC12345"}).status_code == 400
    r = client.post("/api/password/setup", json={"student_no": "abc12345", "password": "my secret pw"})
    assert r.status_code == 200 and r.json()["name"] == "Jane Doe"

    # Nobody can choose it again, and only the right password works.
    client.post("/api/logout")
    assert client.post("/api/password/setup", json={"student_no": "abc12345", "password": "attacker pw"}).status_code == 409
    r = client.post("/api/login", json={"student_no": "abc12345", "password": "wrong password"})
    assert r.status_code == 401 and "Wrong password" in r.json()["detail"]
    assert client.post("/api/login", json={"student_no": "abc12345", "password": "my secret pw"}).status_code == 200

    # Changing it keeps this browser signed in and signs out the others.
    other = TestClient(main.app)
    assert other.post("/api/login", json={"student_no": "abc12345", "password": "my secret pw"}).status_code == 200
    bad = client.post("/api/password/change", json={"current_password": "not it at all", "new_password": "new secret 1"})
    assert bad.status_code == 400
    assert client.post("/api/password/change", json={"current_password": "my secret pw", "new_password": "new secret 1"}).status_code == 200
    assert client.get("/api/me").json()["role"] == "student" and other.get("/api/me").json() == {"role": None}
    assert other.post("/api/login", json={"student_no": "abc12345", "password": "my secret pw"}).status_code == 401
    assert other.post("/api/login", json={"student_no": "abc12345", "password": "new secret 1"}).status_code == 200

    # The TA sees who has a password and can reset it: the student is signed out and chooses again.
    staff_login(client)
    jane = client.get("/api/admin/students").json()["students"][0]
    assert jane["password_set"] and jane["password_set_at"] and "password_hash" not in jane
    assert client.post(f"/api/admin/students/{jane['id']}/reset-password").status_code == 200
    assert other.get("/api/me").json() == {"role": None}
    assert other.post("/api/login", json={"student_no": "abc12345", "password": "new secret 1"}).json() == {"needs_password": True}

    # Ten wrong passwords lock that ID for a while, from any address.
    assert other.post("/api/password/setup", json={"student_no": "abc12345", "password": "third secret"}).status_code == 200
    other.post("/api/logout")
    for _ in range(10):
        other.post("/api/login", json={"student_no": "abc12345", "password": "a bad guess"})
    assert other.post("/api/login", json={"student_no": "abc12345", "password": "third secret"}).status_code == 429


def test_budget_exhausted_and_disabled(client):
    staff_login(client)
    add_student(client, "Sam Lee", "2024005", budget=0)
    login_student(client, "Sam Lee", "2024005")
    r = client.post("/api/chat", json={"message": "hello"})
    assert r.status_code == 402
    assert "usage limit" in r.json()["detail"] and "$" not in r.json()["detail"]

    client.post("/api/logout")
    staff_login(client)
    sid = client.get("/api/admin/students").json()["students"][0]["id"]
    client.patch(f"/api/admin/students/{sid}", json={"disabled": True})
    client.post("/api/logout")
    assert client.post("/api/login", json={"name": "Sam Lee", "student_no": "2024005"}).status_code == 403


def test_cost_is_charged_to_the_student(client, monkeypatch):
    from app import config, llm

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    calls = {}

    async def fake_stream(model, messages, max_tokens, reasoning_effort=None):
        calls["messages"] = messages
        calls["effort"] = reasoning_effort
        yield llm.StreamEvent("id", "gen-x")
        yield llm.StreamEvent("delta", "See the update rule in [1].")
        yield llm.StreamEvent("finish", "stop")
        yield llm.StreamEvent("usage", {"prompt_tokens": 1200, "completion_tokens": 80, "cost": 0.0125})

    async def fake_embed(texts, model, **kw):
        return [[1.0 if "gradient" in t.lower() else 0.0, 1.0 if "regression" in t.lower() else 0.0, 0.5] for t in texts]

    async def fake_info(model_id):
        return {"id": model_id, "supported_parameters": ["reasoning", "max_tokens"]}

    monkeypatch.setattr(llm, "stream_chat", fake_stream)
    monkeypatch.setattr(llm, "embed", fake_embed)
    monkeypatch.setattr(llm, "get_model_info", fake_info)

    staff_login(client)
    show_budget(client)
    add_student(client)
    status = upload_materials(client)
    assert status["semantic"] is True and status["embedding_model"]
    login_student(client)

    done = chat_events(client, "How does gradient descent update the weights?")[-1]
    assert done["status"] == "ok"
    assert done["quota"]["spent_usd"] == pytest.approx(0.0125)
    assert client.get("/api/me").json()["remaining_usd"] == pytest.approx(2 - 0.0125)
    assert calls["effort"] == "low"
    system, user = calls["messages"][0], calls["messages"][-1]
    assert "How to cite the course materials" in system["content"]
    assert "[1] Source: " in user["content"] and "Student's question" in user["content"]

    client.post("/api/logout")
    staff_login(client)
    overview = client.get("/api/admin/overview").json()
    assert overview["student_cost_usd"] == pytest.approx(0.0125)
    assert overview["questions"] == 1


def test_llm_error_is_reported_and_not_charged(client, monkeypatch):
    from app import config, llm

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")

    async def failing_stream(*a, **kw):
        raise llm.LLMError("insufficient credits", 402)
        yield  # pragma: no cover

    async def no_info(model_id):
        return None

    monkeypatch.setattr(llm, "stream_chat", failing_stream)
    monkeypatch.setattr(llm, "get_model_info", no_info)
    staff_login(client)
    show_budget(client)
    add_student(client)
    login_student(client)
    done = chat_events(client, "hello")[-1]
    assert done["status"] == "error" and "out of credits" in done["error"]
    assert client.get("/api/me").json()["spent_usd"] == 0
    assert chat_events(client, "trying again")[-1]["type"] == "done"   # the lock was released


def test_staff_can_test_without_budget(client):
    staff_login(client)
    events = chat_events(client, "just testing")
    assert events[-1]["type"] == "done" and events[-1]["quota"] is None
    convs = client.get("/api/admin/conversations").json()["items"]
    assert convs[0]["is_staff"] == 1
    assert client.post("/api/feedback", json={"content": "x"}).status_code == 400


def test_students_vote_on_their_own_answers(client):
    staff_login(client)
    add_student(client)
    add_student(client, "John Roe", "2024002")
    login_student(client)
    events = chat_events(client, "What does the learning rate control?")
    conv_id, mid = events[0]["conversation_id"], events[-1]["message_id"]
    assert mid
    vote = lambda body: client.put(f"/api/messages/{mid}/rating", json=body)  # noqa: E731
    assert vote({"rating": 1}).json() == {"rating": 1, "rating_reason": None, "rating_note": None}
    conv = client.get(f"/api/conversations/{conv_id}").json()
    assert (conv["messages"][-1]["id"], conv["messages"][-1]["rating"]) == (mid, 1)
    assert vote({"rating": -1, "reason": "no_materials", "note": "  It ignored the slides  "}).json() == {
        "rating": -1, "rating_reason": "no_materials", "rating_note": "It ignored the slides"}
    question_id = conv["messages"][0]["id"]
    assert client.put(f"/api/messages/{question_id}/rating", json={"rating": 1}).status_code == 404   # answers only
    assert vote({"rating": 2}).status_code == 422
    client.post("/api/logout")
    login_student(client, "John Roe", "2024002")
    assert vote({"rating": 1}).status_code == 404                                                     # not his answer

    client.post("/api/logout")
    staff_login(client)
    listed = client.get("/api/admin/ratings").json()
    assert [(x["id"], x["question"], x["reason"], x["note"], x["seen"], x["student_no"]) for x in listed] == [
        (mid, "What does the learning rate control?", "Didn't use the course materials", "It ignored the slides", False, "2024001")]
    assert client.get("/api/admin/overview").json()["thumbs_down_new"] == 1
    assert client.get(f"/api/admin/conversations/{conv_id}").json()["messages"][-1]["rating_note"] == "It ignored the slides"
    assert client.put(f"/api/admin/ratings/{mid}/seen", json={"seen": True}).json() == {"ok": True}
    overview = client.get("/api/admin/overview").json()
    assert (overview["thumbs_up"], overview["thumbs_down"], overview["thumbs_down_new"]) == (0, 1, 0)

    client.post("/api/logout")
    login_student(client)
    assert vote({"rating": 0}).json() == {"rating": None, "rating_reason": None, "rating_note": None}  # taken back
    client.post("/api/logout")
    staff_login(client)
    assert client.get("/api/admin/ratings").json() == []


def test_staff_can_delete_a_conversation(client):
    staff_login(client)
    add_student(client)
    login_student(client)
    events = chat_events(client, "What does the learning rate control?")
    conv_id = events[0]["conversation_id"]
    assert client.delete(f"/api/admin/conversations/{conv_id}").status_code == 401     # not for students
    client.post("/api/logout")
    staff_login(client)
    assert client.delete(f"/api/admin/conversations/{conv_id}").json() == {"ok": True}
    assert client.get(f"/api/admin/conversations/{conv_id}").status_code == 404
    assert client.delete(f"/api/admin/conversations/{conv_id}").status_code == 404
    from app import db
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conv_id,)).fetchone()[0] == 0


def test_feedback_named_and_anonymous(client):
    staff_login(client)
    add_student(client)
    login_student(client)
    assert client.post("/api/feedback", json={"content": "Answers are too long", "anonymous": False}).status_code == 200
    assert client.post("/api/feedback", json={"content": "Please add voice input", "anonymous": True}).status_code == 200
    client.post("/api/logout")
    staff_login(client)
    items = client.get("/api/admin/feedback").json()
    anon = next(i for i in items if i["content"] == "Please add voice input")
    named = next(i for i in items if i["content"] == "Answers are too long")
    assert anon["anonymous"] == 1 and anon["name"] is None
    assert named["name"] == "Jane Doe"


def test_settings_roundtrip(client):
    staff_login(client)
    s = client.get("/api/admin/settings").json()
    assert s["model"] and "{course_name}" in s["default_system_prompt"]
    r = client.put("/api/admin/settings", json={"course_name": "Intro to Machine Learning", "default_budget_usd": 5, "reasoning_effort": "medium"})
    assert r.status_code == 200
    assert r.json()["course_name"] == "Intro to Machine Learning"
    assert client.get("/api/config").json()["course_name"] == "Intro to Machine Learning"
    client.put("/api/admin/settings", json={"id_label": "NetID"})
    assert client.get("/api/config").json()["id_label"] == "NetID"
    # the sign-in page's line above the course name, and the site's name (empty name: the default)
    cfg = client.get("/api/config").json()
    assert (cfg["course_term"], cfg["site_name"]) == ("", "AI TA")
    client.put("/api/admin/settings", json={"course_term": "  UConn · Fall 2026 ", "site_name": "AI Learning System"})
    cfg = client.get("/api/config").json()
    assert (cfg["course_term"], cfg["site_name"]) == ("UConn · Fall 2026", "AI Learning System")
    assert client.get("/api/me").json()["course_term"] == "UConn · Fall 2026"      # shown above the course name, top left
    client.put("/api/admin/settings", json={"site_name": " "})
    assert client.get("/api/config").json()["site_name"] == "AI TA"
    assert client.put("/api/admin/settings", json={"reasoning_effort": "turbo"}).status_code == 400
    assert client.put("/api/admin/settings", json={"model": "   "}).status_code == 400
    # a note on the Ask page, under the example questions: none until the staff write one
    assert client.get("/api/admin/settings").json()["welcome_note"] == ""
    assert client.get("/api/me").json()["welcome_note"] == ""
    note = "**What I know**\n✅ **In it:** the lecture slides.\n❌ **Not in it:** the final exam itself."
    assert client.put("/api/admin/settings", json={"welcome_note": f"  {note}\n "}).json()["welcome_note"] == note
    assert client.put("/api/admin/settings", json={"welcome_note": "x" * 2001}).status_code == 422
    add_student(client)
    login_student(client)
    assert client.get("/api/me").json()["welcome_note"] == note                 # students see it too
    client.post("/api/logout")
    staff_login(client)
    client.put("/api/admin/settings", json={"welcome_note": "  "})
    assert client.get("/api/me").json()["welcome_note"] == ""                   # emptied: no note


def test_delete_material_rebuilds_index(client):
    staff_login(client)
    upload_materials(client)
    assert client.delete("/api/admin/materials/syllabus.md").status_code == 200
    status = wait_for_index(client)
    assert {f["name"] for f in status["files"]} == {"lecture01.pdf", "lecture02.ipynb"}
    assert client.delete("/api/admin/materials/..%2F..%2Fetc%2Fpasswd").status_code == 404
