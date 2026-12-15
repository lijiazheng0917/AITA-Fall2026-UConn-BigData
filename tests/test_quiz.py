"""Quiz me: writing quizzes from the course materials, checking answers, the records, and the admin view."""
import io
import json
import random
import zipfile

import pytest

from conftest import staff_login
from test_backend import MARKDOWN, NOTEBOOK, add_student, login_student, make_pdf, show_budget, wait_for_index

TORCH_NOTEBOOK = {
    "nbformat": 4, "nbformat_minor": 5, "metadata": {"kernelspec": {"language": "python", "name": "python3"}},
    "cells": [{"cell_type": "markdown", "metadata": {}, "source": ["# Recurrent networks\n", "An RNN keeps a hidden state."]},
              {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": ["import torch\n", "torch.ones(2)"],
               "outputs": []}],
}


def upload_course(c):
    """Two weeks of materials, in folders as on the live site, plus a syllabus outside them."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Week-01/intro.pdf", make_pdf(["Linear regression minimizes squared error",
                                                    "Overfitting and regularization"]))
        zf.writestr("Week-01/lecture02.ipynb", json.dumps(NOTEBOOK))
        zf.writestr("Week-09/rnn.ipynb", json.dumps(TORCH_NOTEBOOK))
        zf.writestr("syllabus.md", MARKDOWN)
    r = c.post("/api/admin/materials", files=[("files", ("course.zip", buf.getvalue(), "application/zip"))])
    assert r.status_code == 200, r.text
    return wait_for_index(c)


def setup_student(c, budget=None):
    staff_login(c)
    add_student(c, budget=budget)
    upload_course(c)
    login_student(c)


def stored(quiz_id):
    """A quiz's questions as stored, answers included."""
    from app import db
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM quiz_questions WHERE quiz_id = ? ORDER BY position", (quiz_id,)).fetchall()
    return [{**dict(r), "data": json.loads(r["data"])} for r in rows]


def answer(c, quiz_id, position, **body):
    return c.post(f"/api/quizzes/{quiz_id}/questions/{position}/answer", json=body)


def check_code(c, quiz):
    """What the browser does with a new code quiz: run each question's code and report what happened. The demo quiz
    has one question whose expected output is wrong (2 ** 10 is 1024), which must be dropped."""
    results = []
    for q in quiz["questions"]:
        if q["type"] == "output":
            data = next(s["data"] for s in stored(quiz["id"]) if s["position"] == q["position"])
            real = "1024" if "2 ** 10" in q["code"] else data["expected_output"]
            results.append({"position": q["position"], "output": real})
        else:
            results.append({"position": q["position"], "solution_ok": True, "starter_fails": True})
    r = c.post(f"/api/quizzes/{quiz['id']}/checked", json={"results": results})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- checking answers

def test_predicted_output_is_compared_like_a_person_would():
    from app.quiz import same_output

    assert same_output("[[0 11]\n[4 5]]", "[[ 0 11]\n [ 4  5]]")          # NumPy's spacing doesn't matter
    assert same_output("[1. 2. 3.]", "[1. 2. 3.]") and same_output("[1.0 2 3]", "[1. 2. 3.]")
    assert same_output("['a', 'b']", "[a, b]")                            # nor quotes
    assert same_output("a 1\nb 2", "a    1\nb    2\ndtype: int64")         # a Series' dtype line may be left out
    assert same_output("a 1\nb 2\ndtype: int64", "a    1\nb    2\ndtype: int64")
    assert same_output("a 10\nb 20\n(3, 2)", "a    10\nb    20\nName: area, dtype: int64\n(3, 2)")   # anywhere
    assert same_output("Ohio 101.63\nUtah nan", "Ohio    101.633517\nUtah           NaN\ndtype: float64")
    assert same_output("0.33", "0.3333") and not same_output("3", "3.4") and not same_output("101.6", "101.7")
    assert not same_output("[1 2]", "[1 2 3]")
    assert not same_output("(3)", "(3,)")
    assert not same_output("True", "False")
    assert not same_output("", "0")


