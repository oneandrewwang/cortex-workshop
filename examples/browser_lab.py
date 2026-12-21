"""Use Playwright Firefox with disposable data. No user profile, traces or screenshots."""

import secrets
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from cortex import history
from cortex.records import identify, read_batch
from cortex.search_server import PAGE, make_server
from cortex.store import Store


def visit(page, url, key, limited, db, decision, *, narrow):
    errors = []
    page.on("pageerror", lambda error: errors.append(type(error).__name__))
    page.set_default_timeout(8000)
    response = page.goto(url)
    assert "default-src" in response.headers["content-security-policy"]
    ui = page.locator

    def fits():
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "page overflow"

    def search(query):
        ui("#query").fill(query)
        ui("#query").press("Enter")
        expect(ui("#search-form button")).to_be_enabled()

    fits()
    ui("#api-key").fill("wrong")
    ui("#api-key").press("Enter")
    expect(ui("#key-error")).to_be_visible()

    # Playwright can include form values in diagnostics. Never log a fill error.
    def unlock(token):
        try:
            ui("#api-key").fill(token)
            ui("#api-key").press("Enter")
        except Exception:
            raise RuntimeError("could not enter the private test key") from None
        expect(ui("#workspace")).to_be_visible()
        assert ui("#api-key").input_value() == ""

    unlock(limited)
    expect(ui("#history-control")).to_be_hidden()
    expect(ui("#health-button")).to_be_hidden()
    expect(ui("#source option")).to_have_text(["All sources", "builder"])
    search("camera")
    expect(ui(".result-source")).to_have_text("builder")
    ui("#lock-button").click()
    unlock(key)
    ui("#source").select_option("planner")
    search("tallpine")
    ui(".result").click()
    expect(ui(".anchor .message-text")).to_contain_text("tallpine")
    ui(".anchor").get_by_role("button", name="Next part").click()
    expect(ui(".anchor .message-text")).to_contain_text("finalpine")
    ui(".anchor").get_by_role("button", name="Previous part").click()
    expect(ui(".anchor .message-text")).to_contain_text("tallpine")
    ui("#reader-close").click()
    search("unicorn")
    expect(ui(".result mark")).to_have_text("unicorn")
    expect(ui(".result img")).to_have_count(0)
    search("camera")
    expect(ui(".result")).to_have_count(2)
    ui(".result").filter(has_text="Reject").click()
    expect(ui(".anchor .message-text")).to_contain_text("Reject the cloud camera")
    expect(ui("#reader-meta")).to_contain_text(identify(decision)[1])
    fits()
    ui("#copy-citation").click()
    expect(ui("#copy-feedback")).to_have_text("Citation copied")
    ui("#next-page").click()
    expect(ui("#previous-page")).to_be_enabled()
    ui("#previous-page").click()
    expect(ui(".anchor")).to_be_visible()
    if narrow:
        ui("#reader-back").click()
    else:
        page.keyboard.press("Escape")
    expect(ui("#reader")).to_be_hidden()

    ui("#history").check()
    expect(ui(".result")).to_have_count(0)
    search("brass")
    ui(".result").click()
    expect(ui(".anchor .provenance")).to_be_visible()
    expect(ui(".anchor .message-text")).to_contain_text("brass prototype")
    fits()
    ui("#history").uncheck()
    expect(ui("#reader-messages")).to_be_empty()
    search("brass")
    expect(ui("#result-count")).to_have_text("0 matches")
    ui("#health-button").click()
    expect(ui("#health-sources")).to_contain_text("import_only")
    ui("#health-close").click()

    search("camera")
    with Store(db) as writer:
        writer.withdraw(*identify(decision))
    ui(".result").filter(has_text="Reject").click()
    expect(ui("#reader-messages")).to_contain_text("no longer current")
    expect(ui("#copy-citation")).to_be_disabled()
    ui("#reader-messages button").click()
    expect(ui(".result")).to_have_count(1)
    expect(ui("#results")).not_to_contain_text("Reject")
    ui("#lock-button").click()
    expect(ui("#workspace")).to_be_hidden()
    expect(ui("#query")).to_have_value("")
    expect(ui(".result")).to_have_count(0)
    assert page.evaluate("!localStorage.length && !sessionStorage.length")
    assert not errors, errors
    print(
        "Verified grants, long passages, search, citations, paging, archive, health, withdrawal and lock"
    )


def exercise(browser, root, width):
    here = Path(__file__).parent
    db, archive = root / "current.db", root / "archive.db"
    with (here / "sky.jsonl").open("rb") as stream:
        messages = read_batch(stream)
    decision = next(row for row in messages if row["key"] == "sensor-decision")
    messages.append({**decision, "key": "unicode", "text": "İ unicorn <img> example"})
    messages.append(
        {
            **decision,
            "thread": "passages",
            "key": "long",
            "text": "a " * 4500 + "tallpine " + "b " * 4500 + "finalpine",
        }
    )
    with Store(db) as store:
        store.ingest(
            messages
            + [
                {**decision, "key": f"more-{n}", "at": "2025-04-04T00:00:00Z", "text": f"Note {n}"}
                for n in range(PAGE)
            ]
        )
    history.import_file(
        archive, here / "history.jsonl", project="sky", source="planner", format_name="records"
    )
    key = secrets.token_urlsafe(32)
    with make_server(
        db, "sky", ["planner", "builder"], key=key, archive=archive, grants=["panel:browse:builder"]
    ) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        worker.start()
        try:
            with browser.new_context(
                viewport={"width": width, "height": 844}, reduced_motion="reduce"
            ) as context:
                url = f"http://127.0.0.1:{server.server_port}/"
                limited = next(iter(server.issued))
                visit(context.new_page(), url, key, limited, db, decision, narrow=width <= 1000)
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions for this lab.")
    with sync_playwright() as playwright, playwright.firefox.launch(headless=True) as browser:
        for width in (1280, 375):
            print(f"Firefox at {width}px", flush=True)
            with tempfile.TemporaryDirectory() as directory:
                exercise(browser, Path(directory), width)
