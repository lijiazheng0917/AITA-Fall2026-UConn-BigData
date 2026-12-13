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
            return "## SummaryGood work on the forest.\n\n## Section by section\n⚠️ Forest (10 points)\n- Use 100 trees.", {"cost": 0.001}
        if "margin comments" in prompt:          # the feedback's points placed beside the code (cell 2 is code)
            return '```json\n{"comments": [{"cell": 2, "mark": "⚠", "text": "Use 100 trees here."}]}\n```', {"cost": 0.0005}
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
    assert summary["counts"]["done"] == 2 and summary["cost_usd"] == pytest.approx(0.003)   # feedback + comments
    assert any("Reference solution" in p and "rf = RandomForestClassifier()" in p for p in fake_model)

    login_student(client, "Jane Doe", "jdoe1")
    assert [(a["title"], a["submitted"]) for a in client.get("/api/assignments").json()] == [("Homework 3", True)]
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["mode"] == "submission" and [p["part"] for p in view["parts"]] == ["hw3-1.ipynb", "hw3-2.ipynb"]
    assert all(p["feedback"] is None and p["annotations"] == [] for p in view["parts"])   # not released yet
    assert "submitted_at" not in view["parts"][0]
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
    assert view["parts"][0]["feedback"].startswith("## Summary\n\nGood work")      # the run-together heading is repaired
    # The feedback's points beside the code: cell numbers match the cells shown.
    assert view["parts"][0]["annotations"] == [{"n": 2, "mark": "⚠️", "text": "Use 100 trees here."}]
    assert [c["n"] for c in view["parts"][0]["cells"]] == [1, 2]
    status, events = chat(client, "Is my forest right?", assignment={"id": aid, "part": "hw3-1.ipynb"})
    assert status == 200 and events[-1]["status"] == "ok"
    assert [s["source"] for s in events[0]["sources"][:2]] == ["Homework 3 — your submission", "Homework 3 — AI feedback"]
    here = {"type": "assignment", "id": aid, "title": "Homework 3", "part": "hw3-1.ipynb"}
    assert [s["link"] for s in events[0]["sources"][:2]] == [here, {**here, "feedback": True}]
    assert "their own submitted work for Homework 3" in fake_model[-1]
    # Asking about one cell: that cell and the comment beside it come first.
    status, events = chat(client, "Why only a warning?", assignment={"id": aid, "part": "hw3-1.ipynb", "cell": 2})
    assert status == 200 and events[0]["sources"][0]["location"] == "hw3-1.ipynb, cell 2"
    assert events[0]["sources"][0]["link"] == {**here, "cell": 2}
    assert "Use 100 trees here." in fake_model[-1] and "asking about cell 2" in fake_model[-1]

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
    # Rewriting one answer replaces only that one: the other answers, edits included, stay
    client.put(f"/api/admin/questions/{qs[0]['id']}", json={"text": "my own draft"})
    assert client.post(f"/api/admin/questions/{qs[0]['id']}/rewrite").status_code == 200
    wait_generated(client, aid)
    assert [q["answer"] for q in client.get(f"/api/admin/assignments/{aid}/questions").json()] == [
        "**Answer:** x1 = [1]\n**Explanation:** split at index 1.", "**Answer:** 2.5"]
    assert any("give more correct ones than it asks for" in p for p in fake_model)    # "list three ...": more options
    assert client.post("/api/admin/questions/99999/rewrite").status_code == 404
    client.patch(f"/api/admin/assignments/{aid}", json={"visible": True})

    login_student(client)
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["mode"] == "exam" and all(q["answer"] is None for q in view["questions"])
    assert chat(client, "Q1?", assignment={"id": aid, "qno": 1})[0] == 403
    split_question = "What do x1 and x2 come out as after np.split?"
    status, events = chat(client, split_question)                      # on Ask: unreleased exams aren't searched
    assert status == 200 and not any(s["source"].startswith("Midterm") for s in events[0]["sources"])
    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"released": True})
    login_student(client)
    view = client.get(f"/api/assignments/{aid}").json()
    assert [q["answer"] for q in view["questions"]] == ["**Answer:** x1 = [1]\n**Explanation:** split at index 1.", "**Answer:** 2.5"]
    status, events = chat(client, "why is x1 [1]?", assignment={"id": aid, "qno": 1})
    assert status == 200 and events[0]["sources"][0]["source"] == "Midterm — Q1"
    assert [s["link"] for s in events[0]["sources"][:2]] == [{"type": "assignment", "id": aid, "title": "Midterm", "qno": 1}] * 2

    # Once released, a question on Ask finds the exam question it's about, with its model answer
    status, events = chat(client, split_question)
    q1 = next(s for s in events[0]["sources"] if s["source"] == "Midterm — Q1")
    assert q1["link"] == {"type": "assignment", "id": aid, "title": "Midterm", "qno": 1} and "Model answer" in q1["snippet"]
    assert "from an exam that is over" in fake_model[-1]
    assert not any(s["source"] == "Midterm — Q2" for s in events[0]["sources"])         # not the unrelated one
    assert not any(s["source"] == "Midterm — all questions" for s in events[0]["sources"])   # it doesn't name the exam

    # Asking for the exam itself, however it's spelled, brings in its whole list of questions: no question would match
    # "do you have the midterm paper?", and the AI said there was no midterm (a student's question, Dec 12)
    for asked in ("do you have misterm paper", "can I see the mid-term?", "期中试卷有吗", "any past papers to practice with?"):
        status, events = chat(client, asked)
        overview = events[0]["sources"][0]
        assert overview["source"] == "Midterm — all questions", asked
        assert overview["link"] == {"type": "assignment", "id": aid, "title": "Midterm"}    # opens the exam in Assignments
        assert "an exam that is over" in overview["snippet"] and "Q1: x = [1, 33, 10]" in overview["snippet"]
        assert "Q2: Given the input below" in overview["snippet"] and "Model answer" not in overview["snippet"]
        assert "from an exam that is over" in fake_model[-1]
    status, events = chat(client, "What is the format of the final exam paper?")        # the final isn't on the site
    assert not any(s["source"] == "Midterm — all questions" for s in events[0]["sources"])

    # Asking how they did brings in their score, which is only a total
    client.post("/api/logout")
    staff_login(client)
    r = client.post(f"/api/admin/assignments/{aid}/grades", files=[("files", ("midterm.csv", b"Student ID,Score / 15\n2024001,12.5\n", "text/csv"))])
    assert r.status_code == 200, r.text
    login_student(client)
    status, events = chat(client, "What did I get wrong on the midterm?")
    first = events[0]["sources"][0]
    assert first["source"] == "Midterm — your score" and "12.5 / 15" in first["snippet"] and "Only the total" in first["snippet"]
    status, events = chat(client, "What is mean pooling?")                         # not about how they did
    assert not any(s["source"] == "Midterm — your score" for s in events[0]["sources"])


