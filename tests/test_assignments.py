"""Homework (own submission + AI feedback, handout only for non-submitters) and exams (AI answers)."""
import io
import json
import time
import zipfile

import pytest

from conftest import staff_login
from test_backend import add_student, login_student


def notebook(*cells):
    out = []
    for kind, src, *outputs in cells:
        cell = {"cell_type": kind, "metadata": {}, "source": src}
        if kind == "code":
            cell.update(execution_count=None, outputs=[{"output_type": "stream", "name": "stdout", "text": o} for o in outputs])
        out.append(cell)
    return json.dumps({"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": out}).encode()


PART1 = notebook(("markdown", "# HW3 part 1: ensembles (10 points)"), ("code", "# TODO: train a random forest\n"))
PART2 = notebook(("markdown", "# HW3 part 2: neural networks (10 points)"), ("code", "# TODO: build an MLP\n"))
SUB1_OLD = notebook(("markdown", "# HW3 part 1: ensembles (10 points)"), ("code", "rf = 'first try'", "old\n"))
SUB1_NEW = notebook(("markdown", "# HW3 part 1: ensembles (10 points)"), ("code", "rf = RandomForestClassifier()", "0.91\n"))
SUB2 = notebook(("markdown", "# HW3 part 2: neural networks (10 points)"), ("code", "mlp = MLPClassifier()", "0.88\n"))


def gradebook_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Assignment 3_jdoe1_attempt_2026-11-10-10-00-00.txt", "receipt")
        z.writestr("Assignment 3_jdoe1_attempt_2026-11-10-10-00-00_hw3-1.ipynb", SUB1_OLD)
        z.writestr("Assignment 3_jdoe1_attempt_2026-11-12-09-30-00_Jane_HW3_1.ipynb", SUB1_NEW)     # later attempt wins
        z.writestr("Assignment 3_jdoe1_attempt_2026-11-12-09-30-00_whatever.ipynb", SUB2)          # classified by content
        z.writestr("Assignment 3_ghost9_attempt_2026-11-12-09-30-00_hw3-1.ipynb", SUB1_NEW)        # not on the roster
        z.writestr("Assignment 3_jdoe1_attempt_2026-11-12-09-30-00_data.csv", "a,b\n1,2\n")
    return buf.getvalue()


def make_docx(blocks) -> bytes:
    """A minimal .docx: strings become paragraphs, lists of rows become a table."""
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = []
    for b in blocks:
        if isinstance(b, str):
            body.append(f"<w:p><w:r><w:t>{b}</w:t></w:r></w:p>")
        else:
            rows = "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in r) + "</w:tr>" for r in b)
            body.append(f"<w:tbl>{rows}</w:tbl>")
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document {w}><w:body>{"".join(body)}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


@pytest.fixture
def fake_model(monkeypatch):
    from app import config, llm
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    seen = []

    async def fake_complete(model, messages, max_tokens, reasoning_effort=None):
        prompt = messages[-1]["content"]
        seen.append(prompt)
        if "student's submitted notebook" in prompt:
            return "## Summary\nGood work on the forest.\n## Section by section\n✅ part done", {"cost": 0.001}
        return "**Answer:** x1 = [1]\n**Explanation:** split at index 1.", {"cost": 0.0005}

    async def fake_stream(model, messages, max_tokens, reasoning_effort=None):
        seen.append(messages[-1]["content"])
        yield llm.StreamEvent("delta", "Your forest is fine [1].")
        yield llm.StreamEvent("finish", "stop")

    async def no_info(model_id):
        return None

    monkeypatch.setattr(llm, "complete", fake_complete)
    monkeypatch.setattr(llm, "stream_chat", fake_stream)
    monkeypatch.setattr(llm, "get_model_info", no_info)
    return seen


