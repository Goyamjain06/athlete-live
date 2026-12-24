"""The built demo on a plain static server, under the same path as on GitHub Pages."""

import json
import re
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

DEMO = Path(__file__).parents[1]
RECORDING = json.loads((DEMO / "recording.json").read_text())
LAP_S = RECORDING["lap_s"]
ATHLETES = RECORDING["athletes"]
LAPTOP = {"width": 1440, "height": 814}
PHONE = {"width": 390, "height": 844}
LINE = "Recorded simulated data, replayed in your browser"


@pytest.fixture(scope="session")
def site():
    subprocess.run([sys.executable, DEMO / "build.py"], check=True)

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=DEMO / "build"))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_port}/athlete-live"
    http.shutdown()


@pytest.fixture(scope="session")
def chrome():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        yield browser
        browser.close()


@pytest.fixture
def page(chrome, site):
    """Fails the test on any page error, and on any request that is not a file of the site."""
    context = chrome.new_context(viewport=LAPTOP)
    page = context.new_page()
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("websocket", lambda socket: problems.append(f"real WebSocket {socket.url}"))
    page.on("response", lambda response: problems.append(f"{response.status} {response.url}")
            if response.status >= 400 or not response.url.startswith(site + "/") else None)
    yield page
    context.close()
    assert problems == []


def play_from(page, position):
    """Opens the replay at this second of the recording, on a clock the test can move."""
    page.clock.install()
    page.add_init_script(
        "if (!sessionStorage.getItem('set')) { sessionStorage.setItem('set', 1);"
        f" localStorage.setItem('replay-begin', Date.now() / 1000 - {LAP_S + position}); }}"
    )


def row(page, name):
    return page.locator(".row", has=page.get_by_role("button", name=name, exact=True))


def first_time(athlete_id, wanted):
    return next(s[0] for s in ATHLETES[str(athlete_id)]["samples"] if wanted(s))


def test_recording_is_small_and_only_simulated():
    assert (DEMO / "recording.json").stat().st_size < 2_000_000
    assert [a["name"] for a in ATHLETES.values()] == [f"Demo Athlete {n:02}" for n in range(1, 13)]
    assert list(ATHLETES) == [str(n) for n in range(1, 13)]
    for athlete in ATHLETES.values():
        assert len(athlete["samples"]) in (LAP_S - 1, LAP_S, LAP_S + 1)
        # The real watch never sends motion, the simulator always does.
        assert all(sample[3] is not None for sample in athlete["samples"])


def test_end_of_the_recording_leads_into_its_start():
    for athlete in ATHLETES.values():
        last, first = athlete["samples"][-1], athlete["samples"][0]
        assert abs(last[2] - first[2]) <= 10
        assert last[4] == first[4] == "good"
        assert last[6] is None and first[6] is None
        assert first[0] + LAP_S - last[0] == pytest.approx(1, abs=0.1)


def test_first_visit_shows_the_whole_board_and_an_alert(page, site):
    page.goto(site + "/")
    expect(page.locator(".row")).to_have_count(12)
    expect(page.locator("#connection")).to_have_text("Connected")
    expect(page.locator("#alert-count")).to_have_text("1")
    expect(row(page, "Demo Athlete 11").locator(".alert")).to_contain_text("ALERT")
    expect(page.locator(".row .simulated:visible")).to_have_count(12)