def test_a_question_names_an_exam_with_a_typo_or_two_words():
    from app.assignments import names_exam
    for asked in ("do you have misterm paper", "the MIDTERM?", "mid-term", "mid term questions", "midterms", "midtrem",
                  "midterm exam"):
        assert names_exam(asked, "Midterm"), asked
    for asked in ("midtown", "the middle term", "my term paper", "intermediate", "what's on the exam?"):
        assert not names_exam(asked, "Midterm"), asked
    assert names_exam("the midterm 2", "Midterm 2") and not names_exam("the midterm", "Midterm 2")
    assert names_exam("my final exam score", "Final Exam") and not names_exam("finally done", "Final Exam")
    assert names_exam("exam 1 answers", "Exam 1") and not names_exam("homework 1 answers", "Exam 1")
    assert not names_exam("the exam", "Exam")                       # a title of filler words only names nothing


def test_the_ai_knows_whats_on_the_site(client, fake_model, monkeypatch):
    """Every question comes with a list of what's on the site, so the AI can say where things are and list all
    the lectures; a student sees only what they can open, a test account the hidden work too."""
    from app import llm
    from test_quiz import upload_course
    staff_login(client)
    add_student(client)
    upload_course(client)
    exam = client.post("/api/admin/assignments", json={"title": "Midterm", "kind": "exam"}).json()["id"]
    docx = make_docx(["Q1: x = [1, 33, 10], x1, x2 = np.split(x, [1])", "write x1 and x2"])
    client.post(f"/api/admin/assignments/{exam}/files", data={"role": "handout"},
                files=[("files", ("midterm.docx", docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))])
    client.post(f"/api/admin/assignments/{exam}/generate")
    wait_generated(client, exam)
    client.patch(f"/api/admin/assignments/{exam}", json={"visible": True, "released": True})
    hw = client.post("/api/admin/assignments", json={"title": "Homework 4", "kind": "homework"}).json()["id"]
    client.patch(f"/api/admin/assignments/{hw}", json={"visible": True})
    client.post("/api/admin/assignments", json={"title": "Homework 5", "kind": "homework"})          # hidden
    systems = []

    async def capture(model, messages, max_tokens, reasoning_effort=None):
        systems.append(messages[0]["content"])
        yield llm.StreamEvent("delta", "ok")
        yield llm.StreamEvent("finish", "stop")

    monkeypatch.setattr(llm, "stream_chat", capture)
    login_student(client)
    assert chat(client, "list all the slides and notebooks to study")[0] == 200
    site = systems[-1][systems[-1].index("[What's on this course site]"):]
    assert "How to cite the course materials" in systems[-1]                 # the rest of the system prompt stays
    assert "- Week 1: intro (2 slides)" in site
    assert "- Week 1: Lecture 2: Data cleaning (lecture02.ipynb)" in site
    assert "- Week 9: Recurrent networks (rnn.ipynb; needs PyTorch, so it's read-only in the browser)" in site
    assert "Other course documents: Syllabus (syllabus.md)" in site
    assert "- Midterm: an exam that is over: its 1 question, with the course staff's model answers" in site
    assert "- Homework 4: the handout;" in site and "isn't released yet" in site and "Homework 5" not in site
    assert "Quiz me" in site
    client.post("/api/logout")
    staff_login(client)
    student = client.get("/api/admin/students").json()["students"][0]
    client.patch(f"/api/admin/students/{student['id']}", json={"preview": True})   # a test account sees hidden work too
    login_student(client)
    chat(client, "what's on the site?")
    assert "- Homework 5 (hidden from students; only test accounts see it)" in systems[-1]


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


