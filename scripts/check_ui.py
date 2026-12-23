"""Run python -m scripts.check_ui with Playwright and Chrome installed."""
import os
import socket
import tempfile
import threading
import time

import uvicorn
from playwright.sync_api import expect, sync_playwright


def check(page, url):
    expect.set_options(timeout=30000)
    page.goto(url)
    page.get_by_role("button", name="A", exact=True).click()
    expect(page.locator("#links")).to_be_visible()
    page.fill("#question", "Remember I prefer short reply")
    page.click("#ask button")
    expect(page.locator("#transcript p")).to_have_text("Saved your preference for short replies.")
    old = page.input_value("#thread")
    page.click("#newThread")
    expect(page.locator("#thread")).not_to_have_value(old)
    expect(page.locator("#transcript article")).to_have_count(0)
    page.get_by_role("button", name="How did it finish?").click()
    expect(page.locator("#transcript p")).to_have_text("Which run?")
    expect(page.locator("#forget")).to_be_visible()
    print("C07 passed with an open dashboard run and saved short style")

    path = "**/runs/" + page.input_value("#runs")
    events = ["processing", "disconnect", 503, "complete"]

    def status(route):
        event = events.pop(0)
        if event == "processing":
            route.fulfill(json=dict(mode="A1", status=event, total=2, pending=1,
                                    running=0, success=1, failed=0, errors=[]))
        elif event == "disconnect":
            route.abort("internetdisconnected")
        elif event == "complete":
            route.continue_()
        else:
            route.fulfill(status=event, body="Gateway error")

    page.route(path, status)
    page.dispatch_event("#runs", "change")
    expect(page.locator("#pollNotice")).to_contain_text("2/5")
    expect(page.locator("#state")).to_contain_text("processing")
    expect(page.locator("progress")).to_have_attribute("value", "1")
    expect(page.locator("#links")).to_be_visible()
    expect(page.locator("#pollNotice")).to_be_empty()
    expect(page.locator("#state")).to_contain_text("complete")
    assert not events
    print("Polling recovered from disconnect and HTTP 503")
    for failures in ([429] * 6, [403]):
        events.extend(failures)
        page.dispatch_event("#runs", "change")
        expect(page.locator("#retryStatus")).to_be_visible(timeout=15000)
        assert not events
        events.append("complete")
        page.click("#retryStatus")
        expect(page.locator("#links")).to_be_visible()
    print("Retry limit, permanent error and manual recovery passed")


def main():
    with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
        os.environ.update(FORECAST_MODE="local", FORECAST_DB=directory+"/test.sqlite",
                          ENABLE_CHAT="1", USE_BEDROCK="0", LOCAL_FALLBACK="1", LOCAL_CHAT="1", LLM_API_KEY="", CW_EXPORT="0")
        from forecast_app import storage
        from forecast_app.api import app
        storage.setup()
        run = "a" * 22
        with storage.connect() as db:
            db.execute("insert into runs values(?, 'A', 'A1', 'demo')", (run,))
            for sid in ("S0001", "S0002"):
                db.execute("insert into tasks(run,sid,status,forecast) values(?,?,'success','1')",
                           (run, sid))
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            while not server.started and thread.is_alive():
                time.sleep(.05)
            with sync_playwright() as runtime:
                browser = runtime.chromium.launch(channel="chrome")
                check(browser.new_page(), f"http://127.0.0.1:{sock.getsockname()[1]}")
                browser.close()
        finally:
            server.should_exit = True
            thread.join(5)


if __name__ == "__main__":
    main()
