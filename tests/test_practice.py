"""Python practice: each person's own saved notebooks (new ones, and edited copies of course notebooks)."""
from conftest import staff_login
from test_backend import add_student, login_student

CELLS = [{"type": "markdown", "source": "# My practice"}, {"type": "code", "source": "x = 1\nx + 1"}]


def test_students_keep_their_own_notebooks(client):
    staff_login(client)
    add_student(client, "Jane Doe", "jdoe1")
    add_student(client, "Sam Lee", "slee2")
    staff_nb = client.post("/api/practice/notebooks", json={"title": "Staff scratch", "cells": CELLS}).json()

    login_student(client, "Jane Doe", "jdoe1")
    assert client.get("/api/practice/notebooks").json() == []                      # staff notebooks aren't hers
    assert client.get(f"/api/practice/notebooks/{staff_nb['id']}").status_code == 404
    mine = client.post("/api/practice/notebooks", json={"title": "Loops", "cells": CELLS}).json()
    assert mine["title"] == "Loops" and mine["source"] is None
    full = client.get(f"/api/practice/notebooks/{mine['id']}").json()
    assert full["cells"] == CELLS and full["data_files"] == []

    # Saving: new cells and a new name.
    r = client.put(f"/api/practice/notebooks/{mine['id']}", json={"title": "Loops and lists", "cells": CELLS[:1]})
    assert r.status_code == 200 and r.json()["title"] == "Loops and lists"
    assert client.get(f"/api/practice/notebooks/{mine['id']}").json()["cells"] == CELLS[:1]

    # One saved copy per course notebook: asking again returns the same one.
    copy = client.post("/api/practice/notebooks", json={"title": "Lecture 6", "cells": CELLS, "source": "course:Week-03/lecture-6.ipynb"}).json()
    again = client.post("/api/practice/notebooks", json={"title": "Lecture 6", "cells": [], "source": "course:Week-03/lecture-6.ipynb"}).json()
    assert copy["created"] and again["id"] == copy["id"] and not again["created"]
    assert [n["title"] for n in client.get("/api/practice/notebooks").json()] == ["Lecture 6", "Loops and lists"]   # newest first

    # Data files must be the assignment's own files.
    bad = client.post("/api/practice/notebooks", json={"title": "x", "cells": [], "data_files": [{"name": "a", "url": "https://evil.test/a"}]})
    assert bad.status_code == 400
    ok = client.post("/api/practice/notebooks", json={"title": "HW", "cells": [], "source": "assignment:1:hw3-1.ipynb",
                                                       "data_files": [{"name": "letters.csv", "url": "/api/assignments/1/data/3"}]})
    assert client.get(f"/api/practice/notebooks/{ok.json()['id']}").json()["data_files"] == [{"name": "letters.csv", "url": "/api/assignments/1/data/3"}]
    too_big = client.post("/api/practice/notebooks", json={"title": "big", "cells": [{"type": "code", "source": "x" * 400_000}] * 6})
    assert too_big.status_code == 413

    # Nobody else can read, change or delete them.
    login_student(client, "Sam Lee", "slee2")
    assert client.get("/api/practice/notebooks").json() == []
    assert client.get(f"/api/practice/notebooks/{mine['id']}").status_code == 404
    assert client.put(f"/api/practice/notebooks/{mine['id']}", json={"title": "mine now"}).status_code == 404
    assert client.delete(f"/api/practice/notebooks/{mine['id']}").status_code == 404

    login_student(client, "Jane Doe", "jdoe1")
    assert client.delete(f"/api/practice/notebooks/{copy['id']}").status_code == 200
    assert len(client.get("/api/practice/notebooks").json()) == 2

    # Removing a student removes their notebooks; signed-out visitors get nothing.
    client.post("/api/logout")
    assert client.get("/api/practice/notebooks").status_code == 401
    staff_login(client)
    jane = next(s for s in client.get("/api/admin/students").json()["students"] if s["student_no"] == "jdoe1")
    client.delete(f"/api/admin/students/{jane['id']}")
    from app import db
    with db.get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM practice_notebooks WHERE student_id = ?", (jane["id"],)).fetchone()[0] == 0
    assert [n["title"] for n in client.get("/api/practice/notebooks").json()] == ["Staff scratch"]