def grades_xlsx() -> bytes:
    """A grading workbook like a TA's: title rows, a score sheet, an item-score sheet and a rubric sheet."""
    from openpyxl import Workbook
    wb = Workbook()
    scores = wb.active
    scores.title = "Scores"
    scores.append([None])
    scores.append(["HW3 grades, 20-point scale"])
    scores.append(["Student", "Student ID", "Part 1 / 10", "Part 2 / 10", "Score / 20", "Errors"])
    scores.append(["Jane Doe", "jdoe1", 10, 7, 17, "MLP has no hidden layer."])
    scores.append(["Ghost Student", "ghost9", 10, 10, 20, None])
    items = wb.create_sheet("Item scores")
    items.append(["Blank reasons indicate full credit."])
    items.append(["Student ID", "Student", "Part", "Scored item", "Earned", "Maximum", "Error"])
    items.append(["jdoe1", "Jane Doe", 1, "Random forest", 10, 10, None])
    items.append(["jdoe1", "Jane Doe", 2, "MLP", 7, 10, "No hidden layer."])
    rubric = wb.create_sheet("Rubric")
    rubric.append(["Item", "Part", "Maximum", "Partial-credit rule"])
    rubric.append(["Random forest", 1, 10, "100 trees 5; fit 5."])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_grade_spreadsheets_in_any_layout():
    from app.grades import parse_grades
    roster = {"jdoe1": (1, "Jane Doe"), "llate2": (2, "Lilian Late")}
    csv_text = ('Student ID,Student,Score / 100,Notes\n'
                'jdoe1,Jane Doe,90,"Random split, not stratified; deduct 10."\n'
                'LLATE2,"Late, Lilian",100,\n')
    g = parse_grades([("hw_scores.csv", csv_text.encode())], roster)
    assert g.details == {1: "hw_scores.csv\n- Score / 100: 90; Notes: Random split, not stratified; deduct 10.",
                         2: "hw_scores.csv\n- Score / 100: 100"}
    assert g.rubric == "" and g.unknown == []

    g = parse_grades([("grades.xlsx", grades_xlsx())], roster)
    jane = g.details[1]
    assert "Jane" not in jane                                                  # names stay out of the prompt
    assert "- Part 1 / 10: 10; Part 2 / 10: 7; Score / 20: 17; Errors: MLP has no hidden layer." in jane
    assert "- Part: 2; Scored item: MLP; Earned: 7; Maximum: 10; Error: No hidden layer." in jane   # rows grouped by student
    assert list(g.details) == [1] and g.unknown == ["ghost9"]
    assert "Random forest | 1 | 10 | 100 trees 5; fit 5." in g.rubric            # a sheet without NetIDs
    assert "Blank reasons indicate full credit." in g.rubric and "HW3 grades, 20-point scale" in g.rubric