def test_questions_from_the_model_are_checked_and_tidied():
    from app.quiz import assemble, clean_question, parse_questions

    rng = random.Random(1)
    choice = clean_question({"type": "choice", "question": "Which is a loss?", "answer": "B", "sources": [2, 9, "1"],
                             "options": ["ReLU", "Cross-entropy", "Dropout", "Adam"], "explanation": "It measures error."},
                            3, rng)
    assert choice["options"][choice["answer"]] == "Cross-entropy"         # shuffled, the right one still marked
    assert sorted(choice["options"]) == sorted(["ReLU", "Cross-entropy", "Dropout", "Adam"])
    assert choice["sources"] == [2, 1]                                     # only excerpts that exist
    bad = [
        {"type": "choice", "question": "Q?", "options": ["a", "b"], "answer": 0},               # too few options
        {"type": "choice", "question": "Q?", "options": ["a", "A", "b", "c"], "answer": 0},     # the same option twice
        {"type": "choice", "question": "Q?", "options": ["a", "b", "c", "d"], "answer": 7},     # no such option
        {"type": "short", "question": "Q?", "key_points": []},
        {"type": "output", "code": "print(1)", "expected_output": "  "},
        {"type": "write", "task": "Do it", "starter": "def f(): ...", "tests": "f()", "solution": "def f(): pass"},
        {"type": "essay", "question": "Q?"}, "not even a dict",
    ]
    assert [clean_question(b, 3, rng) for b in bad] == [None] * len(bad)
    short = clean_question({"type": "short", "question": "Why?", "key_points": "- one\n- two"}, 3, rng)
    assert short["key_points"] == ["one", "two"] and short["model_answer"] == "one two"
    output = clean_question({"type": "output", "code": "```python\nprint(1 + 1)\n```", "expected_output": "2\n"}, 3, rng)
    assert output["code"] == "print(1 + 1)" and output["expected_output"] == "2"

    def q(kind, i):
        return {"type": kind, "n": i}
    concepts = assemble([q("choice", i) for i in range(6)] + [q("short", i) for i in range(3)], "concepts", 5, rng)
    assert sorted(x["type"] for x in concepts) == ["choice"] * 4 + ["short"]
    assert len(assemble([q("choice", i) for i in range(6)], "concepts", 5, rng)) == 5    # no short ones: all choice
    code = assemble([q("output", i) for i in range(7)] + [q("write", i) for i in range(5)], "code", 5, rng)
    assert [(x["type"], x["n"]) for x in code] == [("output", 0), ("write", 0), ("output", 1), ("write", 1),
                                                    ("output", 2), ("output", 3), ("output", 4), ("output", 5),
                                                    ("write", 2), ("write", 3)]
    reply = 'Sure! ```json\n{"questions": [{"type": "short", "question": "Why?", "key_points": ["k"]}]}\n```'
    assert [x["type"] for x in parse_questions(reply, "concepts", 5, 3, rng)] == ["short"]
    assert parse_questions("no JSON here", "concepts", 5, 3, rng) == []



def test_latex_in_the_models_json_survives():
    from app.quiz import _text, json_object

    # single backslashes aren't valid JSON escapes: they're read as backslashes (and \\ and \u stay as they are)
    data = json_object(r'{"x": "What does $\sigma$ do? $\\sigma$ too, and café", "y": "$\underline{a}$"}')
    assert data == {"x": "What does $\\sigma$ do? $\\sigma$ too, and café", "y": "$\\underline{a}$"}
    # escapes JSON does know turn into control characters: inside math they go back to LaTeX; elsewhere they stay
    data = json_object(r'{"x": "$\tau$, $\frac{1}{2}$ and $\beta$, $\nabla f$; then a new line:\nok"}')
    assert _text(data["x"], 500) == "$\\tau$, $\\frac{1}{2}$ and $\\beta$, $\\nabla f$; then a new line:\nok"
    assert json_object("no JSON here") is None and json_object('{"x": [1, 2') is None