def wait_generated(client, aid, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        a = next(x for x in client.get("/api/admin/assignments").json() if x["id"] == aid)
        if not a["generating"] and a["counts"]["pending"] == 0 and a["counts"]["running"] == 0:
            return a
        time.sleep(0.05)
    raise AssertionError("generation did not finish")


def setup_homework(client):
    staff_login(client)
    add_student(client, "Jane Doe", "jdoe1")
    add_student(client, "Lilian Late", "llate2")
    aid = client.post("/api/admin/assignments", json={"title": "Homework 3", "kind": "homework"}).json()["id"]
    r = client.post(f"/api/admin/assignments/{aid}/files", data={"role": "handout"},
                    files=[("files", ("hw3-1.ipynb", PART1, "application/json")), ("files", ("hw3-2.ipynb", PART2, "application/json"))])
    assert r.status_code == 200, r.text
    client.post(f"/api/admin/assignments/{aid}/files", data={"role": "data"}, files=[("files", ("letters.csv", b"x,y\n", "text/csv"))])
    r = client.post(f"/api/admin/assignments/{aid}/submissions", files=[("files", ("gradebook.zip", gradebook_zip(), "application/zip"))])
    assert r.status_code == 200, r.text
    return aid, r.json()


def chat(client, message, **extra):
    r = client.post("/api/chat", json={"message": message, **extra})
    return r.status_code, [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]


def test_import_keeps_latest_attempt_per_part(client):
    aid, result = setup_homework(client)
    assert result["imported"] == 2 and result["students"] == 1
    assert result["unknown_netids"] == ["ghost9"] and result["skipped_files"] == 1
    listing = client.get(f"/api/admin/assignments/{aid}/submissions").json()
    assert [(s["student_no"], s["part"]) for s in listing["submissions"]] == [("jdoe1", "hw3-1.ipynb"), ("jdoe1", "hw3-2.ipynb")]
    assert [m["student_no"] for m in listing["missing"]] == ["llate2"]
    sub = client.get(f"/api/admin/submissions/{listing['submissions'][0]['id']}").json()
    assert "RandomForestClassifier" in json.dumps(sub["cells"]) and sub["submitted_at"] == "2026-11-12 09:30:00"


def test_students_see_own_work_or_only_the_handout(client, fake_model):
    aid, _ = setup_homework(client)
    login_student(client, "Jane Doe", "jdoe1")
    assert client.get("/api/assignments").json() == []                       # hidden until made visible
    assert client.get(f"/api/assignments/{aid}").status_code == 404

    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"visible": True})
    client.post(f"/api/admin/assignments/{aid}/generate")
    summary = wait_generated(client, aid)
    assert summary["counts"]["done"] == 2 and summary["cost_usd"] == pytest.approx(0.002)
    assert any("Reference solution" in p and "rf = RandomForestClassifier()" in p for p in fake_model)

    login_student(client, "Jane Doe", "jdoe1")
    assert [(a["title"], a["submitted"]) for a in client.get("/api/assignments").json()] == [("Homework 3", True)]
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["mode"] == "submission" and [p["part"] for p in view["parts"]] == ["hw3-1.ipynb", "hw3-2.ipynb"]
    assert all(p["feedback"] is None for p in view["parts"])                  # not released yet
    status, _ = chat(client, "why?", assignment={"id": aid})
    assert status == 403

    login_student(client, "Lilian Late", "llate2")
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["mode"] == "handout" and [h["name"] for h in view["handouts"]] == ["hw3-1.ipynb", "hw3-2.ipynb"]
    assert "parts" not in view and "TODO" in json.dumps(view["handouts"])
    status, _ = chat(client, "give me a hint", assignment={"id": aid})
    assert status == 403                                                     # no help for non-submitters
    data = client.get(view["data_files"][0]["url"])
    assert data.status_code == 200 and data.content == b"x,y\n"

    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"released": True})
    login_student(client, "Jane Doe", "jdoe1")
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["parts"][0]["feedback"].startswith("## Summary")
    status, events = chat(client, "Is my forest right?", assignment={"id": aid, "part": "hw3-1.ipynb"})
    assert status == 200 and events[-1]["status"] == "ok"
    assert [s["source"] for s in events[0]["sources"][:2]] == ["Homework 3 — your submission", "Homework 3 — AI feedback"]
    assert "their own submitted work for Homework 3" in fake_model[-1]

    login_student(client, "Lilian Late", "llate2")
    assert client.get(f"/api/assignments/{aid}").json()["mode"] == "handout"   # release changes nothing for her
    assert chat(client, "now?", assignment={"id": aid})[0] == 403


def test_single_notebook_for_a_netid_and_feedback_edits(client, fake_model):
    aid, _ = setup_homework(client)
    r = client.post(f"/api/admin/assignments/{aid}/submissions", data={"netid": "LLATE2"},
                    files=[("files", ("late_completed.ipynb", SUB2, "application/json"))])
    assert r.json()["imported"] == 1
    listing = client.get(f"/api/admin/assignments/{aid}/submissions").json()
    late = [s for s in listing["submissions"] if s["student_no"] == "llate2"]
    assert [s["part"] for s in late] == ["hw3-2.ipynb"] and listing["missing"] == []
    sid = late[0]["id"]
    assert client.put(f"/api/admin/submissions/{sid}/feedback", json={"text": "Edited by the TA."}).status_code == 200
    assert client.get(f"/api/admin/submissions/{sid}").json()["feedback"] == "Edited by the TA."
    assert client.delete(f"/api/admin/submissions/{sid}").status_code == 200
    assert [m["student_no"] for m in client.get(f"/api/admin/assignments/{aid}/submissions").json()["missing"]] == ["llate2"]