def test_feedback_follows_the_staff_grades(client, fake_model):
    aid, _ = setup_homework(client)
    r = client.post(f"/api/admin/assignments/{aid}/grades",
                    files=[("files", ("grades.xlsx", grades_xlsx(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["students"] == 1 and result["rubric"] and result["unknown_netids"] == ["ghost9"]
    assert result["submitted_without_grades"] == []
    listing = client.get(f"/api/admin/assignments/{aid}/submissions").json()
    assert listing["graded_students"] == 1 and all(s["graded"] for s in listing["submissions"])
    assert "100 trees 5" in listing["rubric"]

    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)
    prompts = [p for p in fake_model if "student's submitted notebook" in p]
    part2 = next(p for p in prompts if "mlp = MLPClassifier()" in p)
    assert "No hidden layer." in part2 and "100 trees 5; fit 5." in part2
    assert "this notebook is hw3-2.ipynb (part 2)" in part2
    assert "Scored item: Random forest" not in part2                           # rows of the other part are left out
    part1 = next(p for p in prompts if "rf = RandomForestClassifier()" in p)
    assert "Scored item: Random forest" in part1 and "Scored item: MLP" not in part1
    assert "your feedback must agree with it" in part2 and "Jane" not in part2

    # One submission can be rewritten on its own.
    before = len(fake_model)
    r = client.post(f"/api/admin/submissions/{listing['submissions'][0]['id']}/rewrite")
    assert r.status_code == 200 and r.json()["started"]
    wait_generated(client, aid)
    assert len(fake_model) == before + 2                      # its feedback, then the comments beside the code

    # Students never see the grading, and can't reach it.
    client.patch(f"/api/admin/assignments/{aid}", json={"visible": True, "released": True})
    sub_id = listing["submissions"][0]["id"]
    login_student(client, "Jane Doe", "jdoe1")
    assert "hidden layer" not in client.get(f"/api/assignments/{aid}").text
    assert client.get(f"/api/admin/submissions/{sub_id}").status_code == 401
    assert client.put(f"/api/admin/submissions/{sub_id}/grade", json={"text": "100"}).status_code == 401
    status, _ = chat(client, "Why did I lose points?", assignment={"id": aid})
    assert status == 200 and "official grading, which is final" in fake_model[-1]
    assert "No hidden layer." not in fake_model[-1]                             # the raw grading stays with the staff

    # The TA can correct one student's grade and the rubric; empty text removes them.
    client.post("/api/logout")
    staff_login(client)
    assert client.put(f"/api/admin/submissions/{sub_id}/grade", json={"text": "Score 20/20"}).status_code == 200
    assert client.get(f"/api/admin/submissions/{sub_id}").json()["grade"] == "Score 20/20"
    assert client.put(f"/api/admin/assignments/{aid}/rubric", json={"text": " "}).status_code == 200
    client.post(f"/api/admin/assignments/{aid}/generate?redo=true")
    wait_generated(client, aid)
    last = [p for p in fake_model if "student's submitted notebook" in p][-1]
    assert "Score 20/20" in last and "Grading rubric" not in last
    client.put(f"/api/admin/submissions/{sub_id}/grade", json={"text": " "})
    assert client.get(f"/api/admin/assignments/{aid}/submissions").json()["graded_students"] == 0

    # A file without any NetIDs is refused and changes nothing.
    r = client.post(f"/api/admin/assignments/{aid}/grades", files=[("files", ("rubric.csv", b"Item,Max\nForest,10\n", "text/csv"))])
    assert r.status_code == 400 and "NetIDs" in r.json()["detail"]


def test_grade_rows_of_other_parts_are_dropped_only_when_clear():
    from app.assignments import _rows_for_part, grading_text
    rows = "- Part: 1; Item: Forest\n- Part: 2; Item: MLP\n- Part: classification; Item: SVM\n- Score: 90"
    assert _rows_for_part(rows, "hw3-1.ipynb", ["hw3-1.ipynb", "hw3-2.ipynb"]) == \
        "- Part: 1; Item: Forest\n- Part: classification; Item: SVM\n- Score: 90"
    # Names without part numbers: a bare "Part: 2" can't be placed, so only rows naming the other file go.
    parts = ["regression.ipynb", "classification.ipynb"]
    assert _rows_for_part(rows, "regression.ipynb", parts) == "- Part: 1; Item: Forest\n- Part: 2; Item: MLP\n- Score: 90"
    block, rules = grading_text("", rows, "regression.ipynb", parts)
    assert "this notebook is regression.ipynb. " in block and "agree with it" in rules
    assert grading_text("", "", "x", []) == ("", "")
    block, rules = grading_text("Forest 10", "", "x", [])                    # rubric only: no "must agree" rules
    assert "Grading rubric:\nForest 10" in block and rules == ""


def test_chat_brings_in_the_students_own_homework(client, fake_model):
    aid, _ = setup_homework(client)          # Jane (jdoe1) submitted both parts; Lilian didn't submit
    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)

    def own_sources(message):
        status, events = chat(client, message)
        assert status == 200
        return [s["source"] for s in events[0]["sources"] if s["source"].startswith("Homework 3 — ")]

    # Not while the homework is hidden, nor before its feedback is released.
    login_student(client, "Jane Doe", "jdoe1")
    assert own_sources("Is my RandomForestClassifier code right?") == []
    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"visible": True})
    login_student(client, "Jane Doe", "jdoe1")
    assert own_sources("Is my RandomForestClassifier code right?") == []

    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"released": True})
    login_student(client, "Jane Doe", "jdoe1")
    assert own_sources("Is my RandomForestClassifier code right?")[0] == "Homework 3 — your submission"
    assert "student's own homework" in fake_model[-1]
    status, events = chat(client, "Is my RandomForestClassifier code right?")
    work = next(s for s in events[0]["sources"] if s["source"] == "Homework 3 — your submission")
    assert work["link"] == {"type": "assignment", "id": aid, "title": "Homework 3",
                            "part": work["location"].split(",")[0], "cell": int(work["location"].split()[-1].split("–")[0])}
    status, events = chat(client, "What did I do wrong in homework 3?")
    feedback = next(s for s in events[0]["sources"] if s["source"] == "Homework 3 — AI feedback on your work")
    assert feedback["link"] == {"type": "assignment", "id": aid, "title": "Homework 3", "part": feedback["location"], "feedback": True}
    assert own_sources("What did I do wrong in homework 3?")[:2] == ["Homework 3 — AI feedback on your work"] * 2
    assert own_sources("Why did I lose points?") == ["Homework 3 — AI feedback on your work"] * 2   # each part's summary
    assert own_sources("When is the midterm?") == []                                             # unrelated: nothing
    assert "student's own homework" not in fake_model[-1]

    # Nobody else's work, ever.
    login_student(client, "Lilian Late", "llate2")
    assert own_sources("Is my RandomForestClassifier code right?") == []