def test_quizzes_are_written_without_the_models_reasoning(monkeypatch):
    import asyncio

    import httpx

    from app import llm
    from app.quiz import complete_json

    sent = []

    async def fake_post(self, url, json=None, headers=None):
        sent.append(json)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}], "usage": {"cost": 0.001}},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    asyncio.run(llm.complete("m", [], 100, reasoning_effort="off"))
    asyncio.run(llm.complete("m", [], 100, reasoning_effort="low"))
    asyncio.run(llm.complete("m", [], 100))
    assert [s.get("reasoning") for s in sent] == [{"enabled": False}, {"effort": "low"}, None]

    calls = []

    async def picky(model, messages, max_tokens, reasoning_effort=None):   # a model that can't turn reasoning off
        calls.append(reasoning_effort)
        if reasoning_effort == "off":
            raise llm.LLMError("Reasoning is mandatory for this endpoint and cannot be disabled.", 400)
        return '{"questions": []}', {"cost": 0.001}

    monkeypatch.setattr(llm, "complete", picky)
    assert asyncio.run(complete_json("m", "system", "prompt", 100))[0] == '{"questions": []}'
    assert calls == ["off", None]

    async def broken(model, messages, max_tokens, reasoning_effort=None):
        raise llm.LLMError("insufficient credits", 402)

    monkeypatch.setattr(llm, "complete", broken)
    with pytest.raises(llm.LLMError):
        asyncio.run(complete_json("m", "system", "prompt", 100))


def test_the_prompts_ask_for_exam_level_questions():
    from app.quiz import SHORT_PROMPT, write_prompt

    concepts, code = write_prompt("concepts", 5, [], []), write_prompt("code", 5, [], [])
    assert "exam level" in concepts and "List three" in concepts and "small numbers" in concepts
    assert "exam level" in code and "one to four lines" in code and "type(e).__name__" in code
    assert "never refer to \"the figure\"" in concepts and "work out in their head" in code
    assert "your own small examples" in concepts and "your own small data" in code
    assert "any correct ones count" in SHORT_PROMPT


# ---------------------------------------------------------------- topics

def test_topics_are_weeks_of_slides_and_notebooks(client):
    setup_student(client)
    scopes = client.get("/api/quiz/scopes").json()
    assert [s["id"] for s in scopes] == ["all", "Week-01", "Week-09"]       # not the syllabus outside the folders
    by_id = {s["id"]: s for s in scopes}
    assert by_id["all"]["title"] == "Final review" and by_id["all"]["code"] is True
    assert by_id["Week-01"]["title"] == "Week 1" and by_id["Week-01"]["code"] is True
    assert "intro" in by_id["Week-01"]["detail"] and "1 notebook" in by_id["Week-01"]["detail"]
    assert by_id["Week-09"]["code"] is False                                # PyTorch doesn't run in the browser
    r = client.post("/api/quizzes", json={"kind": "code", "scope": "Week-09", "size": 5})
    assert r.status_code == 400 and "concepts quiz" in r.json()["detail"]
    assert client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-42"}).status_code == 404


# ---------------------------------------------------------------- a concepts quiz

