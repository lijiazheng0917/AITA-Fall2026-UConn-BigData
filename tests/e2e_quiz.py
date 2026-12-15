"""Browser check of Quiz me (not run by pytest; needs playwright and Chrome).

    .venv/bin/python tests/e2e_quiz.py

A student takes a concepts quiz (multiple choice and a short answer), redoes what they missed, asks the AI about a
question and marks one 👎; then a code quiz, whose code the browser runs first (the demo quiz has one question with
a wrong output, which must be dropped): "what does this print?", a task whose checks fail and then pass, and one
whose solution they look at. "Quiz me on Week 1" in Lectures, five tabs on a phone, and the course staff's view.
"""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from e2e_browser import BASE, PASSWORD, SHOTS, start_server, student_login  # noqa: E402
from test_backend import NOTEBOOK, make_pdf  # noqa: E402
from test_quiz import TORCH_NOTEBOOK  # noqa: E402

DECOYS = {"Lighthouse", "Saxophone", "Volcano", "Zebra"}       # the demo quiz's wrong options (see quiz.py)
OUTPUTS = [("axis=0", "[3 5 7]"), ("a * 2", "[2 4 6]\n(3,)"), ("sum(range(4))", "6"), ("len('data')", "4"),
           ("np.zeros", "(2, 3)"), ("[::-1]", "[3, 2, 1]"), ("split", "['a', 'b', 'c']")]
SOLUTIONS = {"double": "import numpy as np\n\ndef double(x):\n    return x * 2", "total": "def total(values):\n    return sum(values)",
             "square": "def square(n):\n    return n ** 2"}


def course_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Week-01/intro.pdf", make_pdf(["Linear regression minimizes squared error", "Overfitting and regularization"]))
        zf.writestr("Week-01/lecture02.ipynb", json.dumps(NOTEBOOK))
        zf.writestr("Week-09/rnn.ipynb", json.dumps(TORCH_NOTEBOOK))
    return buf.getvalue()


def current(page):
    return page.locator(".quiz-card").first