def test_overall_score_is_read_from_the_grading_text():
    from app.grades import score_of
    assert score_of("f.csv\n- Score / 100: 90; Notes: Split isn't stratified; deduct 10.") == {"score": 90, "out_of": 100}
    assert score_of("x.xlsx › Scores\n- Part 1 / 50: 50; Part 2 / 50: 43; Score / 100: 93\n\nx.xlsx › Item scores\n"
                    "- Part: 1; Scored item: Forest; Earned: 5; Maximum: 5") == {"score": 93, "out_of": 100}
    assert score_of("g.csv\n- Score: 18; Notes: lacks n_estimators") == {"score": 18, "out_of": None}
    assert score_of("Total: 17 out of 20 (late)") == {"score": 17, "out_of": 20}
    assert score_of("x.xlsx › Scores\n- Submission: Not in export") is None and score_of("Great work!") is None


def test_students_page_shows_their_homework_score_and_spending(client, fake_model):
    aid, _ = setup_homework(client)
    client.post(f"/api/admin/assignments/{aid}/grades", files=[("files", ("grades.xlsx", grades_xlsx(), "application/octet-stream"))])
    sid = client.get(f"/api/admin/assignments/{aid}/submissions").json()["submissions"][0]["id"]
    assert client.get(f"/api/admin/submissions/{sid}").json()["score"] == {"score": 17, "out_of": 20}
    assert client.get("/api/profile").status_code == 400                          # staff have no student page

    login_student(client, "Jane Doe", "jdoe1")
    page = client.get("/api/profile").json()
    assert page["name"] == "Jane Doe" and page["student_no"] == "jdoe1" and page["homework"] == []   # hidden homework
    assert page["questions"] == 0 and page["spent_usd"] == 0 and page["password_set_at"]

    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"visible": True})
    login_student(client, "Jane Doe", "jdoe1")
    hw = client.get("/api/profile").json()["homework"]
    assert [(h["title"], h["submitted"], h["released"], h["score"]) for h in hw] == [("Homework 3", True, False, None)]
    assert hw[0]["submitted_at"] == "2026-11-12 09:30:00"

    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{aid}", json={"released": True})
    login_student(client, "Jane Doe", "jdoe1")
    r = client.get("/api/profile")
    assert r.json()["homework"][0]["score"] == {"score": 17, "out_of": 20}          # only after release
    assert "hidden layer" not in r.text and "Random forest" not in r.text           # never the grader's notes
    chat(client, "Is my RandomForestClassifier code right?")
    page = client.get("/api/profile").json()
    assert page["questions"] == 1 and page["spent_usd"] >= 0

    login_student(client, "Lilian Late", "llate2")                                   # didn't submit
    assert client.get("/api/profile").json()["homework"] == [
        {"id": aid, "title": "Homework 3", "kind": "homework", "submitted": False, "submitted_at": None, "released": True,
         "score": None, "visible_to_students": True, "released_to_students": True}]
    client.post("/api/logout")
    assert client.get("/api/profile").status_code == 401


