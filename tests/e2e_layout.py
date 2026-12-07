"""Browser check of the lists on the left of each page (not run by pytest).

    .venv/bin/python tests/e2e_layout.py

On Ask, Lectures, Assignments, Python practice and Quiz me, the list on the left can be dragged wider by its right edge,
like the AI panels on the right: the width is kept after a reload, never squeezes the middle of the page, fits a
smaller window (and comes back when the window grows), resets on a double-click, and on a phone there's no handle.
On a smaller window the AI panels stay out of the way: the practice one opens below the top bar and has its own
close button, and the assignments one goes below the homework instead of over it.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from e2e_browser import BASE, PASSWORD, SHOTS, start_server, student_login  # noqa: E402
from e2e_lectures import drag  # noqa: E402
from test_backend import NOTEBOOK, make_pdf  # noqa: E402

LIST_MAX = 480          # keep in sync with static/common.js
PAGES = [               # tab, page, its list, the room its middle column keeps (as passed to resizableList)
    ("chat", "#chat-view", "#sidebar", 420),
    ("lectures", "#lectures-view", "#deck-list", 320),
    ("assignments", "#assignments-view", "#assignment-list", 480),
    ("practice", "#practice-view", "#nb-list", 420),
    ("quiz", "#quiz-view", "#quiz-list", 420),
]


def width(page, selector: str) -> float:
    return page.locator(selector).bounding_box()["width"]


def columns(page, view: str) -> list[float]:
    """The page grid's column widths in px."""
    text = page.locator(view).evaluate("e => getComputedStyle(e).gridTemplateColumns")
    return [float(c.removesuffix("px")) for c in text.split()]


def main() -> int:
    SHOTS.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="aita-e2e-layout-"))
    (work / "roster.csv").write_text("Name,NetID\nJane Doe,jdoe1\n", encoding="utf-8")
    (work / "deck.pdf").write_bytes(make_pdf(["Gradient descent", "Learning rate"]))
    (work / "lecture02.ipynb").write_text(json.dumps(NOTEBOOK, ensure_ascii=False), encoding="utf-8")
    server = start_server(work / "data")
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
            page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type == "error" else None)

            # ---- a student, a slide deck and a course notebook, so the lists aren't empty
            page.goto(BASE + "/?role=staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            page.click("#admin-tabs button[data-tab=students]")
            page.set_input_files("input[type=file]", str(work / "roster.csv"))
            page.click("button:has-text('Import roster')")
            expect(page.locator("table.data tbody tr")).to_have_count(1)
            page.click("#admin-tabs button[data-tab=materials]")
            page.set_input_files("input[type=file]", [str(work / "deck.pdf"), str(work / "lecture02.ipynb")])
            page.click("button:has-text('Upload')")
            expect(page.locator("text=Index ready")).to_be_visible(timeout=15000)
            expect(page.locator("table.data")).to_contain_text("2 slides", timeout=15000)
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")
            student_login(page, "jdoe1")

            for tab, view, side, room in PAGES:
                page.click(f".tabs button[data-view={tab}]")
                expect(page.locator(view)).to_be_visible()
                handle = page.locator(f"{view} > .list-resizer")
                w0 = width(page, side)

                # dragging the edge widens the list, and the handle stays on the list's edge
                drag(page, handle, 150, 0)
                w1 = width(page, side)
                assert abs(w1 - w0 - 150) < 6, (tab, w0, w1)
                hb, sb = handle.bounding_box(), page.locator(side).bounding_box()
                assert abs(hb["x"] + hb["width"] / 2 - (sb["x"] + sb["width"])) < 4, (tab, hb, sb)
                page.screenshot(path=str(SHOTS / f"40-list-wider-{tab}.png"))

                # kept after a reload (the page reopens on the same tab)
                page.reload()
                expect(page.locator(view)).to_be_visible()
                page.wait_for_timeout(300)
                assert abs(width(page, side) - w1) < 3, (tab, "width not kept after a reload", width(page, side), w1)

                # as wide as it goes: capped, and the middle column keeps its room
                drag(page, handle, 2000, 0)
                cols = columns(page, view)
                assert cols[0] <= LIST_MAX + 0.5 and cols[1] >= room - 0.5, (tab, cols)

                # a double-click puts it back
                handle.dblclick()
                assert abs(width(page, side) - w0) < 3, (tab, "double-click didn't reset", width(page, side), w0)

            # ---- a smaller window: the list gives way to the notebook, and comes back when the window grows
            page.click(".tabs button[data-view=practice]")
            handle = page.locator("#practice-view > .list-resizer")
            drag(page, handle, 2000, 0)
            widest = width(page, "#nb-list")
            page.set_viewport_size({"width": 800, "height": 900})
            page.wait_for_timeout(300)
            cols = columns(page, "#practice-view")
            assert cols[0] < widest and cols[1] >= 420 - 0.5, ("small window", widest, cols)

            # ...where the AI panel opens over the notebook, below the top bar, and has its own close button
            # (it covers the "AI assistant" button that would otherwise close it)
            expect(page.locator("#code-ai")).to_be_visible()
            bar, panel = page.locator("#app-view .topbar").bounding_box(), page.locator("#code-ai").bounding_box()
            assert panel["y"] >= bar["y"] + bar["height"] - 1, (bar, panel)
            page.click("#ai-close")
            expect(page.locator("#code-ai")).to_be_hidden()
            page.click("#ai-toggle")
            expect(page.locator("#code-ai")).to_be_visible()
            page.set_viewport_size({"width": 1400, "height": 900})
            expect(page.locator("#ai-close")).to_be_hidden()          # on a wide window "AI assistant" is in reach
            page.set_viewport_size({"width": 800, "height": 900})

            # ...and on the assignments page the AI panel goes below the homework instead of over it
            page.click(".tabs button[data-view=assignments]")
            page.locator("#assignments-view").evaluate("v => v.classList.remove('no-ai')")   # as if one were open
            assert page.locator("#asg-ai").evaluate("a => getComputedStyle(a).position") != "fixed"
            main_box, panel = page.locator("#assignment-main").bounding_box(), page.locator("#asg-ai").bounding_box()
            assert panel["y"] >= main_box["y"] + main_box["height"] - 1, (main_box, panel)
            page.locator("#assignments-view").evaluate("v => v.classList.add('no-ai')")
            page.click(".tabs button[data-view=practice]")
            page.set_viewport_size({"width": 1400, "height": 900})
            page.wait_for_timeout(300)
            assert abs(width(page, "#nb-list") - widest) < 3, ("window grew back", widest, width(page, "#nb-list"))
            handle.dblclick()

            # ---- a phone: the lists stack above the page, so there's nothing to drag
            page.set_viewport_size({"width": 390, "height": 800})
            for tab, view, _side, _room in PAGES:
                page.click(f".tabs button[data-view={tab}]")
                expect(page.locator(f"{view} > .list-resizer")).to_be_hidden()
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
