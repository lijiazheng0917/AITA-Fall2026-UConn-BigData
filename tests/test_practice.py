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