def test_test_account_sees_hidden_work_and_exam_scores(client, fake_model):
    aid, _ = setup_homework(client)                         # hidden, feedback not released
    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)
    client.post(f"/api/admin/assignments/{aid}/grades", files=[("files", ("grades.xlsx", grades_xlsx(), "application/octet-stream"))])
    exam = client.post("/api/admin/assignments", json={"title": "Midterm", "kind": "exam"}).json()["id"]
    client.post(f"/api/admin/assignments/{exam}/files", data={"role": "handout"},
                files=[("files", ("midterm.docx", make_docx(["Q1: what is 1+1?", "Q2: what is 2+2?"]), "application/octet-stream"))])
    client.post(f"/api/admin/assignments/{exam}/generate")
    wait_generated(client, exam)
    r = client.post(f"/api/admin/assignments/{exam}/grades",
                    files=[("files", ("midterm.csv", b"NetID,Score / 15\njdoe1,11.5\nllate2,7\n", "text/csv"))])
    assert r.status_code == 200 and r.json()["students"] == 2
    assert [g["score"] for g in client.get(f"/api/admin/assignments/{exam}/grades").json()] == [
        {"score": 11.5, "out_of": 15}, {"score": 7, "out_of": 15}]

    # A regular student sees none of it yet.
    login_student(client, "Jane Doe", "jdoe1")
    assert client.get("/api/assignments").json() == [] and client.get("/api/profile").json()["homework"] == []
    assert client.get(f"/api/assignments/{aid}").status_code == 404

    # Jane's account made a test account: everything, as it will look after release, marked as not public yet.
    client.post("/api/logout")
    staff_login(client)
    jane = next(s for s in client.get("/api/admin/students").json()["students"] if s["student_no"] == "jdoe1")
    client.patch(f"/api/admin/students/{jane['id']}", json={"preview": True})
    assert next(s for s in client.get("/api/admin/students").json()["students"] if s["student_no"] == "jdoe1")["preview"]
    login_student(client, "Jane Doe", "jdoe1")
    listing = client.get("/api/assignments").json()
    assert [(a["title"], a["visible"]) for a in listing] == [("Homework 3", False), ("Midterm", False)]
    view = client.get(f"/api/assignments/{aid}").json()
    assert view["preview"] and not view["visible"] and view["parts"][0]["feedback"].startswith("## Summary")
    assert all(q["answer"] for q in client.get(f"/api/assignments/{exam}").json()["questions"])
    status, _ = chat(client, "why?", assignment={"id": aid})
    assert status == 200
    page = client.get("/api/profile").json()
    assert page["preview"]
    assert [(h["title"], h["kind"], h["score"], h["visible_to_students"]) for h in page["homework"]] == [
        ("Homework 3", "homework", {"score": 17, "out_of": 20}, False), ("Midterm", "exam", {"score": 11.5, "out_of": 15}, False)]

    # Lilian, a regular student, still sees nothing, even once the midterm is visible but its answers aren't released.
    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{exam}", json={"visible": True})
    login_student(client, "Lilian Late", "llate2")
    assert [(h["title"], h["score"]) for h in client.get("/api/profile").json()["homework"]] == [("Midterm", None)]
    client.post("/api/logout")
    staff_login(client)
    client.patch(f"/api/admin/assignments/{exam}", json={"released": True})
    login_student(client, "Lilian Late", "llate2")
    assert client.get("/api/profile").json()["homework"][0]["score"] == {"score": 7, "out_of": 15}


