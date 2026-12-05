"""Lectures (slides + AI notes), zip uploads with folders, slide-focused questions, notebook extras."""
import io
import json
import zipfile

import pytest

from conftest import staff_login
from test_backend import add_student, chat_events, login_student, make_pdf, wait_for_index

TORCH_NB = {
    "nbformat": 4, "nbformat_minor": 5, "metadata": {},
    "cells": [{"cell_type": "code", "metadata": {}, "execution_count": 1, "outputs": [],
               "source": ["import torch\n", "import numpy as np\n", "x = torch.zeros(3)"]}],
}


def course_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CSE/Week-01/intro.pdf", make_pdf(["Welcome to Big Data", "Max pooling keeps the largest value"]))
        z.writestr("CSE/Week-09/rnn.ipynb", json.dumps(TORCH_NB))
        z.writestr("__MACOSX/CSE/Week-01/._intro.pdf", b"junk")
        z.writestr("CSE/data/points.csv", "a,b\n1,2\n")
        z.writestr("../escape.md", "# Escape\nshould stay inside the materials folder")
    return buf.getvalue()


@pytest.fixture
def with_model(monkeypatch):
    """A configured API key with fake model calls: notes, embeddings, chat."""
    from app import config, llm

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    calls = {"complete": 0, "questions": 0, "chat": []}

    async def fake_complete(model, messages, max_tokens, reasoning_effort=None):
        content = messages[-1]["content"]
        if isinstance(content, str):                     # an example question, made from the slide's notes
            calls["questions"] += 1
            page = content.split("Study notes on slide ")[1].split(" ")[0]
            return f'**Question:** "Why does slide {page} matter?"', {"cost": 0.00001}
        calls["complete"] += 1
        assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        page = content[0]["text"].split("This is slide ")[1].split(" ")[0]
        return f"**What the slide shows** — notes for slide {page}.", {"cost": 0.0001}

    async def fake_embed(texts, model, **kw):
        return [[1.0, float(len(t) % 7), 0.5] for t in texts]

    async def fake_info(model_id):
        return {"id": model_id, "architecture": {"input_modalities": ["text", "image"]}, "supported_parameters": []}

    async def fake_stream(model, messages, max_tokens, reasoning_effort=None):
        calls["chat"].append(messages)
        yield llm.StreamEvent("delta", "Because pooling picks the max [1].")
        yield llm.StreamEvent("finish", "stop")
        yield llm.StreamEvent("usage", {"cost": 0.0002})

    monkeypatch.setattr(llm, "complete", fake_complete)
    monkeypatch.setattr(llm, "embed", fake_embed)
    monkeypatch.setattr(llm, "get_model_info", fake_info)
    monkeypatch.setattr(llm, "stream_chat", fake_stream)
    return calls


def upload_zip(client):
    r = client.post("/api/admin/materials", files=[("files", ("course.zip", course_zip(), "application/zip"))])
    assert r.status_code == 200, r.text
    return r.json(), wait_for_index(client)


def test_zip_upload_keeps_folders_and_skips_junk(client):
    staff_login(client)
    body, status = upload_zip(client)
    assert sorted(body["saved"]) == ["CSE/Week-01/intro.pdf", "CSE/Week-09/rnn.ipynb", "escape.md"]
    assert any("Skipped 1 file" in m for m in body["rejected"])          # points.csv
    names = [f["name"] for f in client.get("/api/admin/materials").json()["files"]]
    assert names == ["CSE/Week-01/intro.pdf", "CSE/Week-09/rnn.ipynb", "escape.md"]

    assert client.delete("/api/admin/materials/CSE%2FWeek-09%2Frnn.ipynb").status_code == 200
    wait_for_index(client)
    from app import config
    assert not (config.MATERIALS_DIR / "CSE" / "Week-09").exists()       # emptied folder removed
    assert client.delete("/api/admin/materials/..%2F..%2Fapp.db").status_code == 404