@pytest.mark.parametrize("path", ["/", "/athlete/11", "/404.html"])
@pytest.mark.parametrize("size", [LAPTOP, PHONE], ids=["laptop", "phone"])
def test_every_page_says_what_it_is(page, site, path, size):
    page.set_viewport_size(size)
    page.goto(site + path)
    line = page.locator("#replay")
    expect(line).to_contain_text(LINE)
    expect(line.get_by_role("link")).to_have_attribute(
        "href", "https://github.com/Goyamjain06/athlete-live")
    expect(line).to_be_in_viewport(ratio=1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.mouse.wheel(0, 2000)
    expect(line).to_be_in_viewport(ratio=1)


def test_all_rows_fit_on_a_laptop(page, site):
    page.goto(site + "/")
    expect(row(page, "Demo Athlete 12")).to_be_in_viewport(ratio=1)


def test_the_line_stays_visible_above_the_phone_panel(page, site):
    page.set_viewport_size(PHONE)
    page.goto(site + "/")
    page.get_by_role("button", name="Demo Athlete 11").click()
    expect(page.locator("#panel-max")).not_to_have_text("--")
    top = page.locator("#panel").bounding_box()["y"]
    line = page.locator("#replay").bounding_box()
    assert top >= line["y"] + line["height"]


def test_links_between_the_pages(page, site):
    page.goto(site + "/")
    page.get_by_role("button", name="Demo Athlete 11").click()
    page.get_by_role("link", name="Open full page").click()
    expect(page).to_have_url(f"{site}/athlete/11")
    expect(page.locator("#name")).to_have_text("Demo Athlete 11")
    page.get_by_role("link", name="All athletes").click()
    expect(page).to_have_url(site + "/")
    expect(page.locator(".row")).to_have_count(12)


@pytest.mark.parametrize("athlete_id", ATHLETES)
def test_direct_link_and_refresh(page, site, athlete_id):
    for _ in range(2):
        page.goto(f"{site}/athlete/{athlete_id}")
        expect(page.locator("#name")).to_have_text(f"Demo Athlete {int(athlete_id):02}")
        expect(page.locator("#bpm")).to_have_text(re.compile("[0-9]+|--"))
        page.reload()
    expect(page).to_have_url(f"{site}/athlete/{athlete_id}")


def test_a_refresh_continues_the_replay(page, site):
    page.goto(f"{site}/athlete/11")
    seconds = "document.querySelector('#alert').textContent.match(/ALERT (\\d+) s/)?.[1]"
    page.wait_for_function(seconds)
    before = int(page.evaluate(seconds))
    page.wait_for_timeout(2000)
    page.reload()
    page.wait_for_function(seconds)
    assert 1 <= int(page.evaluate(seconds)) - before <= 6


def test_ten_minute_graph_is_full(page, site):
    page.goto(f"{site}/athlete/11")
    history = page.evaluate("fetch('/athletes/11/history').then((r) => r.json())")
    ages = [point[0] for point in history["points"]]
    assert len(ages) in range(598, 602)
    assert ages == sorted(ages, reverse=True) and ages[0] > 597 and ages[-1] < 2
    page.get_by_role("button", name="10 minutes").click()
    expect(page.locator("#chart-note")).to_have_text(
        "Grey is poor signal. A gap means no reading.")
    drawn = page.evaluate(
        """() => { const c = document.querySelector('#chart');
        const data = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        const columns = new Set();
        for (let i = 0; i < data.length; i += 4)
          if (data[i] === 210 && data[i + 1] === 169 && data[i + 2] === 85) columns.add((i / 4) % c.width);
        return columns.size / c.width; }""")
    assert drawn > 0.8


@pytest.mark.parametrize(
    "athlete_id, wanted, status, reason",
    [
        (10, lambda s: s[5] == "Sudden jump", "Poor", "Sudden jump"),
        (3, lambda s: s[5] == "High motion", "Poor", "High motion"),
        (6, lambda s: s[4] == "lost", "Signal lost", "No heart rate"),
    ],
    ids=["spike", "high motion", "lost signal"],
)
def test_the_faults_are_shown(page, site, athlete_id, wanted, status, reason):
    play_from(page, first_time(athlete_id, wanted) + 0.3)
    page.goto(site + "/")
    athlete = row(page, f"Demo Athlete {athlete_id:02}")
    expect(athlete.locator(".status")).to_have_text(status)
    expect(athlete.locator(".reason")).to_have_text(reason)
    expect(athlete.locator(".alert")).to_have_text("")


def test_an_athlete_goes_offline_and_catches_up(page, site):
    late = [s for s in ATHLETES["9"]["samples"] if s[1] > 5]
    longest = max(late, key=lambda s: s[1])
    back = longest[0] + longest[1]
    play_from(page, back - 5)
    page.goto(site + "/")
    status = row(page, "Demo Athlete 09").locator(".status")
    expect(status).to_have_text("Stale")
    page.clock.run_for(8000)
    expect(status).to_have_text("Live")
    points = page.evaluate("fetch('/athletes/9/history').then((r) => r.json())")["points"]
    # Nothing was lost: the readings from the time offline are all there.
    assert len(points) in range(598, 602)


def test_the_restart_is_invisible(page, site):
    """Watches every athlete for 40 seconds across the restart, second by second."""
    play_from(page, LAP_S - 20)
    page.goto(site + "/")
    expect(page.locator(".row")).to_have_count(12)
    read = """() => [...document.querySelectorAll('.row')].map((r) => ({
        bpm: Number(r.querySelector('.bpm').textContent),
        reason: r.querySelector('.reason').textContent,
        alert: r.querySelector('.alert').textContent}))"""
    previous = page.evaluate(read)
    for second in range(-19, 21):
        page.clock.run_for(1000)
        current = page.evaluate(read)
        position = second % LAP_S
        for number, (a, b) in enumerate(zip(previous, current), 1):
            near = [s for s in ATHLETES[str(number)]["samples"]
                    if abs((s[0] - position + LAP_S / 2) % LAP_S - LAP_S / 2) < 4]
            recorded = {s[5] for s in near}
            assert not b["reason"] or b["reason"] in recorded, (second, number, b)
            assert not b["alert"] or (second < 0 and any(s[6] for s in near)), (second, number, b)
            if a["bpm"] and b["bpm"] and recorded == {None}:
                assert abs(a["bpm"] - b["bpm"]) <= 10, (second, number, a, b)
        assert page.locator("#connection").text_content() == "Connected"
        previous = current


def test_totals_keep_growing_across_the_restart(page, site):
    play_from(page, LAP_S - 3)
    page.goto(f"{site}/athlete/11")
    expect(page.locator("#started")).to_contain_text("19 min ago")
    minutes = "document.querySelector('.zone-5 .zone-time').textContent"
    page.wait_for_function(minutes)
    before = page.evaluate(minutes)
    page.clock.run_for(8000)
    expect(page.locator("#started")).to_contain_text("20 min ago")
    assert page.evaluate(minutes) == before
    alerts = page.locator("#past-alerts li")
    assert alerts.count() == 2 * len(ATHLETES["11"]["alerts"])


def test_a_visit_much_later_starts_again(page, site):
    page.goto(site + "/")
    page.evaluate("localStorage.setItem('replay-begin', Date.now() / 1000 - 90000)")
    page.reload()
    expect(row(page, "Demo Athlete 11").locator(".alert")).to_contain_text("ALERT")