def test_comments_beside_the_code_follow_the_feedback(client, fake_model):
    aid, _ = setup_homework(client)
    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)
    sub = client.get(f"/api/admin/assignments/{aid}/submissions").json()["submissions"][0]
    assert client.get(f"/api/admin/submissions/{sub['id']}").json()["annotations"] == [
        {"n": 2, "mark": "⚠️", "text": "Use 100 trees here."}]

    # The TA edits the feedback: the comments are made again from the new text. It takes no points off anywhere
    # (no ❌ or ⚠️), so a comment can only be a tip, whatever the model says.
    calls = len(fake_model)
    edited = "## Summary\nAll correct.\n## Section by section\n✅ Forest (10 points)\n- Tip: check the tree count."
    assert client.put(f"/api/admin/submissions/{sub['id']}/feedback", json={"text": edited}).status_code == 200
    wait_generated(client, aid)
    assert len(fake_model) == calls + 1 and "check the tree count." in fake_model[-1] and "margin comments" in fake_model[-1]
    assert client.get(f"/api/admin/submissions/{sub['id']}").json()["annotations"] == [
        {"n": 2, "mark": "💡", "text": "Use 100 trees here."}]

    # Feedback written before comments existed gets them on the next "Write AI feedback", without being rewritten.
    from app import db
    with db.get_conn() as conn:
        conn.execute("UPDATE submissions SET annotations = NULL WHERE assignment_id = ?", (aid,))
    calls = len(fake_model)
    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)
    assert len(fake_model) == calls + 2 and all("margin comments" in p for p in fake_model[-2:])
    assert client.get(f"/api/admin/submissions/{sub['id']}").json()["feedback"] == edited

    # "Remake code comments": only the comments are made again, for every submission.
    calls = len(fake_model)
    assert client.post(f"/api/admin/assignments/{aid}/remake-comments").json()["started"]
    wait_generated(client, aid)
    assert len(fake_model) == calls + 2 and all("margin comments" in p for p in fake_model[-2:])
    assert client.get(f"/api/admin/submissions/{sub['id']}").json()["feedback"] == edited


