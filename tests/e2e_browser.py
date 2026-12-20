"""End-to-end check in a real browser (not run by pytest; needs `pip install playwright` and Chrome).

    .venv/bin/python tests/e2e_browser.py

Starts the app in demo mode on a temporary data dir, then clicks through: the day / night switch, staff login,
roster import, material upload, settings, staff test chat, student login, chat with citations, feedback, and the
Python practice area (numpy, matplotlib, errors, "ask the TA", opening a course notebook).
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from test_backend import MARKDOWN, NOTEBOOK, make_pdf  # noqa: E402

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = Path(tempfile.gettempdir()) / "aita-e2e"
PASSWORD = "e2e-staff-pass"


STUDENT_PASSWORD = "e2e-student-pass"


def student_login(page, netid: str, password: str = STUDENT_PASSWORD, shot=None) -> None:
    """Sign in on the student form; the first time, confirm the new password."""
    page.fill("#login-no", netid)
    page.fill("#login-student-password", password)
    page.click("#student-form button[type=submit]")
    page.wait_for_selector("#app-view:not(.hidden), #login-confirm-row:not(.hidden)")
    if page.locator("#login-confirm-row").is_visible():
        if shot:
            shot()
        page.fill("#login-confirm", password)
        page.click("#student-form button[type=submit]")
    page.wait_for_selector("#app-view:not(.hidden)")


def start_server(data_dir: Path) -> subprocess.Popen:
    env = {**os.environ, "DATA_DIR": str(data_dir), "ADMIN_PASSWORD": PASSWORD, "OPENROUTER_API_KEY": ""}
    proc = subprocess.Popen(
        [str(ROOT / ".venv/bin/uvicorn"), "app.main:app", "--port", str(PORT)],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    for _ in range(100):
        try:
            urllib.request.urlopen(f"{BASE}/api/config", timeout=1)
            return proc
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("server did not start:\n" + proc.stdout.read().decode())


def main() -> int:
    SHOTS.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="aita-e2e-"))
    roster = work / "roster.csv"
    roster.write_text("Last Name,First Name,Student ID,Budget\nDoe,Jane,2024001,1.5\nSmith,John,2024002,\n", encoding="utf-8")
    (work / "syllabus.md").write_text(MARKDOWN, encoding="utf-8")
    (work / "lecture02.ipynb").write_text(json.dumps(NOTEBOOK, ensure_ascii=False), encoding="utf-8")
    (work / "lecture01.pdf").write_bytes(make_pdf(["Linear regression minimizes squared error"]))
    (work / "data.csv").write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
    (work / "plot.png").write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
    (work / "torch_demo.ipynb").write_text(json.dumps({"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [
        {"cell_type": "code", "metadata": {}, "execution_count": 1, "source": ["import torch\n", "torch.ones(2)"],
         "outputs": [{"output_type": "execute_result", "execution_count": 1, "metadata": {}, "data": {"text/plain": ["tensor([1., 1.])"]}}]}]}), encoding="utf-8")

    server = start_server(work / "data")
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
            shot = lambda name: page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=False)  # noqa: E731

            # ---- staff login and admin
            page.goto(BASE + "/")
            expect(page.locator("#login-view")).to_be_visible()
            shot("01-login")

            # ---- day / night: a sun / moon in the top right corner switches it, and the choice is kept
            html = page.locator("html")
            start = html.get_attribute("data-theme")          # the computer's setting, until one is chosen
            other = "light" if start == "dark" else "dark"
            background = {"light": "rgb(246, 247, 251)", "dark": "rgb(14, 17, 22)"}
            toggle = page.locator("#login-view .theme-toggle")
            box = toggle.bounding_box()
            assert box["x"] + box["width"] > 1280 - 40 and box["y"] < 40, box
            expect(toggle).to_have_attribute("title", f"Switch to {other} mode")
            toggle.click()
            expect(html).to_have_attribute("data-theme", other)
            expect(toggle).to_have_attribute("title", f"Switch to {start} mode")
            assert page.evaluate("getComputedStyle(document.body).backgroundColor") == background[other]
            shot(f"01b-login-{other}")
            page.reload()
            expect(page.locator("#login-view")).to_be_visible()
            expect(html).to_have_attribute("data-theme", other)    # kept after a reload
            page.locator("#login-view .theme-toggle").click()
            expect(html).to_have_attribute("data-theme", start)
            assert page.evaluate("getComputedStyle(document.body).backgroundColor") == background[start]

            page.click("#role-staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            expect(page.locator(".stat-grid")).to_be_visible()
            expect(page.locator(".topbar .theme-toggle")).to_have_attribute("title", f"Switch to {other} mode")
            shot("02-admin-overview")

            page.click("#admin-tabs button[data-tab=students]")
            page.set_input_files("input[type=file]", str(roster))
            page.click("button:has-text('Import roster')")
            expect(page.locator("table.data tbody tr")).to_have_count(2)
            expect(page.locator(".warn")).to_contain_text("2 added")
            shot("03-admin-students")

            page.click("#admin-tabs button[data-tab=materials]")
            page.set_input_files("input[type=file]", [str(work / n) for n in ("syllabus.md", "lecture02.ipynb", "lecture01.pdf", "torch_demo.ipynb")])
            page.click("button:has-text('Upload')")
            expect(page.locator("text=Index ready")).to_be_visible(timeout=15000)
            expect(page.locator("table.data tbody tr")).to_have_count(4)
            expect(page.locator("table.data")).to_contain_text("1 slide, 0 with AI notes")
            shot("04-admin-materials")

            page.click("#admin-tabs button[data-tab=settings]")
            course = page.get_by_label("Course name", exact=True)
            course.fill("Intro to Machine Learning")
            # a note for the Ask page, under the example questions: what the AI can and can't see
            page.get_by_label(re.compile("Note on the Ask page")).fill(
                "**What I know**\n✅ **In it:** the lecture slides.\n❌ **Not in it:** the final exam itself.")
            page.get_by_label("Student popup after sign-in").fill(
                "Final exam review\n\nEmail [ta@example.edu](mailto:ta@example.edu) to review your answers.")
            page.click("button:has-text('Save settings')")
            expect(page.locator("#toast")).to_contain_text("Saved")
            expect(page.locator("#course-title")).to_have_text("Intro to Machine Learning")
            shot("05-admin-settings")

            # ---- staff tries the chat (no budget)
            page.click("text=Try the chat and practice area")
            page.wait_for_url(BASE + "/")
            expect(page.locator("#user-name")).to_contain_text("Course staff")
            expect(page.locator("#quota")).to_be_hidden()
            page.fill("#chat-input", "When is the midterm?")
            page.keyboard.press("Enter")
            expect(page.locator(".msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)

            # ---- student
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            student_login(page, "2024001", shot=lambda: shot("05b-first-sign-in"))
            expect(page.locator("#app-view")).to_be_visible()
            notice = page.get_by_role("dialog", name="Final exam review")
            expect(notice).to_be_visible()
            expect(notice.get_by_role("link")).to_have_attribute("href", "mailto:ta@example.edu")
            notice.get_by_role("button", name="Got it").click()
            page.reload()
            expect(page.locator("#app-view")).to_be_visible()
            expect(notice).to_be_hidden()
            corner = page.locator("#app-view .topbar .theme-toggle")          # the top right corner of the page
            box = corner.bounding_box()
            assert box["x"] + box["width"] > 1280 - 40 and box["y"] < 40, box
            expect(page.locator("#login-view .theme-toggle")).to_be_hidden()
            expect(page.locator("#quota")).to_be_hidden()   # budgets are hidden from students by default
            expect(page.locator(".welcome")).to_be_visible()
            expect(page.locator(".welcome")).not_to_contain_text("hints, not answers")
            expect(page.locator(".welcome .example-q")).to_have_count(3)
            expect(page.locator(".welcome .example-q").nth(1)).to_contain_text('"lecture01" lecture')   # the latest lecture
            note = page.locator(".welcome .examples + .welcome-note")                # the staff's note, under the examples
            expect(note.locator("strong").first).to_have_text("What I know")
            expect(note).to_contain_text("Not in it: the final exam itself.")
            assert note.inner_text().count("\n") >= 2                              # each line on a line of its own
            shot("05c-welcome-note")
            page.locator(".welcome .example-q").first.click()
            assert page.input_value("#chat-input") == "Why did I lose points on my homework?"
            page.fill("#chat-input", "Which week is the midterm exam?")
            page.click("#send-btn")
            answer = page.locator(".msg.assistant").last
            expect(answer.locator("sup.cite").first).to_be_visible(timeout=15000)
            answer.locator("sup.cite").first.click()
            expect(answer.locator("details.source[open]")).to_have_count(1)
            # the syllabus has nowhere to open, so its excerpt shows, formatted (a heading, not "# Syllabus")
            expect(answer.locator("details.source[open] .source-excerpt h1")).to_have_text("Syllabus")
            expect(page.locator(".conv-item")).to_have_count(1)
            shot("06-student-chat")

            # ---- 👍 / 👎 on an answer: a 👎 asks what was wrong; the vote is kept
            expect(page.locator("#send-btn")).to_be_enabled(timeout=15000)
            rating = answer.locator(".rating")
            rating.locator(".rate-btn[aria-label='Helpful']").click()
            expect(rating.locator(".rate-btn.on")).to_have_attribute("aria-label", "Helpful")
            expect(rating.locator(".rating-thanks")).to_have_text("Thanks!")
            rating.locator(".rate-btn[aria-label='Wrong or not helpful']").click()
            expect(rating.locator(".rating-form")).to_be_visible()
            rating.locator("label", has_text="Didn't use the course materials").click()
            rating.locator("textarea").fill("It should say week 8")
            shot("06e-answer-thumbs-down")
            rating.locator("button:has-text('Send')").click()
            expect(rating.locator(".rating-thanks")).to_have_text("Thanks, the course staff will take a look.")
            expect(rating.locator(".rating-form")).to_be_hidden()
            page.reload()
            expect(page.locator("#chat-view")).to_be_visible()
            page.locator(".conv-item", has_text="Which week").click()
            kept = page.locator("#messages .msg.assistant").first.locator(".rating")
            expect(kept.locator(".rate-btn.on")).to_have_attribute("aria-label", "Wrong or not helpful")

            # ---- attaching a file and an image to a question
            page.set_input_files("#chat-form input[type=file]", [str(work / "data.csv"), str(work / "plot.png")])
            expect(page.locator("#chat-form .chip")).to_have_count(2)
            expect(page.locator("#chat-form .chip").first).to_contain_text("data.csv")
            page.locator("#chat-form .chip").first.locator(".chip-x").click()      # remove one again
            expect(page.locator("#chat-form .chip")).to_have_count(1)
            page.fill("#chat-input", "What does this show?")
            page.click("#send-btn")
            expect(page.locator(".msg.user").last.locator(".chip")).to_contain_text("plot.png")
            expect(page.locator(".msg.assistant").last.locator(".md")).to_contain_text("Demo mode", timeout=15000)
            expect(page.locator("#chat-form .chip")).to_have_count(0)              # cleared after sending
            expect(page.locator("#send-btn")).to_be_enabled(timeout=15000)         # the answer has finished
            shot("06c-chat-attachment")

            page.click("#feedback-btn")
            page.fill("#feedback-text", "Shorter answers would be nice")
            page.check("#feedback-anon")
            page.click("#feedback-form button[type=submit]")
            expect(page.locator("#toast")).to_contain_text("Thanks")

            # ---- Lectures: slides page by page, ask about the current slide
            page.click(".tabs button[data-view=lectures]")
            expect(page.locator(".deck-item.active")).to_contain_text("lecture01")
            expect(page.locator("#slide-pos")).to_have_text("1 / 1")
            page.wait_for_function("document.querySelector('#slide-img').naturalWidth > 0")
            expect(page.locator("#slide-notes")).to_contain_text("No AI notes")
            page.fill("#slide-chat-input", "What is this slide about?")
            page.click("#slide-ask-btn")
            expect(page.locator("#slide-chat .msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            expect(page.locator("#slide-chat .slide-tag")).to_have_text("About slide 1")
            shot("06b-lectures")

            # ---- Python practice
            page.click(".tabs button[data-view=practice]")
            expect(page.locator("#py-status")).to_have_text("Python is ready", timeout=120000)
            first = page.locator(".cell").first
            first.locator(".cell-run").click()
            expect(first.locator(".out-text")).to_contain_text("array([ 0,  1,  4,  9, 16])", timeout=60000)
            expect(first.locator(".cell-state.ok")).to_contain_text("s")                # ✓ and how long it took
            expect(first.locator(".cell-count")).to_have_text("[1]")

            page.click("#py-add")
            page.keyboard.type("import matplotlib.pyplot as plt\nplt.plot([1, 2, 3], [1, 4, 9])\nplt.title('demo')\nprint('plotted')")
            page.keyboard.press("Shift+Enter")
            plot_cell = page.locator(".cell").nth(1)
            expect(plot_cell.locator("img.out-img")).to_be_visible(timeout=120000)
            expect(plot_cell.locator(".out-text")).to_contain_text("plotted")

            page.keyboard.type("import pandas as pd\nimport seaborn as sns\ndf = pd.DataFrame({'x': [1, 2], 'y': [3, 4]})\ndf")
            page.keyboard.press("Shift+Enter")
            df_cell = page.locator(".cell").nth(2)
            expect(df_cell.locator(".out-html table")).to_be_visible(timeout=120000)

            page.set_input_files("#py-upload-input", str(work / "data.csv"))
            expect(page.locator("#toast")).to_contain_text("Uploaded data.csv", timeout=30000)
            page.keyboard.type("print(pd.read_csv('data.csv').sum().tolist())\n1 / 0")
            page.keyboard.press("Shift+Enter")
            err_cell = page.locator(".cell").nth(3)
            expect(err_cell.locator(".out-text")).to_contain_text("[4, 6]", timeout=30000)
            expect(err_cell.locator(".out-error")).to_contain_text("ZeroDivisionError")
            expect(err_cell.locator(".out-error")).to_contain_text("cell")
            shot("07-practice")

            # The AI assistant beside the notebook: asking about the error sends the cell's code and output.
            err_cell.locator("button:has-text('Ask the AI TA about this error')").click()
            expect(page.locator("#code-ai")).to_be_visible()
            expect(page.locator("#ai-context")).to_contain_text("cell 4")
            expect(page.locator("#ai-input")).to_have_value("Why does this cell fail, and how do I fix it?")
            page.click("#ai-ask")
            ai_answer = page.locator("#ai-chat .msg.assistant .md").last
            expect(ai_answer).to_contain_text("Demo mode", timeout=15000)
            expect(ai_answer).to_contain_text("Your notebook: Untitled, cell 4")
            expect(page.locator("#ai-chat .slide-tag")).to_have_text("About cell 4")
            expect(page.locator("#ai-ask")).to_be_enabled(timeout=15000)         # finished, sources shown
            expect(page.locator("#ai-chat .msg.assistant .rating")).to_be_visible()   # 👍 / 👎 here too
            shot("07b-practice-ask-ai")
            ai_sources = page.locator("#ai-chat .msg.assistant").last.locator(".sources")
            page.locator(".cell").first.locator(".cell-main").click()             # another cell is selected now
            ai_sources.locator("button", has_text="Your notebook").click()
            expect(page.locator(".cell").nth(3)).to_have_class(re.compile(r"\bselected\b"))
            expect(page.locator("#ai-chat .msg.assistant")).to_have_count(1)     # the answer stays
            others = ai_sources.locator("details.source", has_text="its other code cells")
            others.locator("summary").click()
            expect(others.locator(".source-excerpt pre code").first).to_be_visible()   # code blocks, not ``` text
            page.click("#ai-new-chat")
            expect(page.locator("#ai-chat .msg")).to_have_count(0)

            err_cell.locator(".cell-main").click()
            page.click("#py-add")
            page.keyboard.type("%matplotlib inline\n%timeit sum(range(50))\nfrom IPython.display import HTML\ndisplay(pd.DataFrame({'z': [7]}))\nHTML('<b>bold</b>')")
            page.keyboard.press("Shift+Enter")
            magic_cell = page.locator(".cell").nth(4)
            expect(magic_cell.locator(".out-text").first).to_contain_text("per loop", timeout=60000)
            expect(magic_cell.locator(".out-html table")).to_be_visible()
            expect(magic_cell.locator(".out-html b")).to_have_text("bold")
            # a scikit-learn model shows as its plain repr, not the HTML that only says to rerun it in Jupyter
            page.keyboard.type("from sklearn.linear_model import LinearRegression\nLinearRegression()")
            page.keyboard.press("Shift+Enter")
            model_cell = page.locator(".cell").nth(5)
            expect(model_cell.locator(".out-text")).to_contain_text("LinearRegression()", timeout=180000)
            expect(model_cell).not_to_contain_text("In a Jupyter environment")
            page.on("dialog", lambda d: d.accept())
            # The scratch notebook was saved as she typed; it's in "My notebooks".
            expect(page.locator("#nb-save")).to_have_text("Saved", timeout=10000)
            nb_list = page.locator("#nb-list")
            expect(nb_list.locator(".deck-item.active")).to_contain_text("Untitled")
            nb_list.locator(".deck-item", has_text="Data cleaning").click()
            expect(page.locator(".md-cell")).to_contain_text("Data cleaning", timeout=10000)
            expect(page.locator(".cell .CodeMirror").first).to_contain_text("pd.read_csv")
            expect(page.locator(".saved-output")).to_contain_text("done")
            expect(page.locator("#py-banner")).to_be_hidden()
            expect(page.locator("#nb-save")).to_contain_text("saved as your own copy")
            shot("08-practice-notebook")
            nb_list.locator(".deck-item", has_text="torch_demo").click()
            expect(page.locator("#py-banner")).to_contain_text("PyTorch")
            expect(page.locator(".saved-output")).to_contain_text("tensor([1., 1.])")
            page.locator(".cell .cell-run").first.click()
            expect(page.locator(".cell .out-error").first).to_contain_text("PyTorch isn't available in the browser", timeout=60000)

            # ---- her own notebooks: new, renamed, saved; a course notebook she edits keeps her edits
            page.click("#nb-new")
            expect(page.locator("#nb-title")).to_have_value("Untitled 2")
            page.fill("#nb-title", "Loops")
            page.keyboard.press("Enter")
            expect(nb_list.locator(".deck-item.active")).to_contain_text("Loops")
            page.locator(".cell .CodeMirror").first.click()
            page.keyboard.type("total = sum(range(10))")
            # A text cell: written in Markdown, shown rendered; then moved above the code.
            page.click("#py-add-md")
            expect(page.locator(".md-edit")).to_be_visible()
            page.keyboard.type("## My notes")
            page.keyboard.press("Shift+Enter")
            expect(page.locator(".md-body h2")).to_have_text("My notes")
            md_cell = page.locator(".md-cell-wrap")
            md_cell.click()
            md_cell.locator("button[title='Move cell up']").click()
            expect(page.locator(".cell").first.locator(".md-body h2")).to_have_text("My notes")
            expect(page.locator("#nb-save")).to_have_text("Saved", timeout=10000)
            nb_list.locator(".deck-item", has_text="Data cleaning").click()
            expect(page.locator(".md-cell")).to_contain_text("Data cleaning", timeout=10000)
            page.locator(".cell .CodeMirror").first.click()
            page.keyboard.press("Control+End")
            page.keyboard.type("\n# my note")
            expect(page.locator("#nb-save")).to_have_text("Saved", timeout=10000)
            expect(nb_list.locator(".deck-item", has_text="Data cleaning")).to_contain_text("edited")
            shot("08b-practice-my-notebooks")
            page.reload()
            expect(page.locator("#practice-view")).to_be_visible()
            expect(page.locator(".cell .CodeMirror").first).to_contain_text("my note", timeout=15000)   # reopened where she was
            page.click("#nb-revert")
            expect(page.locator(".cell .CodeMirror").first).not_to_contain_text("my note")
            expect(nb_list.locator(".deck-item", has_text="Data cleaning")).not_to_contain_text("edited")
            nb_list.locator(".deck-item", has_text="Loops").click()
            expect(page.locator(".cell .CodeMirror").first).to_contain_text("total = sum(range(10))")
            expect(page.locator(".cell").first.locator(".md-body h2")).to_have_text("My notes")   # order and text kept
            page.click("#nb-delete")
            expect(nb_list.locator(".deck-item", has_text="Loops")).to_have_count(0)

            # ---- a course notebook cited in an answer opens in Python practice, at the cited cell
            page.click(".tabs button[data-view=chat]")
            page.click("#new-chat")
            page.fill("#chat-input", "How do I handle missing values with pandas dropna?")
            page.click("#send-btn")
            expect(page.locator("#send-btn")).to_be_enabled(timeout=15000)
            nb_row = page.locator("#messages .msg.assistant").last.locator(".sources button", has_text="Data cleaning")
            expect(nb_row).to_contain_text("Python practice")
            shot("06d-sources-notebook")
            nb_row.click()
            expect(page.locator("#practice-view")).to_be_visible()
            expect(nb_list.locator(".deck-item.active")).to_contain_text("Data cleaning", timeout=10000)
            expect(page.locator(".cell").first).to_have_class(re.compile(r"\bselected\b"))

            # ---- "Try it" on a Python code block in an answer: a new cell in Python practice, selected, not run
            page.click(".tabs button[data-view=chat]")
            last_answer = page.locator("#messages .msg.assistant").last
            expect(last_answer.locator("pre")).to_have_count(2)                # the code, and what it prints
            expect(last_answer.locator(".try-btn")).to_have_count(1)           # only on the Python one
            before = page.locator(".cell").count()
            last_answer.locator(".try-btn").click()
            expect(page.locator("#practice-view")).to_be_visible()
            expect(page.locator(".cell")).to_have_count(before + 1)
            new_cell = page.locator(".cell.selected")
            expect(new_cell.locator(".CodeMirror")).to_contain_text("np.arange(5) ** 2")
            expect(new_cell.locator(".out-text")).to_have_count(0)            # it isn't run for her
            expect(page.locator("#toast")).to_contain_text("Press Shift + Enter")
            first_new = page.evaluate("[...document.querySelectorAll('.cell')].findIndex((c) => c.classList.contains('selected'))")
            shot("07c-try-it")
            # from the AI panel beside the notebook: it goes below the selected cell, and the page stays
            page.fill("#ai-input", "Show me a short example")
            page.click("#ai-ask")
            expect(page.locator("#ai-ask")).to_be_enabled(timeout=15000)
            page.locator("#ai-chat .msg.assistant").last.locator(".try-btn").click()
            expect(page.locator("#practice-view")).to_be_visible()
            expect(page.locator(".cell")).to_have_count(before + 2)
            assert page.evaluate("[...document.querySelectorAll('.cell')].findIndex((c) => c.classList.contains('selected'))") == first_new + 1

            # ---- admin sees the conversation and feedback
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            page.click("#role-staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            page.click("#admin-tabs button[data-tab=conversations]")
            expect(page.locator("table.data tbody tr")).to_have_count(6)   # staff test, student chats, slide and code questions
            page.locator("table.data tbody tr", has_text="Which week").click()
            expect(page.locator(".log-msg.user").first).to_contain_text("Which week is the midterm")
            # The attached files are recorded by name only; the image itself isn't kept.
            expect(page.locator(".log-msg.user").last).to_contain_text("[attached: plot.png]")
            shot("09-admin-conversation")
            expect(page.locator(".rating-badge.down")).to_contain_text("Didn't use the course materials: It should say week 8")
            page.click("#admin-tabs button[data-tab=feedback]")
            expect(page.locator(".feedback-item:not(.rated-answer)")).to_contain_text("Anonymous")
            # the answer she marked 👎, with her reason and note; ticking "Looked at" sticks
            rated = page.locator(".rated-answer")
            expect(rated).to_have_count(1)
            expect(rated).to_contain_text("It should say week 8")
            expect(rated).to_contain_text("Which week is the midterm exam?")
            expect(page.locator("h2", has_text="Answers marked")).to_have_text("Answers marked 👎 (1, 1 new)")
            rated.locator("input[type=checkbox]").check()
            expect(rated).to_have_class(re.compile(r"\bseen\b"))
            expect(page.locator("h2", has_text="Answers marked")).to_have_text("Answers marked 👎 (1)")
            shot("09b-admin-thumbs-down")
            page.click("#admin-tabs button[data-tab=overview]")
            expect(page.locator(".stat-grid")).to_contain_text("0 / 1")
            page.click("#admin-tabs button[data-tab=feedback]")
            expect(page.locator(".rated-answer input[type=checkbox]")).to_be_checked()
            page.locator(".rated-answer button:has-text('Open the conversation')").click()
            expect(page.locator(".log-msg.user").first).to_contain_text("Which week is the midterm")

            # ---- narrow screen
            page.set_viewport_size({"width": 390, "height": 800})
            page.goto(BASE + "/")
            shot("10-mobile-login")
            browser.close()
    finally:
        server.terminate()
        log = server.communicate(timeout=10)[0].decode(errors="replace")
    server_errors = [line for line in log.splitlines() if "ERROR" in line or "Traceback" in line]
    print("screenshots:", SHOTS)
    print("browser problems:", json.dumps(problems, ensure_ascii=False, indent=1) if problems else "none")
    print("server errors:", "\n".join(server_errors) if server_errors else "none")
    return 1 if problems or server_errors else 0


if __name__ == "__main__":
    sys.exit(main())