def test_exam_questions_answers_and_release(client, fake_model):
    staff_login(client)
    add_student(client)
    aid = client.post("/api/admin/assignments", json={"title": "Midterm", "kind": "exam"}).json()["id"]
    docx = make_docx(["Midterm Exam (15 pts)", "Student Name:  NetID:",
                      "Q1: x = [1, 33, 10], x1, x2 = np.split(x, [1])", "write x1 and x2",
                      "Q2: Given the input below and 2x2 mean pooling", [["1", "2"], ["3", "4"]]])
    r = client.post(f"/api/admin/assignments/{aid}/files", data={"role": "handout"},
                    files=[("files", ("midterm.docx", docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))])
    assert r.json()["questions"] == 2
    qs = client.get(f"/api/admin/assignments/{aid}/questions").json()
    assert qs[0]["question"].startswith("Q1:") and "write x1 and x2" in qs[0]["question"]
    assert "| 1 | 2 |" in qs[1]["question"]
    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)
    client.put(f"/api/admin/questions/{qs[1]['id']}", json={"text": "**Answer:** 2.5"})
    client.patch(f"/api/admin/assignments/{aid}", json={"visible": True})

    login_student(client)
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["mode"] == "exam" and all(q["answer"] is None for q in view["questions"])
    assert chat(client, "Q1?", assignment={"id": aid, "qno": 1})[0] == 403
    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"released": True})
    login_student(client)
    view = client.get(f"/api/assignments/{aid}").json()
    assert [q["answer"] for q in view["questions"]] == ["**Answer:** x1 = [1]\n**Explanation:** split at index 1.", "**Answer:** 2.5"]
    status, events = chat(client, "why is x1 [1]?", assignment={"id": aid, "qno": 1})
    assert status == 200 and events[0]["sources"][0]["source"] == "Midterm — Q1"


def test_long_outputs_never_hide_later_cells():
    from app.ingest import notebook_model_text
    progress = "".join(f"\r{i}/1875 [{'=' * (i % 30)}>{'.' * 30}] - loss: 0.5" for i in range(0, 1875, 3)) + "\n"
    cells = [{"cell_type": "code", "metadata": {}, "execution_count": 1, "source": f"model.fit(epoch={k})",
              "outputs": [{"output_type": "stream", "name": "stdout", "text": progress * 40 + f"final accuracy {k}\n"}]}
             for k in range(40)]
    cells.append({"cell_type": "code", "metadata": {}, "execution_count": 2, "source": "pca = PCA(0.95)", "outputs": []})
    text = notebook_model_text({"cells": cells})
    assert "pca = PCA(0.95)" in text and "notebook truncated" not in text
    assert "final accuracy 39" in text            # the end of each output survives


def test_zip_attachment_inside_a_gradebook_is_used(client):
    staff_login(client)
    add_student(client, "Chris", "clf1")
    aid = client.post("/api/admin/assignments", json={"title": "HW", "kind": "homework"}).json()["id"]
    client.post(f"/api/admin/assignments/{aid}/files", data={"role": "handout"},
                files=[("files", ("hw3-1.ipynb", PART1, "application/json")), ("files", ("hw3-2.ipynb", PART2, "application/json"))])
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("untitled folder/hw3-1.ipynb", SUB1_NEW)
        z.writestr("untitled folder/hw3-2.ipynb", SUB2)
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("Assignment 3_clf1_attempt_2026-11-14-19-28-53_hw3-1.ipynb", PART1)       # untouched skeleton
        z.writestr("Assignment 3_clf1_attempt_2026-11-14-19-28-53_untitled folder(1)", inner.getvalue())
    r = client.post(f"/api/admin/assignments/{aid}/submissions", files=[("files", ("gb.zip", outer.getvalue(), "application/zip"))])
    assert r.json()["imported"] == 2
    subs = client.get(f"/api/admin/assignments/{aid}/submissions").json()["submissions"]
    first = client.get(f"/api/admin/submissions/{subs[0]['id']}").json()
    assert "RandomForestClassifier" in json.dumps(first["cells"])                           # the real work won the tie