def test_margin_comments_are_checked():
    from app.assignments import parse_annotations
    reply = ('Here you go:\n```json\n{"comments": [{"cell": 30, "mark": "❌", "text": "X_test  comes from the\\n training set."},'
             '{"cell": 3, "mark": "💡", "text": "a markdown cell"}, {"cell": 31, "mark": "!!", "text": "unknown mark"},'
             '{"cell": "x", "mark": "⚠️", "text": "no cell"}, {"cell": 31, "mark": "✗", "text": ""}]}\n```')
    assert parse_annotations(reply, {30, 31}) == [{"n": 30, "mark": "❌", "text": "X_test comes from the training set."}]
    assert parse_annotations("Sorry, I can't.", {1}) == [] and parse_annotations("{not json}", {1}) == []
    # "no comments" said by the model is a list; an empty or garbled reply isn't one (it's asked for again)
    from app.assignments import comment_list
    assert comment_list('{"comments": []}') == [] and comment_list("") is None and comment_list('{"notes": []}') is None


def test_comments_are_asked_for_again_when_the_reply_is_empty(client, fake_model, monkeypatch):
    """A model that reasons first can use its whole reply on that and return nothing. Comments are asked for without
    reasoning; an empty reply is asked for once more; and two empty replies leave the comments unmade, not "none",
    so the next "Write AI feedback" makes them."""
    from app import llm
    aid, _ = setup_homework(client)
    fake = llm.complete                          # the fixture's model
    efforts, asked = [], {}
    mode = {"empty": "always"}

    async def flaky(model, messages, max_tokens, reasoning_effort=None):
        prompt = messages[-1]["content"]
        if "margin comments" in prompt:
            efforts.append(reasoning_effort)
            asked[prompt] = asked.get(prompt, 0) + 1
            if mode["empty"] == "always" or (mode["empty"] == "first" and asked[prompt] == 1):
                return "", {"cost": 0.0001}
        return await fake(model, messages, max_tokens, reasoning_effort)

    monkeypatch.setattr(llm, "complete", flaky)
    client.post(f"/api/admin/assignments/{aid}/generate")
    wait_generated(client, aid)
    subs = client.get(f"/api/admin/assignments/{aid}/submissions").json()["submissions"]
    assert subs and all(client.get(f"/api/admin/submissions/{s['id']}").json()["annotations"] is None for s in subs)
    assert len(efforts) == 2 * len(subs) and set(efforts) == {"off"}         # asked twice each, never reasoning
    assert all(s["feedback_state"] == "done" for s in subs)                  # the feedback itself is fine

    mode["empty"], asked = "first", {}
    client.post(f"/api/admin/assignments/{aid}/generate")                     # empty once, then the comments
    wait_generated(client, aid)
    sub = client.get(f"/api/admin/assignments/{aid}/submissions").json()["submissions"][0]
    assert client.get(f"/api/admin/submissions/{sub['id']}").json()["annotations"] == [
        {"n": 2, "mark": "⚠️", "text": "Use 100 trees here."}]
    assert set(efforts) == {"off"}


def test_a_heading_that_ran_into_the_text_is_repaired():
    from app.assignments import tidy_markdown
    assert tidy_markdown("## SummaryStrong work: you loaded the data.") == "## Summary\n\nStrong work: you loaded the data."
    assert tidy_markdown("## Section by sectionYour first cell…") == "## Section by section\n\nYour first cell…"
    assert tidy_markdown("## Summary\nAlready fine.") == "## Summary\nAlready fine."
    for kept in ("### Use PCA to reduce dimensionality, preserving 95% of explained variance (10 points) — ✅",
                 "### Randomized hyperparameter search with RandomizedSearchCV (20 points) ✅",
                 "## Summary: a good attempt"):
        assert tidy_markdown(kept) == kept
