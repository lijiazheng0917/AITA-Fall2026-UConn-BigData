"""Browser check of the slide Q&A panel: a fresh chat per slide, "New chat", and resizing (not run by pytest).

    .venv/bin/python tests/e2e_lectures.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from e2e_browser import BASE, PASSWORD, SHOTS, start_server, student_login  # noqa: E402
from test_backend import make_pdf  # noqa: E402


def drag(page, handle, dx: int, dy: int) -> None:
    box = handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + dx / 2, y + dy / 2, steps=4)
    page.mouse.move(x + dx, y + dy, steps=4)
    page.mouse.up()


def main() -> int:
    SHOTS.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="aita-e2e-lec-"))
    (work / "roster.csv").write_text("Name,NetID\nJane Doe,jdoe1\n", encoding="utf-8")
    (work / "deck.pdf").write_bytes(make_pdf([     # long enough to be indexed, and sharing words so answers cite several
        "Gradient descent takes a step downhill along the gradient",
        "The learning rate sets how big each gradient descent step is",
        "Momentum lets gradient descent remember its previous step",
    ]))
    server = start_server(work / "data")
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
            page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type == "error" else None)

            page.goto(BASE + "/?role=staff")
            page.fill("#login-password", PASSWORD)
            page.click("#staff-form button[type=submit]")
            page.wait_for_url(BASE + "/admin")
            page.click("#admin-tabs button[data-tab=students]")
            page.set_input_files("input[type=file]", str(work / "roster.csv"))
            page.click("button:has-text('Import roster')")
            expect(page.locator("table.data tbody tr")).to_have_count(1)
            page.click("#admin-tabs button[data-tab=materials]")
            page.set_input_files("input[type=file]", str(work / "deck.pdf"))
            page.click("button:has-text('Upload')")
            expect(page.locator("text=Index ready")).to_be_visible(timeout=15000)
            expect(page.locator("table.data")).to_contain_text("3 slides", timeout=15000)   # the deck is processed
            page.click("#logout-btn")
            page.wait_for_url(BASE + "/")

            student_login(page, "jdoe1")
            page.click(".tabs button[data-view=lectures]")
            expect(page.locator("#slide-pos")).to_have_text("1 / 3")

            # ---- the list of slides beside the slide: click one to go there; it can be hidden, and that's kept
            thumbs = page.locator("#slide-thumbs .slide-thumb")
            expect(thumbs).to_have_count(3)
            page.wait_for_function("() => [...document.querySelectorAll('#slide-thumbs img')].every((i) => i.naturalWidth > 0)")
            thumbs.nth(2).click()
            expect(page.locator("#slide-pos")).to_have_text("3 / 3")
            expect(page.locator("#slide-thumbs .slide-thumb.active")).to_have_attribute("data-page", "3")
            page.keyboard.press("ArrowLeft")
            expect(page.locator("#slide-thumbs .slide-thumb.active")).to_have_attribute("data-page", "2")
            assert page.evaluate("document.activeElement.dataset.page") == "2"        # focus moved with the page
            page.screenshot(path=str(SHOTS / "33-slide-list.png"))
            page.click("#slide-thumbs-toggle")
            expect(page.locator("#slide-thumbs")).to_be_hidden()
            page.reload()
            expect(page.locator("#slide-pos")).to_have_text("2 / 3")
            expect(page.locator("#slide-thumbs")).to_be_hidden()
            page.click("#slide-thumbs-toggle")
            expect(page.locator("#slide-thumbs")).to_be_visible()
            thumbs.first.click()
            expect(page.locator("#slide-pos")).to_have_text("1 / 3")
            chat = page.locator("#slide-chat")
            ask = lambda q: (page.fill("#slide-chat-input", q), page.click("#slide-ask-btn"))  # noqa: E731

            # ---- one chat per slide, and "New chat"
            ask("What is gradient descent?")
            expect(chat.locator(".msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            ask("And why does it converge?")
            expect(chat.locator(".msg.assistant")).to_have_count(2, timeout=15000)
            expect(chat.locator(".msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            expect(chat.locator(".slide-tag")).to_have_count(1)                 # one tag per chat, not per question
            page.click("#slide-new-chat")
            expect(chat.locator(".msg")).to_have_count(0)
            expect(chat.locator(".chat-intro")).to_be_visible()
            ask("Summarize this slide")
            expect(chat.locator(".msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            page.click("#slide-next")
            expect(page.locator("#slide-pos")).to_have_text("2 / 3")
            expect(chat.locator(".msg")).to_have_count(0)                        # the previous slide's chat is gone
            ask("What is a learning rate?")
            expect(chat.locator(".slide-tag")).to_have_text("About slide 2")
            expect(chat.locator(".msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            page.keyboard.press("Escape")
            page.click("#slide-pos")
            page.keyboard.press("ArrowLeft")                                       # back to slide 1: a fresh chat too
            expect(page.locator("#slide-pos")).to_have_text("1 / 3")
            expect(chat.locator(".msg")).to_have_count(0)

            # ---- resizing: wider panel, taller chat; kept after a reload; double-click resets
            side = page.locator("#slide-side")
            chat_section = page.locator(".side-chat")
            width0, chat_h0 = side.bounding_box()["width"], chat_section.bounding_box()["height"]
            drag(page, page.locator("#side-resizer"), -200, 0)
            drag(page, page.locator("#notes-resizer"), 0, -180)
            width1, chat_h1 = side.bounding_box()["width"], chat_section.bounding_box()["height"]
            assert abs(width1 - width0 - 200) < 12, (width0, width1)
            assert abs(chat_h1 - chat_h0 - 180) < 12, (chat_h0, chat_h1)
            page.screenshot(path=str(SHOTS / "30-slide-chat-resized.png"))
            page.reload()
            expect(page.locator("#slide-pos")).to_have_text("1 / 3")
            page.wait_for_timeout(300)
            assert abs(side.bounding_box()["width"] - width1) < 3 and abs(chat_section.bounding_box()["height"] - chat_h1) < 3
            page.locator("#side-resizer").dblclick()
            page.locator("#notes-resizer").dblclick()
            assert abs(side.bounding_box()["width"] - width0) < 3 and abs(chat_section.bounding_box()["height"] - chat_h0) < 3

            # ---- every chat is kept under "Ask"
            page.click(".tabs button[data-view=chat]")
            expect(page.locator(".conv-item")).to_have_count(3)

            # ---- a cited slide is a card with its picture, and opens in Lectures at that page: also right after
            #      a reload, before Lectures has been opened, and from the [n] in the answer's text
            def slide_of(card) -> int:                                   # its picture is /api/slides/<deck>/<n>.jpg
                return int(card.locator("img").get_attribute("src").rsplit("/", 1)[1].split(".")[0])

            page.fill("#chat-input", "How big is each gradient descent step?")
            page.click("#send-btn")
            expect(page.locator("#messages .msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            expect(page.locator("#send-btn")).to_be_enabled(timeout=15000)
            page.reload()
            expect(page.locator("#chat-view")).to_be_visible()
            page.locator(".conv-item").first.click()
            cards = page.locator("#messages .slide-card")
            expect(cards.first).to_be_visible()
            assert cards.count() >= 2, cards.count()
            assert not page.locator("#messages details.source").count()   # no raw excerpts for slides any more
            img = cards.first.locator("img")
            img.scroll_into_view_if_needed()
            page.wait_for_function("img => img.complete && img.naturalWidth > 0", arg=img.element_handle())
            page.screenshot(path=str(SHOTS / "31-sources-as-slides.png"))
            # clicking a card shows the slide large over the conversation, which stays; ← → go through the
            # answer's cited slides; Esc or a click outside closes it
            viewer = page.locator(".lightbox")
            target = cards.last
            want = slide_of(target)
            target.click()
            expect(viewer).to_be_visible()
            expect(viewer.locator(".lightbox-title")).to_have_text(f"deck · Slide {want}")
            page.wait_for_function("() => document.querySelector('.lightbox-img').naturalWidth > 0")
            expect(page.locator("#chat-view")).to_be_visible()
            page.screenshot(path=str(SHOTS / "32-slide-viewer.png"))
            total = cards.count()
            expect(viewer.locator(".lightbox-count")).to_have_text(f"{total} / {total}")
            page.keyboard.press("ArrowLeft")
            expect(viewer.locator(".lightbox-count")).to_have_text(f"{total - 1} / {total}")
            page.keyboard.press("Escape")
            expect(viewer).to_be_hidden()
            target.click()
            viewer.click(position={"x": 5, "y": 5})                                 # outside the slide
            expect(viewer).to_be_hidden()
            expect(page.locator("#chat-view")).to_be_visible()
            # the [n] in the text shows its slide the same way; "Open in Lectures" goes there (Lectures hasn't
            # been opened since the reload, so it opens that deck at that slide instead of the last one viewed)
            cite = page.locator("#messages .msg.assistant sup.cite").first
            n = cite.inner_text().strip("[]")
            want = slide_of(page.locator(f"#messages .slide-card[data-ns~='{n}']"))
            cite.click()
            expect(viewer.locator(".lightbox-title")).to_have_text(f"deck · Slide {want}")
            expect(viewer.locator(".lightbox-go")).to_have_text("Open in Lectures →")
            viewer.locator(".lightbox-go").click()
            expect(viewer).to_be_hidden()
            expect(page.locator("#lectures-view")).to_be_visible()
            expect(page.locator("#slide-pos")).to_have_text(f"{want} / 3")

            # ---- following a citation inside the slide panel's own chat turns the page but keeps the chat
            ask("Where does gradient descent take a step?")
            expect(page.locator("#slide-ask-btn")).to_be_enabled(timeout=15000)   # the sources come with the end
            expect(chat.locator(".msg.assistant .rating").last).to_be_visible()    # 👍 / 👎 here too
            cards = chat.locator(".slide-card")
            expect(cards.first).to_be_visible()
            here = int(page.locator("#slide-pos").inner_text().split(" / ")[0])
            other = next(i for i in range(cards.count()) if slide_of(cards.nth(i)) != here)
            want = slide_of(cards.nth(other))
            cards.nth(other).click()
            expect(viewer.locator(".lightbox-go")).to_have_text("Go to this slide →")
            page.keyboard.press("ArrowRight" if other == 0 else "ArrowLeft")       # moves in the viewer only:
            expect(page.locator("#slide-pos")).to_have_text(f"{here} / 3")        # the page underneath stays
            page.keyboard.press("Escape")
            cards.nth(other).click()
            expect(viewer.locator(".lightbox-title")).to_have_text(f"deck · Slide {want}")
            viewer.locator(".lightbox-go").click()
            expect(page.locator("#slide-pos")).to_have_text(f"{want} / 3")
            expect(chat.locator(".msg.assistant")).to_have_count(1)                # the answer is still there
            ask("And how does this slide fit in?")                                # a follow-up says where it is now
            expect(chat.locator(".slide-tag")).to_have_count(2)
            expect(chat.locator(".slide-tag").last).to_have_text(f"About slide {want}")
            expect(chat.locator(".msg.assistant .md").last).to_contain_text("Demo mode", timeout=15000)
            page.click("#slide-next" if want < 3 else "#slide-prev")             # turning the page still starts over
            expect(chat.locator(".msg")).to_have_count(0)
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