def test_lectures_render_without_api_key(client):
    staff_login(client)
    upload_zip(client)
    decks = client.get("/api/lectures").json()
    assert [(d["path"], d["title"], d["folder"], d["pages"], d["notes"]) for d in decks] == [
        ("CSE/Week-01/intro.pdf", "intro", "CSE/Week-01", 2, 0)]
    digest = decks[0]["hash"]
    img = client.get(f"/api/slides/{digest}/2.jpg")
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg" and img.content[:2] == b"\xff\xd8"
    assert client.get(f"/api/slides/{digest}/3.jpg").status_code == 404
    # the small pictures for the list of slides: made on first request, 320 px wide, much lighter
    thumb = client.get(f"/api/slides/{digest}/thumbs/2.jpg")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"
    from PIL import Image
    assert Image.open(io.BytesIO(thumb.content)).width == 320 and len(thumb.content) < len(img.content)
    assert client.get(f"/api/slides/{digest}/thumbs/2.jpg").content == thumb.content          # kept, not remade
    assert client.get(f"/api/slides/{digest}/thumbs/3.jpg").status_code == 404
    assert client.get("/api/slides/not-a-hash/thumbs/1.jpg").status_code == 404
    assert client.get("/api/slides/not-a-hash/1.jpg").status_code == 404
    assert client.get(f"/api/slides/{digest}/notes").json() == {"pages": {}, "questions": {}}
    client.post("/api/logout")
    assert client.get(f"/api/slides/{digest}/1.jpg").status_code == 401   # slides need a sign-in


def test_slide_notes_are_written_once_and_searchable(client, with_model):
    staff_login(client)
    _, status = upload_zip(client)
    assert with_model["complete"] == 2
    deck = client.get("/api/lectures").json()[0]
    assert deck["notes"] == 2
    data = client.get(f"/api/slides/{deck['hash']}/notes").json()
    assert data["pages"]["2"].endswith("notes for slide 2.")
    assert data["questions"] == {"1": "Why does slide 1 matter?", "2": "Why does slide 2 matter?"}   # one per slide
    overview = client.get("/api/admin/overview").json()
    assert overview["notes_cost_usd"] == pytest.approx(0.00022)

    # rebuilding reuses the cached notes and questions instead of paying again
    client.post("/api/admin/reindex")
    wait_for_index(client)
    assert with_model["complete"] == 2 and with_model["questions"] == 2

    # a deck whose notes were written before example questions existed gets only the questions
    from app import slides
    path = slides.deck_dir(deck["hash"]) / "notes.json"
    old = json.loads(path.read_text())
    del old["questions"]
    path.write_text(json.dumps(old))
    assert client.get(f"/api/slides/{deck['hash']}/notes").json()["questions"] == {}
    client.post("/api/admin/reindex")
    wait_for_index(client)
    assert with_model["complete"] == 2 and with_model["questions"] == 4
    assert client.get(f"/api/slides/{deck['hash']}/notes").json()["questions"]["2"] == "Why does slide 2 matter?"

    # the notes are part of the searchable text for that page
    from app.search import index_manager
    page2 = index_manager.index.page_hits("CSE/Week-01/intro.pdf", 2)[0]
    assert "notes for slide 2" in page2.text and "Max pooling" in page2.text


def test_question_about_a_slide_pins_that_page(client, with_model):
    staff_login(client)
    upload_zip(client)
    add_student(client)
    login_student(client)
    events = chat_events_focus(client, "Why the largest value?", "CSE/Week-01/intro.pdf", 2)
    meta, done = events[0], events[-1]
    assert meta["sources"][0]["source"] == "CSE/Week-01/intro.pdf" and meta["sources"][0]["location"] == "page 2"
    assert done["status"] == "ok"
    user_turn = with_model["chat"][-1][-1]["content"]
    assert "looking at page 2 of CSE/Week-01/intro.pdf, shown as excerpt [1]" in user_turn
    conv = client.get("/api/conversations").json()[0]
    assert conv["title"].startswith("intro p.2: Why")


