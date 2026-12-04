"""Images and files attached to a question: what the model is given, and what is refused."""
import base64
import io
import json
import zipfile

import pytest

from conftest import staff_login
from test_assignments import make_docx
from test_backend import add_student, login_student, make_pdf

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
NOTEBOOK = json.dumps({"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [
    {"cell_type": "markdown", "metadata": {}, "source": "# My attempt"},
    {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": "df['prices'].mean()",
     "outputs": [{"output_type": "stream", "name": "stdout", "text": "KeyError: 'prices'"}]}]}).encode()


def b64(data):
    return base64.b64encode(data).decode()


def attach(name, kind, data):
    return {"name": name, "kind": kind, "data": b64(data)}


def test_file_text_reads_the_formats_students_use():
    from app.attachments import AttachmentError, file_text

    assert "df['prices'].mean()" in file_text("hw1.ipynb", NOTEBOOK) and "KeyError" in file_text("hw1.ipynb", NOTEBOOK)
    assert "Linear regression" in file_text("notes.pdf", make_pdf(["Linear regression minimizes squared error"]))
    assert "Question one" in file_text("exam.docx", make_docx(["Question one", "Question two"]))
    assert file_text("script.py", b"import numpy as np\n") == "import numpy as np"
    assert file_text("data.csv", b"a,b\n1,2\n") == "a,b\n1,2"
    assert "the rest of the file was cut" in file_text("big.txt", b"x" * 30000)

    with pytest.raises(AttachmentError, match="can't be read here"):
        file_text("song.mp3", b"\x00\x01")
    with pytest.raises(AttachmentError, match="Couldn't read"):
        file_text("broken.ipynb", b"{not json")
    with pytest.raises(AttachmentError, match="no text I can read"):
        file_text("scan.pdf", make_pdf([""]))


def test_prepare_checks_images_and_sizes():
    from app.attachments import AttachmentError, prepare
    from app.main import AttachmentIn

    items = [AttachmentIn(**attach("plot.png", "image", PNG)), AttachmentIn(**attach("hw1.ipynb", "file", NOTEBOOK))]
    out = prepare(items)
    assert out.images == [f"data:image/png;base64,{b64(PNG)}"]
    assert out.names == ["plot.png", "hw1.ipynb"] and out.texts[0][0] == "hw1.ipynb"

    with pytest.raises(AttachmentError, match="isn't an image"):
        prepare([AttachmentIn(**attach("fake.png", "image", b"not an image"))])
    with pytest.raises(AttachmentError, match="larger than 5 MB"):
        prepare([AttachmentIn(**attach("big.png", "image", PNG + b"\x00" * (5 * 1024 * 1024)))])
    with pytest.raises(AttachmentError, match="at most 4"):
        prepare([AttachmentIn(**attach(f"{i}.png", "image", PNG)) for i in range(5)])


def test_students_can_attach_images_and_files_to_a_question(client, monkeypatch):
    from app import config, llm

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")
    seen = []

    async def fake_stream(model, messages, max_tokens, reasoning_effort=None):
        seen.append(messages[-1]["content"])
        yield llm.StreamEvent("delta", "The column is 'price', not 'prices'.")
        yield llm.StreamEvent("finish", "stop")

    async def can_see_images(model_id):
        return {"id": model_id, "architecture": {"input_modalities": ["text", "image"]}, "supported_parameters": []}

    monkeypatch.setattr(llm, "stream_chat", fake_stream)
    monkeypatch.setattr(llm, "get_model_info", can_see_images)
    staff_login(client)
    add_student(client, "Jane Doe", "jdoe1")
    login_student(client, "Jane Doe", "jdoe1")

    r = client.post("/api/chat", json={"message": "What's wrong here?", "attachments": [
        attach("error.png", "image", PNG), attach("hw1.ipynb", "file", NOTEBOOK)]})
    assert r.status_code == 200, r.text
    assert [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")][-1]["status"] == "ok"
    parts = seen[-1]
    assert parts[0]["type"] == "text" and parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "attached this file: hw1.ipynb" in parts[0]["text"] and "df['prices'].mean()" in parts[0]["text"]
    assert "attached 1 image(s)" in parts[0]["text"]

    # The conversation keeps the names, not the files.
    conv = client.get(f"/api/conversations/{client.get('/api/conversations').json()[0]['id']}").json()
    assert conv["messages"][0]["content"] == "What's wrong here?\n\n[attached: error.png, hw1.ipynb]"
    assert b64(PNG) not in json.dumps(conv)

    # A file alone: plain text, no image parts.
    client.post("/api/chat", json={"message": "And this?", "attachments": [attach("notes.txt", "file", b"hello")]})
    assert isinstance(seen[-1], str) and "attached this file: notes.txt" in seen[-1]

    bad = client.post("/api/chat", json={"message": "x", "attachments": [attach("song.mp3", "file", b"\x00")]})
    assert bad.status_code == 400 and "can't be read here" in bad.json()["detail"]


def test_images_are_refused_when_the_model_cannot_see_them(client, monkeypatch):
    from app import config, llm

    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "sk-test")

    async def text_only(model_id):
        return {"id": model_id, "architecture": {"input_modalities": ["text"]}, "supported_parameters": []}

    monkeypatch.setattr(llm, "get_model_info", text_only)
    staff_login(client)
    add_student(client, "Jane Doe", "jdoe1")
    login_student(client, "Jane Doe", "jdoe1")
    r = client.post("/api/chat", json={"message": "look", "attachments": [attach("p.png", "image", PNG)]})
    assert r.status_code == 400 and "can't read images" in r.json()["detail"]
    assert client.post("/api/chat", json={"message": "fine", "attachments": [attach("a.py", "file", b"x = 1")]}).status_code == 200


def test_zip_and_other_unsupported_files_are_refused():
    from app.attachments import AttachmentError, file_text

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hw.ipynb", NOTEBOOK)
    with pytest.raises(AttachmentError, match="can't be read here"):
        file_text("hw.zip", buf.getvalue())