def test_a_concepts_quiz_from_start_to_finish(client):
    setup_student(client)
    quiz = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01", "size": 5}).json()
    assert quiz["state"] == "ready" and quiz["scope_title"] == "Week 1" and quiz["total"] == 5
    assert sorted(q["type"] for q in quiz["questions"]) == ["choice"] * 4 + ["short"]
    for q in quiz["questions"]:                                             # nothing gives the answers away
        assert "correct" not in q and "explanation" not in q and "model_answer" not in q and "sources" not in q
    saved = {s["position"]: s for s in stored(quiz["id"])}
    assert all(src["source"].startswith("Week-01/") for q in saved.values() for src in json.loads(q["sources"]))

    choices = [q for q in quiz["questions"] if q["type"] == "choice"]
    first, second = choices[0], choices[1]
    right = saved[first["position"]]["data"]["answer"]
    r = answer(client, quiz["id"], first["position"], answer=str(right))
    assert r.status_code == 200, r.text
    done = next(q for q in r.json()["questions"] if q["position"] == first["position"])
    assert done["verdict"] == "correct" and done["correct"] == right and done["explanation"]
    assert done["sources"][0]["link"]["type"] in ("slide", "notebook")     # what it's about opens on the site
    assert answer(client, quiz["id"], first["position"], answer="0").status_code == 409   # answered once
    wrong = (saved[second["position"]]["data"]["answer"] + 1) % 4
    assert next(q for q in answer(client, quiz["id"], second["position"], answer=str(wrong)).json()["questions"]
                if q["position"] == second["position"])["verdict"] == "incorrect"
    assert answer(client, quiz["id"], choices[2]["position"], answer="9").status_code == 400

    short = next(q for q in quiz["questions"] if q["type"] == "short")
    assert answer(client, quiz["id"], short["position"], answer="  ").status_code == 400
    key = saved[short["position"]]["data"]["key_points"][0]
    graded = next(q for q in answer(client, quiz["id"], short["position"], answer=key).json()["questions"]
                  if q["position"] == short["position"])
    assert graded["verdict"] == "correct" and "Demo mode" in graded["feedback"] and graded["model_answer"]

    for q in choices[2:]:
        r = answer(client, quiz["id"], q["position"], answer=str(saved[q["position"]]["data"]["answer"]))
    final = r.json()
    assert final["state"] == "done" and final["points"] == 4 and final["answered"] == 5 and final["finished_at"]
    listed = client.get("/api/quizzes").json()
    assert [(x["id"], x["points"], x["total"], x["missed"]) for x in listed] == [(quiz["id"], 4, 5, 1)]

    redo = client.post(f"/api/quizzes/{quiz['id']}/redo").json()           # just the one that was missed, for free
    assert redo["redo_of"] == quiz["id"] and redo["total"] == 1 and redo["state"] == "ready"
    assert redo["questions"][0]["question"] == second["question"]
    assert sorted(redo["questions"][0]["options"]) == sorted(second["options"])
    assert client.post(f"/api/quizzes/{quiz['id']}/redo").status_code == 200
    r = client.post(f"/api/quizzes/{redo['id']}/redo")
    assert r.status_code == 400                                             # nothing answered wrong there yet


# ---------------------------------------------------------------- a code quiz

def test_a_code_quiz_keeps_only_questions_whose_code_runs_as_written(client):
    setup_student(client)
    quiz = client.post("/api/quizzes", json={"kind": "code", "scope": "all", "size": 5}).json()
    assert quiz["state"] == "checking" and len(quiz["questions"]) == 10    # 5 wanted, 5 spares
    write = next(q for q in quiz["questions"] if q["type"] == "write")
    assert write["solution"] and write["tests"] and write["starter"]       # the browser needs these to check it
    first = quiz["questions"][0]
    assert answer(client, quiz["id"], first["position"], answer="x").status_code == 409   # not checked yet
    assert all(s["source"] == "Week-01/lecture02.ipynb" for s in
               (src for q in stored(quiz["id"]) for src in json.loads(q["sources"])))    # runnable notebooks only

    quiz = check_code(client, quiz)
    assert quiz["state"] == "ready" and quiz["total"] == 5
    assert sorted(q["type"] for q in quiz["questions"]) == ["output"] * 3 + ["write"] * 2
    assert not any("2 ** 10" in q.get("code", "") for q in quiz["questions"])  # its output was wrong: dropped
    assert all("solution" not in q for q in quiz["questions"])
    assert client.post(f"/api/quizzes/{quiz['id']}/checked", json={"results": []}).status_code == 409

    output = next(q for q in quiz["questions"] if q["type"] == "output" and "axis=0" in q["code"])
    r = answer(client, quiz["id"], output["position"], answer="[3  5  7]\n")
    graded = next(q for q in r.json()["questions"] if q["position"] == output["position"])
    assert graded["verdict"] == "correct" and graded["run_output"] == "[3 5 7]" and graded["explanation"]
    other = next(q for q in quiz["questions"] if q["type"] == "output" and q["position"] != output["position"])
    assert answer(client, quiz["id"], other["position"], answer="").status_code == 400
    graded = next(q for q in answer(client, quiz["id"], other["position"], answer="no idea").json()["questions"]
                  if q["position"] == other["position"])
    assert graded["verdict"] == "incorrect"

    task = next(q for q in quiz["questions"] if q["type"] == "write")
    assert answer(client, quiz["id"], task["position"], answer="def f(): pass").status_code == 400   # run it first
    graded = next(q for q in answer(client, quiz["id"], task["position"], answer="def double(x):\n    return x + x",
                                    passed=True, output="").json()["questions"] if q["position"] == task["position"])
    assert graded["verdict"] == "correct" and graded["solution"] and graded["answer"].startswith("def double")