def test_course_material_sources_link_to_lectures_and_practice(client, with_model):
    """A course material source says where it is on the site: a lecture slide (opens in Lectures) or cells of a
    course notebook (opens in Python practice). Worked out when sources are sent, not stored, so a reopened
    conversation gets it too."""
    staff_login(client)
    upload_zip(client)
    add_student(client)
    login_student(client)
    deck = client.get("/api/lectures").json()[0]
    slide = {"type": "slide", "deck": deck["hash"], "page": 2, "title": "intro"}
    meta = chat_events_focus(client, "Why the largest value?", "CSE/Week-01/intro.pdf", 2)[0]
    assert meta["sources"][0]["link"] == slide

    conv = client.get("/api/conversations").json()[0]
    answer = client.get(f"/api/conversations/{conv['id']}").json()["messages"][-1]
    assert answer["sources"][0]["link"] == slide
    from app import db
    with db.get_conn() as conn:
        stored = conn.execute("SELECT sources FROM messages WHERE role = 'assistant'").fetchone()["sources"]
    assert '"link"' not in stored

    # a course notebook's cells are numbered as Python practice shows them, which leaves out raw cells
    from app import config
    from app.main import _with_links
    (config.MATERIALS_DIR / "CSE" / "bc.ipynb").write_text(json.dumps({
        "nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [
            {"cell_type": "markdown", "metadata": {}, "source": "# Broadcasting"},
            {"cell_type": "raw", "metadata": {}, "source": "raw text"},
            {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": "a + b"}]}))
    links = [s.get("link") for s in _with_links([
        {"n": 1, "source": "CSE/Week-09/rnn.ipynb", "location": "cell 1"},
        {"n": 2, "source": "CSE/bc.ipynb", "location": "cell 3 (Broadcasting) (cont. 1)"},
        {"n": 3, "source": "CSE/Week-01/intro.pdf", "location": "page 1 (2/2)"},
        {"n": 4, "source": "CSE/Week-01/intro.pdf", "location": "page 3"},      # past the deck's last slide
        {"n": 5, "source": "CSE/Week-01/old.pdf", "location": "page 1"},       # not (or no longer) a deck
        {"n": 6, "source": "CSE/gone.ipynb", "location": "cell 2"},            # not (or no longer) a material
        {"n": 7, "source": "escape.md", "location": "text"},                   # nowhere to open it
    ])]
    assert links[:3] == [
        {"type": "notebook", "path": "CSE/Week-09/rnn.ipynb", "title": "rnn", "cell": 1},
        {"type": "notebook", "path": "CSE/bc.ipynb", "title": "Broadcasting", "cell": 2},
        {**slide, "page": 1},
    ]
    assert links[3:] == [None] * 4
    kept = {"type": "assignment", "id": 1, "title": "Homework 1", "part": None, "cell": 4}
    assert _with_links([{"n": 1, "source": "x.ipynb", "location": "cell 9", "link": kept}])[0]["link"] == kept


def chat_events_focus(c, message, source, page):
    r = c.post("/api/chat", json={"message": message, "focus": {"source": source, "page": page}})
    assert r.status_code == 200, r.text
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


def test_notebook_flags_packages_the_browser_cannot_run(client):
    staff_login(client)
    upload_zip(client)
    nbs = client.get("/api/notebooks").json()
    assert nbs == [{"name": "CSE/Week-09/rnn.ipynb", "title": "rnn", "folder": "CSE/Week-09", "unsupported": ["PyTorch"]}]
    nb = client.get("/api/notebooks/CSE%2FWeek-09%2Frnn.ipynb").json()
    assert nb["unsupported"] == ["PyTorch"] and nb["cells"][0]["outputs"] == []


def test_example_questions_are_cleaned_up():
    from app.slides import _clean_question
    assert _clean_question('**Question:** "What does the shuffle step do?"\nmore') == "What does the shuffle step do?"
    assert _clean_question("1. Why is HDFS block size so large?") == "Why is HDFS block size so large?"
    assert _clean_question("Q: How does a combiner reduce traffic?") == "How does a combiner reduce traffic?"
    assert _clean_question("Does decoding start after \\<EOS\\>?") == "Does decoding start after <EOS>?"
    assert _clean_question("What does \\(W^l\\) map to, and why $x$?") == "What does W^l map to, and why x?"
    assert _clean_question("\n\n") == "" and _clean_question("Why?") == ""
