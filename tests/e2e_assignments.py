"""Browser check of the Assignments feature (not run by pytest; needs playwright and Chrome).

    .venv/bin/python tests/e2e_assignments.py
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from e2e_browser import BASE, PASSWORD, SHOTS, STUDENT_PASSWORD, start_server, student_login  # noqa: E402
from test_assignments import PART1, PART2, gradebook_zip, make_docx  # noqa: E402


def main() -> int:
    SHOTS.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="aita-e2e-asg-"))
    (work / "hw3-1.ipynb").write_bytes(PART1)
    (work / "hw3-2.ipynb").write_bytes(PART2)
    (work / "letters.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (work / "gradebook.zip").write_bytes(gradebook_zip())
    (work / "midterm.docx").write_bytes(make_docx(["Midterm (15 pts)", "Q1: x = [1, 33, 10], x1, x2 = np.split(x, [1])", "write x1",
                                                   "[Download the original Midterm PDF](/paper.pdf)",
                                                   "Q2: mean pooling of", [["1", "2"], ["3", "4"]]]))
    (work / "roster.csv").write_text("Name,NetID\nJane Doe,jdoe1\nLilian Late,llate2\n", encoding="utf-8")
    (work / "grades.csv").write_text("NetID,Name,Score,Notes\njdoe1,Jane Doe,18,Forest lacks n_estimators=100 (-2)\n", encoding="utf-8")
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

            # ---- staff: roster, homework, exam
            page.goto(BASE + "/?role=staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            page.click("#admin-tabs button[data-tab=students]")
            page.set_input_files("input[type=file]", str(work / "roster.csv"))
            page.click("button:has-text('Import roster')")
            expect(page.locator("table.data tbody tr")).to_have_count(2)

            page.click("#admin-tabs button[data-tab=assignments]")
            page.fill("label:has-text('Title') input", "Homework 3")
            page.click("button:has-text('Create')")
            expect(page.locator("h2", has_text="Homework 3: files")).to_be_visible()
            files_panel = page.locator("section", has=page.locator("h2", has_text="Homework 3: files"))
            files_panel.locator("input[type=file]").set_input_files([str(work / "hw3-1.ipynb"), str(work / "hw3-2.ipynb")])
            files_panel.locator("button:has-text('Upload')").click()
            expect(page.locator("text=Handout: hw3-2.ipynb")).to_be_visible()
            files_panel = page.locator("section", has=page.locator("h2", has_text="Homework 3: files"))
            files_panel.locator("select").select_option("data")
            files_panel.locator("input[type=file]").set_input_files(str(work / "letters.csv"))
            files_panel.locator("button:has-text('Upload')").click()
            expect(page.locator("text=Data file: letters.csv")).to_be_visible()

            subs_panel = page.locator("section", has=page.locator("h2", has_text="Homework 3: submissions"))
            subs_panel.locator("input[type=file]").set_input_files(str(work / "gradebook.zip"))
            subs_panel.locator("button:has-text('Import')").click()
            expect(page.locator("text=Imported 2 notebook(s) from 1 student(s).")).to_be_visible()
            expect(page.locator("text=Not on the roster (skipped): ghost9")).to_be_visible()
            expect(page.locator("text=Not submitted (1):")).to_be_visible()
            grades_panel = page.locator("section", has=page.locator("h2", has_text="Homework 3: your grades"))
            grades_panel.locator("input[type=file]").set_input_files(str(work / "grades.csv"))
            grades_panel.locator("button:has-text('Import grades')").click()
            expect(page.locator("text=Imported grades for 1 student(s)")).to_be_visible()
            expect(page.locator("tr", has_text="hw3-1.ipynb").locator("td", has_text="imported")).to_be_visible()
            page.locator("tr", has_text="hw3-1.ipynb").locator("button:has-text('View / edit')").click()
            expect(page.locator("#submission-viewer textarea").nth(1)).to_have_value(re.compile("n_estimators=100"))
            page.locator("#submission-viewer textarea").first.fill("## Summary\nNice forest. You used **RandomForestClassifier** correctly.")
            page.click("button:has-text('Save feedback')")
            expect(page.locator("#toast")).to_contain_text("Feedback saved")
            page.click("button:has-text('Close')")
            row = page.locator("tr", has_text="Homework 3").first
            row.locator("label:has-text('visible') input").check()
            expect(page.locator("#toast")).to_contain_text("visible to students")
            page.locator("tr", has_text="Homework 3").first.locator("label:has-text('feedback released') input").check()
            expect(page.locator("#toast")).to_contain_text("Released")
            shot("20-admin-homework")

            page.fill("label:has-text('Title') input", "Midterm")
            page.select_option("label:has-text('Type') select", "exam")
            page.click("button:has-text('Create')")
            exam_files = page.locator("section", has=page.locator("h2", has_text="Midterm: files"))
            exam_files.locator("input[type=file]").set_input_files(str(work / "midterm.docx"))
            exam_files.locator("button:has-text('Upload')").click()
            expect(page.locator("#toast")).to_contain_text("Found 2 questions")
            first_answer = page.locator(".log-msg textarea").first
            first_answer.fill("**Answer:** x1 = [1]")
            page.locator(".log-msg button:has-text('Save answer')").first.click()
            expect(page.locator("#toast")).to_contain_text("Saved the answer to Q1")
            page.locator("tr", has_text="Midterm").locator("label:has-text('visible') input").check()
            page.wait_for_timeout(300)
            page.locator("tr", has_text="Midterm").locator("label:has-text('answers released') input").check()
            expect(page.locator("#toast")).to_contain_text("Released")
            shot("21-admin-exam")

            # The AI would place the feedback's points beside the code; this test server has no model, so put one there.
            with sqlite3.connect(work / "data" / "app.db") as db:
                db.execute("UPDATE submissions SET annotations = ? WHERE part = 'hw3-1.ipynb' AND student_id = "
                           "(SELECT id FROM students WHERE student_no = 'jdoe1')",
                           (json.dumps([{"n": 2, "mark": "❌", "text": "Use `n_estimators=100`, as the handout asks."}]),))

            # ---- Jane submitted: her notebook with the feedback beside the code, and the AI assistant on the right
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            student_login(page, "jdoe1")
            page.click(".tabs button[data-view=assignments]")
            expect(page.locator(".deck-item", has_text="Homework 3")).to_contain_text("Submitted")
            expect(page.locator(".feedback-card").first).to_contain_text("Nice forest")
            expect(page.locator(".feedback-card").nth(1)).to_contain_text("will appear here")   # part 2 has no feedback yet
            expect(page.locator("#assignment-main")).not_to_contain_text("submitted Nov")       # no submission times
            row = page.locator(".anno-row.has-note")
            expect(row).to_have_count(1)
            expect(row.locator(".nb-code")).to_contain_text("RandomForestClassifier")
            expect(row.locator(".anno-note.err")).to_contain_text("n_estimators=100")
            expect(page.locator("#asg-ai")).to_be_visible()
            row.click()
            expect(page.locator("#asg-context")).to_contain_text("cell 2")
            page.fill("#asg-input", "Why does this need fixing?")
            page.click("#asg-ask")
            answer = page.locator("#asg-chat .msg.assistant .md").last
            expect(answer).to_contain_text("Demo mode", timeout=15000)
            expect(answer).to_contain_text("hw3-1.ipynb, cell 2")                       # that cell was sent first
            expect(page.locator("#asg-ask")).to_be_enabled(timeout=15000)               # finished, sources shown
            expect(page.locator("#asg-chat .msg.assistant .rating").last).to_be_visible()   # 👍 / 👎 here too
            shot("22-student-submitted")
            # its sources open their place on this page: the cell, and the feedback; the chat stays
            asg_sources = page.locator("#asg-chat .msg.assistant").last.locator(".sources")
            page.locator("#assignment-main").evaluate("m => m.scrollTo(0, m.scrollHeight)")
            asg_sources.locator("button", has_text="cell 2").click()
            expect(row).to_have_class(re.compile(r"\bflash-target\b"))
            asg_sources.locator("button", has_text="AI feedback").click()
            expect(page.locator(".feedback-card").first).to_have_class(re.compile(r"\bflash-target\b"))
            expect(page.locator("#asg-chat .msg.assistant")).to_have_count(1)
            page.locator(".deck-item", has_text="Midterm").click()
            expect(page.locator(".q-card").first).to_contain_text("x1 = [1]")
            expect(page.locator(".q-card").nth(1)).to_contain_text("will appear here")
            expect(page.locator(".assignment-title + .exam-download a")).to_have_attribute("href", "/paper.pdf")
            expect(page.locator(".q-card .exam-download")).to_have_count(0)
            expect(page.locator(".q-card > .exam-question + .feedback-card")).to_have_count(2)
            expect(page.locator(".q-card .exam-question table")).to_be_visible()
            assert page.locator(".q-card .exam-question").first.evaluate("e => getComputedStyle(e).borderStyle === 'solid'")
            page.locator(".q-card").first.click()
            expect(page.locator("#asg-context")).to_contain_text("Q1")
            expect(page.locator("#asg-chat .msg")).to_have_count(0)                      # a new assignment, a new chat
            page.fill("#asg-input", "Why is x1 [1]?")
            page.click("#asg-ask")
            expect(page.locator("#asg-ask")).to_be_enabled(timeout=15000)
            page.locator("#asg-chat .msg.assistant").last.locator(".sources button", has_text="Q1").click()
            expect(page.locator(".q-card").first).to_have_class(re.compile(r"\bflash-target\b"))

            # ---- on "Ask", her own homework cited in an answer opens in Assignments, at that cell
            page.click(".tabs button[data-view=chat]")
            page.fill("#chat-input", "Is my RandomForestClassifier code right?")
            page.click("#send-btn")
            expect(page.locator("#send-btn")).to_be_enabled(timeout=15000)
            own = page.locator("#messages .msg.assistant").last.locator(".sources button", has_text="your submission").first
            expect(own).to_contain_text("Assignments")
            shot("25-sources-own-homework")
            own.click()
            expect(page.locator("#assignments-view")).to_be_visible()
            expect(page.locator(".deck-item.active")).to_contain_text("Homework 3")
            expect(page.locator(".anno-row.flash-target")).to_have_count(1)

            # ---- her own page: homework and score, what she has spent, her password
            page.click("#user-name")
            expect(page.locator("#profile-view")).to_be_visible()
            expect(page.locator("#profile-main h1")).to_have_text("Jane Doe")
            hw_row = page.locator("#profile-main tr", has_text="Homework 3")
            expect(hw_row).to_contain_text("18")
            expect(page.locator("#profile-main")).to_contain_text("Your TA is paying for you. You're welcome!")
            shot("24-student-page")
            hw_row.locator("button").click()
            expect(page.locator("#assignments-view")).to_be_visible()
            expect(page.locator(".deck-item.active")).to_contain_text("Homework 3")
            page.click("#user-name")
            form = page.locator(".password-form")
            form.locator("input").nth(0).fill(STUDENT_PASSWORD)
            form.locator("input").nth(1).fill("new-e2e-pass-2")
            form.locator("input").nth(2).fill("new-e2e-pass-2")
            form.locator("button[type=submit]").click()
            expect(page.locator(".password-form .ok-text")).to_contain_text("Password changed")

            # ---- Lilian didn't submit: handout only, no help
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            student_login(page, "llate2")
            page.click(".tabs button[data-view=assignments]")
            expect(page.locator(".deck-item", has_text="Homework 3")).to_contain_text("Not submitted")
            expect(page.locator(".notice-panel")).to_contain_text("only the original assignment")
            expect(page.locator(".nb-code").first).to_contain_text("TODO")
            expect(page.locator("#asg-ai")).to_be_hidden()                              # no AI help for non-submitters
            expect(page.locator(".feedback-card")).to_have_count(0)
            shot("23-student-not-submitted")
            page.locator("button:has-text('Open in Python practice')").first.click()
            expect(page.locator("#practice-view")).to_be_visible()
            expect(page.locator(".md-cell")).to_contain_text("ensembles", timeout=10000)
            expect(page.locator("#py-status")).to_have_text("Python is ready", timeout=120000)
            expect(page.locator("#toast")).to_contain_text("Uploaded letters.csv", timeout=30000)
            browser.close()
    finally:
        server.terminate()
        log = server.communicate(timeout=10)[0].decode(errors="replace")
    server_errors = [line for line in log.splitlines() if "ERROR" in line or "Traceback" in line]
    print("browser problems:", problems or "none")
    print("server errors:", "\n".join(server_errors) if server_errors else "none")
    return 1 if problems or server_errors else 0


if __name__ == "__main__":
    sys.exit(main())