def test_a_code_quiz_with_nothing_that_runs_says_so(client):
    setup_student(client)
    quiz = client.post("/api/quizzes", json={"kind": "code", "scope": "Week-01", "size": 5}).json()
    results = [{"position": q["position"], "error": "NameError: name 'np' is not defined"} if q["type"] == "output"
               else {"position": q["position"], "solution_ok": False, "starter_fails": True} for q in quiz["questions"]]
    r = client.post(f"/api/quizzes/{quiz['id']}/checked", json={"results": results}).json()
    assert r["total"] == 0 and "try again" in r["error"]
    assert client.get("/api/quizzes").json() == []                         # not listed: there was nothing to answer


# ---------------------------------------------------------------- who sees what, and what it costs

def test_quizzes_are_private_and_staff_can_try_them(client):
    setup_student(client)
    quiz = client.post("/api/quizzes", json={"kind": "concepts", "scope": "all", "size": 10}).json()
    assert quiz["total"] == 10 and sum(q["type"] == "short" for q in quiz["questions"]) == 3
    client.post("/api/logout")
    staff_login(client)
    add_student(client, name="John Smith", no="2024002")
    login_student(client, no="2024002")
    assert client.get(f"/api/quizzes/{quiz['id']}").status_code == 404
    assert answer(client, quiz["id"], 1, answer="0").status_code == 404
    assert client.get("/api/quizzes").json() == []
    client.post("/api/logout")
    staff_login(client)                                                     # the course staff, testing (no budget)
    mine = client.post("/api/quizzes", json={"kind": "concepts", "scope": "all", "size": 5}).json()
    assert [q["id"] for q in client.get("/api/quizzes").json()] == [mine["id"]]
    assert client.get(f"/api/quizzes/{quiz['id']}").status_code == 404