def main() -> int:
    SHOTS.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="aita-e2e-quiz-"))
    server = start_server(work / "data")
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
            page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
            page.on("dialog", lambda d: d.accept())
            shot = lambda name: page.screenshot(path=str(SHOTS / f"{name}.png"))  # noqa: E731

            # ---- the course staff upload two weeks of materials and add a student
            page.goto(BASE + "/?role=staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            r = page.request.post(BASE + "/api/admin/materials", multipart={
                "files": {"name": "course.zip", "mimeType": "application/zip", "buffer": course_zip()}})
            assert r.ok, r.text()
            for _ in range(200):
                status = page.request.get(BASE + "/api/admin/materials").json()["index"]
                if not status["building"] and status["state"] == "ready" and status["chunks"]:
                    break
                time.sleep(0.05)
            assert page.request.post(BASE + "/api/admin/students", data={"name": "Jane Doe", "student_no": "jdoe1"}).ok
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            student_login(page, "jdoe1")

            # ---- Quiz me: the fifth tab; topics on the left
            tabs = page.locator(".tabs.boxed button")
            expect(tabs).to_have_count(5)
            expect(tabs.nth(4)).to_have_text("Quiz me")
            tabs.nth(4).click()
            topics = page.locator("#quiz-list .deck-item")
            expect(topics).to_have_count(3)
            expect(topics.nth(0)).to_contain_text("Final review")
            expect(topics.nth(1)).to_contain_text("Week 1")
            topics.nth(2).click()                                      # Week 9: PyTorch only, so no code quiz
            expect(page.locator(".quiz-head h2")).to_have_text("Week 9")
            expect(page.locator(".quiz-kind").nth(1)).to_be_disabled()
            expect(page.locator(".quiz-kind").nth(1)).to_contain_text("PyTorch")
            topics.nth(1).click()
            expect(page.locator(".quiz-head h2")).to_have_text("Week 1")
            expect(page.locator(".quiz-kind.active")).to_contain_text("Concepts")
            shot("50-quiz-start")

            # ---- a concepts quiz: 4 multiple choice, 1 short answer
            page.click("#quiz-start")
            expect(page.locator(".quiz-qno")).to_contain_text("Question 1 of 5", timeout=15000)
            expect(page.locator(".quiz-dot")).to_have_count(5)
            wrong_done = rated = asked = False
            for i in range(5):
                card = current(page)
                expect(card.locator(".quiz-qno")).to_contain_text(f"Question {i + 1} of 5")
                if card.locator(".quiz-option").count():
                    options = card.locator(".quiz-option")
                    texts = [options.nth(k).locator(".quiz-option-text").inner_text().strip() for k in range(options.count())]
                    right = next(k for k, t in enumerate(texts) if t not in DECOYS)
                    pick = right if wrong_done else next(k for k, t in enumerate(texts) if t in DECOYS)
                    options.nth(pick).click()
                    verdict = card.locator(".quiz-verdict")
                    expect(verdict).to_have_text("✅ Right" if wrong_done else "❌ Not quite")
                    expect(options.nth(right)).to_have_class(re.compile(r"\bright\b"))
                    if not wrong_done:
                        expect(options.nth(pick)).to_have_class(re.compile(r"\bwrong\b"))
                        shot("51-quiz-wrong-choice")
                        wrong_done = True
                else:
                    expect(card.locator(".quiz-type")).to_have_text("Short answer")
                    card.locator("textarea").fill("Linear regression minimizes squared error; overfitting and "
                                                  "regularization; data cleaning, handling missing values with pandas")
                    card.locator("button:has-text('Submit')").click()
                    expect(card.locator(".quiz-verdict")).to_have_text("✅ Right", timeout=10000)
                    expect(card.locator(".quiz-reveal")).to_contain_text("A full answer")
                expect(card.locator(".quiz-reveal .sources")).to_contain_text("Where this comes from")
                if not rated:                                          # 👎 on the first question, with a note
                    card.locator(".rate-btn[aria-label='Wrong or not helpful']").click()
                    card.locator(".rating-form textarea").fill("Two of the options look right")
                    card.locator(".rating-form button:has-text('Send')").click()
                    expect(card.locator(".rating-thanks")).to_contain_text("course staff")
                    rated = True
                if not asked and i == 1:
                    card.locator(".quiz-chat summary").click()
                    card.get_by_text("Give me a similar question", exact=True).click()
                    expect(card.locator(".quiz-chat .assistant .rating")).to_have_count(1)
                    card.get_by_role("textbox", name="Follow-up question").fill("Can I have a hint?")
                    card.get_by_role("textbox", name="Follow-up question").press("Enter")
                    expect(card.locator(".quiz-chat .assistant .rating")).to_have_count(2)
                    page.locator(".quiz-dot").nth(0).click()
                    current(page).locator(".quiz-chat summary").click()
                    expect(current(page).locator(".quiz-chat-log")).to_be_empty()
                    page.locator(".quiz-dot").nth(1).click()
                    current(page).locator(".quiz-chat summary").click()
                    expect(current(page).locator(".quiz-chat .assistant .rating")).to_have_count(2)
                    expect(current(page).locator(".quiz-chat-log")).to_contain_text("Can I have a hint?")
                    expect(current(page).locator(".quiz-chat .slide-chat-form")).to_be_in_viewport()
                    shot("51b-quiz-chat")
                    desktop = page.viewport_size
                    page.set_viewport_size({"width": 390, "height": 844})
                    panel = current(page).locator(".quiz-chat")
                    panel.scroll_into_view_if_needed()
                    assert panel.evaluate("e => e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().right <= innerWidth")
                    shot("51c-quiz-chat-phone")
                    page.set_viewport_size(desktop)
                    asked = True
                page.click("#quiz-next")
            expect(page.locator(".quiz-score")).to_have_text("4 / 5")
            expect(page.locator(".quiz-summary")).to_contain_text("Have another look")
            expect(page.locator(".quiz-review")).to_contain_text("What to review")
            expect(page.locator("#quiz-list .deck-item.active")).to_contain_text("4/5 right")
            shot("52-quiz-summary")
            page.click("button:has-text('Redo the one you missed')")   # just the missed one, options reshuffled
            expect(page.locator(".quiz-qno")).to_contain_text("Question 1 of 1")
            expect(page.locator(".quiz-where")).to_contain_text("redo")
            card = current(page)
            texts = [t.strip() for t in card.locator(".quiz-option-text").all_inner_texts()]
            card.locator(".quiz-option").nth(next(k for k, t in enumerate(texts) if t not in DECOYS)).click()
            expect(card.locator(".quiz-verdict")).to_have_text("✅ Right")
            page.click("#quiz-next")
            expect(page.locator(".quiz-score")).to_have_text("1 / 1")
            expect(page.locator(".quiz-summary")).to_contain_text("All right")

            # ---- a code quiz: the browser runs its code first
            page.locator("#quiz-list .deck-item", has_text="Final review").click()
            page.locator(".quiz-kind", has_text="Code").click()
            page.click("#quiz-start")
            expect(page.locator(".quiz-busy-title")).to_have_text(re.compile("Writing your code questions|Checking that the code runs"))
            expect(page.locator(".quiz-qno")).to_contain_text("of 5", timeout=120000)
            assert "2 ** 10" not in page.locator("#quiz-main").inner_text()
            types = []
            for i in range(5):
                card = current(page)
                kind = card.locator(".quiz-type").inner_text()
                types.append(kind)
                if kind == "What does this print?":
                    code = card.locator("pre.quiz-code").inner_text()
                    prediction = next(out for key, out in OUTPUTS if key in code)
                    card.locator("textarea").fill(prediction.replace(" ", "  "))     # spacing doesn't matter
                    card.locator("button:has-text('Check')").click()
                    expect(card.locator(".quiz-verdict")).to_have_text("✅ Right", timeout=20000)
                    expect(card.locator(".quiz-compare")).to_contain_text("What it prints")
                    if "axis=0" in code:
                        shot("53-quiz-output")
                else:
                    task = card.locator(".quiz-question").inner_text()
                    name = next(n for n in SOLUTIONS if f"{n}(" in task)
                    if name == "total":                                # gives up and looks at the solution
                        card.locator("button:has-text('Show the solution')").click()
                        expect(card.locator(".quiz-verdict")).to_have_text("❌ Not quite")
                        expect(card.locator(".quiz-solution")).to_contain_text("sum(values)")
                    else:
                        card.locator("button:has-text('Run checks')").click()     # the starter fails the checks
                        expect(card.locator(".quiz-run-fail")).to_be_visible(timeout=30000)
                        expect(card.locator(".quiz-run .out-error")).to_contain_text("Error")
                        card.locator(".quiz-editor .CodeMirror").evaluate("(e, code) => e.CodeMirror.setValue(code)", SOLUTIONS[name])
                        card.locator("button:has-text('Run checks')").click()
                        expect(card.locator(".quiz-verdict")).to_have_text("✅ Right", timeout=30000)
                        shot("54-quiz-write")
                page.click("#quiz-next")
            assert types.count("What does this print?") == 3 and types.count("Complete the code") == 2, types
            expect(page.locator(".quiz-score")).to_have_text(re.compile(r"^[34] / 5$"))

            # "Open in Python practice" from a question: its code goes into a new cell there
            page.locator(".quiz-sum-row").first.click()
            card = current(page)
            card.locator("button:has-text('Open in Python practice')").click()
            expect(page.locator("#practice-view")).to_be_visible()
            expect(page.locator("#cells")).to_contain_text(re.compile(r"print"), timeout=15000)

            # ---- "Quiz me on Week 1" in Lectures
            page.locator(".tabs button[data-view=lectures]").click()
            button = page.locator("#slide-quiz")
            expect(button).to_have_text("Quiz me on Week 1")
            button.click()
            expect(page.locator("#quiz-view")).to_be_visible()
            expect(page.locator(".quiz-head h2")).to_have_text("Week 1")

            # ---- a phone: the five tabs in two rows, and the quiz still works
            page.set_viewport_size({"width": 390, "height": 844})
            boxes = [tabs.nth(k).bounding_box() for k in range(5)]
            assert len({round(b["y"]) for b in boxes[:3]}) == 1 and len({round(b["y"]) for b in boxes[3:]}) == 1, boxes
            assert boxes[3]["y"] > boxes[0]["y"] and all(b["x"] >= 0 and b["x"] + b["width"] <= 390 for b in boxes), boxes
            shot("55-quiz-phone")
            page.set_viewport_size({"width": 1280, "height": 900})

            # ---- dark mode
            page.click("#app-view .theme-toggle")
            page.locator("#quiz-list .deck-item", has_text="Final review").nth(0).click()
            page.locator(".quiz-kind", has_text="Concepts").click()
            page.click("#quiz-start")
            expect(page.locator(".quiz-qno")).to_contain_text("Question 1 of 5", timeout=15000)
            card = current(page)
            if card.locator(".quiz-option").count():
                card.locator(".quiz-option").first.click()
                expect(card.locator(".quiz-verdict")).to_be_visible()
            shot("56-quiz-dark")
            page.click("#app-view .theme-toggle")

            # ---- the course staff: who took which quiz, how they did, what they marked 👎
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            page.click("#role-staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            expect(page.locator(".stat", has_text="Quizzes taken")).to_contain_text("4")
            page.click("#admin-tabs button[data-tab=quizzes]")
            expect(page.locator(".panel", has_text="Quizzes by topic")).to_contain_text("Week 1")
            expect(page.locator(".panel", has_text="Questions marked 👎")).to_contain_text("Two of the options look right")
            rows = page.locator(".panel", has_text="All quizzes").locator("tbody tr")
            expect(rows).to_have_count(4)
            shot("57-admin-quizzes")
            rows.last.click()                                          # the first concepts quiz
            expect(page.locator(".quiz-admin-q")).to_have_count(5)
            expect(page.locator(".panel").first).to_contain_text("Jane Doe (jdoe1)")
            expect(page.locator(".quiz-admin-q").first).to_contain_text(re.compile("Right|Not quite"))
            shot("58-admin-quiz")
            browser.close()
    finally:
        server.kill()
        output = server.stdout.read().decode(errors="replace") if server.stdout else ""
    errors = [line for line in output.splitlines() if "Traceback" in line or " 500 " in line]
    print(f"screenshots: {SHOTS}")
    print("browser problems:", problems or "none")
    print("server errors:", errors or "none")
    return 1 if problems or errors else 0


if __name__ == "__main__":
    sys.exit(main())