def test_questions_about_code_send_the_selected_cell(client, monkeypatch):
    import json
    from app import config, llm
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    seen = []

    async def fake_stream(model, messages, max_tokens, reasoning_effort=None):
        seen.append(messages)
        yield llm.StreamEvent("delta", "The column is called 'price', not 'prices' [1].")
        yield llm.StreamEvent("finish", "stop")

    async def no_info(model_id):
        return None

    monkeypatch.setattr(llm, "stream_chat", fake_stream)
    monkeypatch.setattr(llm, "get_model_info", no_info)
    staff_login(client)
    add_student(client, "Jane Doe", "jdoe1")
    login_student(client, "Jane Doe", "jdoe1")
    code = {"notebook": "Loops", "notebook_id": 7, "notebook_source": None, "cell": 3,
            "code": "df['prices'].mean()", "output": "KeyError: 'prices'",
            "others": "[cell 2]\n```python\ndf = pd.read_csv('listings.csv')\n```"}
    r = client.post("/api/chat", json={"message": "Why the KeyError?", "code": code})
    assert r.status_code == 200, r.text
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    sources = events[0]["sources"]
    assert [(s["source"], s["location"]) for s in sources[:2]] == [("Your notebook: Loops", "cell 3"),
                                                                    ("Your notebook: Loops", "its other code cells")]
    # the selected cell links back to it in Python practice; the other cells are only shown
    assert sources[0]["link"] == {"type": "practice", "id": 7, "source": None, "title": "Loops", "cell": 3}
    assert "link" not in sources[1]
    prompt = seen[-1][-1]["content"]
    assert "df['prices'].mean()" in prompt and "KeyError: 'prices'" in prompt and "pd.read_csv('listings.csv')" in prompt
    assert "the cell they selected" in prompt and "Pyodide" in prompt
    assert client.get("/api/conversations").json()[0]["title"].startswith("Loops cell 3: Why the")

    # No cell selected: the notebook's code is the context.
    r = client.post("/api/chat", json={"message": "What does this notebook do?", "code": {"notebook": "Loops", "others": code["others"]}})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert (events[0]["sources"][0]["source"], events[0]["sources"][0]["location"]) == ("Your notebook: Loops", "its code")

    assert client.post("/api/chat", json={"message": "x", "code": {"code": "x" * 30000}}).status_code == 422


def test_scikit_learn_models_show_as_their_plain_repr():
    """scikit-learn's HTML drawing of a model needs Jupyter's scripts; elsewhere it only says to rerun the cell
    "in a Jupyter environment". Saved outputs like that show the plain repr; other HTML (a table) stays HTML."""
    from app.ingest import display_outputs
    model = {"output_type": "execute_result", "execution_count": 3, "metadata": {}, "data": {
        "text/html": '<style>#sk-container-id-1 {color: black;}</style><div id="sk-container-id-1" class="sk-top-container">'
                     '<div class="sk-text-repr-fallback"><pre>LinearRegression()</pre><b>In a Jupyter environment, please '
                     'rerun this cell to show the HTML representation or trust the notebook.</b></div></div>',
        "text/plain": "LinearRegression()"}}
    table = {"output_type": "execute_result", "execution_count": 4, "metadata": {}, "data": {
        "text/html": "<table><tr><td>1</td></tr></table>", "text/plain": "   a\n0  1"}}
    assert display_outputs({"outputs": [model, table]}) == [
        {"kind": "text", "data": "LinearRegression()"},
        {"kind": "html", "data": "<table><tr><td>1</td></tr></table>"},
    ]