def test_writing_and_grading_cost_the_student(client, monkeypatch):
    from app import config, llm

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    prompts = []
    replies = ["Sorry, I can't help with that.", json.dumps({"questions": [
        {"type": "choice", "question": "What does regularization fight?", "answer": 1, "sources": [1],
         "options": ["Underfitting", "Overfitting", "Missing values", "Slow training"], "explanation": "It limits weights."},
        {"type": "short", "question": "Why split the data?", "key_points": ["to measure generalization"], "sources": [2]},
    ]}), json.dumps({"verdict": "partial", "feedback": "Close, but say why."})]

    async def fake_complete(model, messages, max_tokens, reasoning_effort=None):
        assert reasoning_effort == "off"                  # no reasoning first: it's slower and can use up the reply
        prompts.append(messages[-1]["content"])
        return replies.pop(0), {"prompt_tokens": 1000, "completion_tokens": 300, "cost": 0.002}

    async def no_info(model_id):
        return None

    monkeypatch.setattr(llm, "complete", fake_complete)
    monkeypatch.setattr(llm, "get_model_info", no_info)
    monkeypatch.setattr(llm, "embed", lambda *a, **k: (_ for _ in ()).throw(llm.LLMError("no embeddings")))
    staff_login(client)
    show_budget(client)
    assert client.put("/api/admin/settings", json={"slide_notes": False}).status_code == 200
    add_student(client)
    upload_course(client)
    login_student(client)

    quiz = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01", "size": 5}).json()
    assert len(prompts) == 2                               # the first reply had no questions: asked once more
    assert "Week-01/" in prompts[0] and "syllabus" not in prompts[0] and "Week-09" not in prompts[0]
    assert quiz["total"] == 2 and quiz["quota"]["spent_usd"] == pytest.approx(0.004)
    short = next(q for q in quiz["questions"] if q["type"] == "short")
    graded = answer(client, quiz["id"], short["position"], answer="So we know it works on new data.").json()
    assert "<<<\nSo we know it works on new data.\n>>>" in prompts[-1] and "to measure generalization" in prompts[-1]
    q = next(x for x in graded["questions"] if x["position"] == short["position"])
    assert q["verdict"] == "partial" and q["feedback"] == "Close, but say why." and graded["points"] == 0.5
    assert client.get("/api/me").json()["spent_usd"] == pytest.approx(0.006)

    replies.append(json.dumps({"questions": [{"type": "short", "question": "Another?", "key_points": ["k"]}]}))
    client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01", "size": 5})
    assert "already had these questions" in prompts[-1] and "What does regularization fight?" in prompts[-1]

    client.post("/api/logout")
    staff_login(client)
    overview = client.get("/api/admin/overview").json()
    assert overview["student_cost_usd"] == pytest.approx(0.008) and overview["quizzes"] == 1
    replies.extend(["nothing", "still nothing"])
    login_student(client)
    r = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01", "size": 5})
    assert r.status_code == 502 and "try again" in r.json()["detail"]
    assert client.get("/api/me").json()["spent_usd"] == pytest.approx(0.012)   # what was spent still counts
    assert client.get("/api/quizzes").json()[0]["id"] == quiz["id"] + 1       # the failed one isn't listed
    client.post("/api/logout")
    staff_login(client)
    assert client.get("/api/admin/overview").json()["student_cost_usd"] == pytest.approx(0.012)   # but it's on record
    from app import main
    assert not main.QUIZ_BUSY                                 # the lock was let go after the failure


def test_no_budget_no_new_quiz_but_answers_still_check(client):
    staff_login(client)
    add_student(client, budget=0.0)
    upload_course(client)
    from app import db
    login_student(client)
    with db.get_conn() as conn:                            # a quiz from before the budget ran out
        conn.execute("UPDATE students SET budget_usd = 5")
    quiz = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01"}).json()
    with db.get_conn() as conn:
        conn.execute("UPDATE students SET budget_usd = 0")
    r = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01"})
    assert r.status_code == 402
    choice = next(q for q in quiz["questions"] if q["type"] == "choice")
    assert answer(client, quiz["id"], choice["position"], answer="0").status_code == 200   # free to check
    short = next(q for q in quiz["questions"] if q["type"] == "short")
    assert answer(client, quiz["id"], short["position"], answer="Something").status_code == 402   # grading costs


# ---------------------------------------------------------------- votes and the admin view

def test_course_staff_see_quizzes_answers_and_votes(client):
    setup_student(client)
    quiz = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01", "size": 5}).json()
    saved = {s["position"]: s for s in stored(quiz["id"])}
    first, second = quiz["questions"][0], quiz["questions"][1]
    for q in (first, second):
        right = saved[q["position"]]["data"].get("answer")
        if q["type"] == "choice":
            answer(client, quiz["id"], q["position"], answer=str((right + 1) % 4))
        else:
            answer(client, quiz["id"], q["position"], answer="I'm not sure")
    r = client.put(f"/api/quiz-questions/{first['id']}/rating", json={"rating": -1, "note": "Two options are right"})
    assert r.status_code == 200 and r.json()["rating"] == -1
    client.post("/api/logout")
    staff_login(client)
    assert client.put(f"/api/quiz-questions/{first['id']}/rating", json={"rating": 1}).status_code == 404  # not staff's

    items = client.get("/api/admin/quizzes").json()["items"]
    assert [(i["id"], i["name"], i["answered"], i["points"]) for i in items] == [(quiz["id"], "Jane Doe", 2, 0)]
    detail = client.get(f"/api/admin/quizzes/{quiz['id']}").json()
    assert detail["name"] == "Jane Doe" and len(detail["questions"]) == 5
    seen_first = next(q for q in detail["questions"] if q["id"] == first["id"])
    assert seen_first["verdict"] == "incorrect" and seen_first["rating"] == -1 and seen_first["rating_note"]
    unanswered = detail["questions"][-1]
    assert unanswered["verdict"] is None and ("correct" in unanswered or "model_answer" in unanswered)

    summary = client.get("/api/admin/quiz-summary").json()
    assert [(t["title"], t["quizzes"], t["students"], t["answered"]) for t in summary["topics"]] == [("Week 1", 1, 1, 2)]
    assert summary["topics"][0]["average"] == 0
    assert sum(p["missed"] for p in summary["missed"]) == 2 and summary["missed"][0]["source"]["source"].startswith("Week-01/")
    assert [(x["id"], x["note"], x["seen"]) for x in summary["rated"]] == [(first["id"], "Two options are right", False)]
    assert client.get("/api/admin/overview").json()["quiz_down_new"] == 1
    assert client.put(f"/api/admin/quiz-ratings/{first['id']}/seen", json={"seen": True}).status_code == 200
    assert client.get("/api/admin/quiz-summary").json()["rated"][0]["seen"] is True
    assert client.delete(f"/api/admin/quizzes/{quiz['id']}").status_code == 200
    assert client.get("/api/admin/quizzes").json()["items"] == []
    assert stored(quiz["id"]) == []


def test_quiz_chat_is_private_graded_and_resumable(client, monkeypatch):
    from app import config, llm

    setup_student(client)
    quiz = client.post("/api/quizzes", json={"kind": "concepts", "scope": "Week-01", "size": 5}).json()
    short = next(q for q in quiz["questions"] if q["type"] == "short")
    choice = next(q for q in quiz["questions"] if q["type"] == "choice")
    url = f"/api/quiz-questions/{short['id']}/chat"
    body = {"message": "What did I miss?", "quiz_question_id": short["id"]}
    assert client.get(url).status_code == 409
    assert client.post("/api/chat", json=body).status_code == 409
    graded = answer(client, quiz["id"], short["position"], answer="My first attempt").json()
    item = next(q for q in graded["questions"] if q["id"] == short["id"])
    assert client.get(url).json() == {"id": None, "messages": []}
    points = answer(client, quiz["id"], choice["position"], answer="0").json()["points"]
    seen = []

    async def stream(model, messages, *args):
        seen.append(messages)
        yield llm.StreamEvent("delta", "Try a smaller example.")
        yield llm.StreamEvent("finish", "stop")

    async def no_info(model):
        return None

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setattr(llm, "stream_chat", stream)
    monkeypatch.setattr(llm, "get_model_info", no_info)
    assert client.post("/api/chat", json=body).status_code == 200
    cid = client.get(url).json()["id"]
    assert cid
    for extra in ({"quiz_question_id": short["id"]}, {"conversation_id": cid}):
        assert client.post("/api/chat", json={"message": "Another example?", **extra}).status_code == 200
    assert len(seen) == 3
    assert seen[-1][1]["content"] == body["message"]
    for turn in seen:
        prompt = turn[-1]["content"]
        for value in (item["question"], item["feedback"], item["model_answer"], "My first attempt"):
            assert json.dumps(value, ensure_ascii=False) in prompt
        assert item["sources"][0]["source"] in prompt
    assert len(client.get(url).json()["messages"]) == 6
    other = {**body, "quiz_question_id": choice["id"]}
    assert client.post("/api/chat", json={**other, "conversation_id": cid}).status_code == 409
    assert client.post("/api/chat", json=other).status_code == 200
    assert len(seen[-1]) == 2 and '"answer": "A"' in seen[-1][-1]["content"]
    assert client.get(f"/api/quizzes/{quiz['id']}").json()["points"] == points
    client.post("/api/logout")
    staff_login(client)
    assert client.get(f"/api/admin/conversations/{cid}").json()["title"].startswith("Quiz #")
    add_student(client, name="John Smith", no="2024002")
    login_student(client, no="2024002")
    assert client.get(url).status_code == 404
    assert client.post("/api/chat", json=body).status_code == 404
    assert client.post("/api/chat", json={"message": "Explain", "conversation_id": cid}).status_code == 404
