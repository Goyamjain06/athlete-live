import re

import pytest
from playwright.async_api import expect

from batches import ago, recording
from test_dashboard import RED, page  # noqa: F401

pytestmark = pytest.mark.anyio

OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"


async def test_page_shows_heart_rate_session_and_zones(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(100), [90] * 25 + [118, 119] * 38))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#name")).to_have_text("Demo Athlete 01")
    await expect(page.locator("#bpm")).to_have_text("119")
    await expect(page.locator("#status")).to_have_text("Live")
    await expect(page.locator("#low")).to_have_text("90")
    await expect(page.locator("#high")).to_have_text("119")
    await expect(page.locator("#started")).to_have_text(re.compile(r"^Started .*\d, 1 min ago$"))

    zones = page.locator("#zones li")
    await expect(zones).to_have_count(6)
    await expect(zones.nth(0)).to_have_text(re.compile(r"Zone 5\s+171 bpm and up\s+0 s\s+0%"))
    await expect(zones.nth(3)).to_have_text(re.compile(r"Zone 2\s+114 to 132 bpm\s+1 min\s+75%"))
    await expect(zones.nth(5)).to_have_text(re.compile(r"Below zone 1\s+under 95 bpm\s+25 s\s+25%"))
    await expect(page.locator("#zones .current")).to_contain_text("Zone 2")


async def test_toggle_switches_between_number_and_chart(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(60), [120] * 60))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#bpm")).to_have_text("120")
    await expect(page.locator("#chart")).to_be_hidden()

    await page.get_by_role("button", name="10 minutes").click()
    await expect(page.locator("#bpm")).to_be_hidden()
    await expect(page.locator("#chart")).to_be_visible()
    await expect(page.locator("#status")).to_have_text("120 bpm, Live")
    await expect(page.locator("#chart-note")).to_contain_text("A gap means no reading.")
    # A new reading has to reach the chart without another request for the history.
    yellow = """() => {
      const c = document.querySelector("#chart");
      const { data } = c.getContext("2d").getImageData(c.width * 0.96, 0, c.width * 0.04, c.height);
      let count = 0;
      for (let i = 0; i < data.length; i += 4) if (data[i] > 200 && data[i + 2] < 90) count += 1;
      return count;
    }"""
    assert await page.evaluate(yellow) > 0

    await page.get_by_role("button", name="Now").click()
    await expect(page.locator("#bpm")).to_be_visible()


async def test_poor_reading_is_muted_with_its_reason_then_stale(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(2), [120, 121, 190]))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#status")).to_have_text("Poor")
    await expect(page.locator("#reason")).to_have_text("Sudden jump")
    await expect(page.locator("#bpm")).to_have_css("color", "rgb(152, 164, 170)")
    await expect(page.locator("#high")).to_have_text("121")
    await expect(page.locator("#zones .current")).to_have_count(0)
    await expect(page.locator("#status")).to_have_text("Stale", timeout=13000)
    await expect(page.locator("#reason")).to_be_empty()


async def test_red_only_while_the_alert_is_active(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(40), [190] * 41))
    await client.post("/ingest", json=recording(2, ago(100), [190] * 41))
    await page.goto(f"{empty_server.url}/athlete/1")
    alert = page.locator("#alert")
    await expect(alert).to_have_text(re.compile(r"^ALERT 4\d s$"))
    await expect(alert).to_have_css("background-color", RED)
    await expect(page.locator("#past-alerts li")).to_have_text(re.compile("active now$"))

    await page.goto(f"{empty_server.url}/athlete/2")
    await expect(alert).to_have_text("Last known: alert")
    await expect(alert).not_to_have_css("background-color", RED)


async def test_page_shows_disconnection_and_recovers(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(0), [120]))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#connection")).to_have_text("Connected")
    empty_server.kill()
    await expect(page.locator("#connection")).to_have_text("Disconnected")
    await expect(page.locator("#status")).to_have_text("Not live")
    empty_server.start()
    await expect(page.locator("#connection")).to_have_text("Connected", timeout=8000)


async def test_unknown_athlete_is_not_retried(page, empty_server, client, db):  # noqa: F811
    await db.execute("INSERT INTO athletes VALUES (13, 'Gone soon')")
    await page.goto(f"{empty_server.url}/athlete/13")
    await expect(page.locator("#name")).to_have_text("Gone soon")

    sockets = []
    page.on("websocket", lambda socket: sockets.append(socket.url))
    await db.execute("DELETE FROM athletes WHERE athlete_id = 13")
    empty_server.kill()
    empty_server.start()
    await expect(page.locator("#unknown")).to_be_visible(timeout=8000)
    await expect(page.locator("#athlete")).to_be_hidden()
    attempts = len(sockets)
    await page.wait_for_timeout(3000)
    assert len(sockets) == attempts

    response = await page.goto(f"{empty_server.url}/athlete/13")
    assert response.status == 404
    await expect(page.get_by_role("heading", name="No such athlete")).to_be_visible()
    await page.get_by_role("link", name="All athletes").click()
    await expect(page.locator("#counts")).to_be_visible()


async def test_side_panel_links_to_the_page(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(2, ago(0), [120]))
    await page.goto(empty_server.url)
    await page.locator(".row").click()
    await page.get_by_role("link", name="Open full page").click()
    await expect(page).to_have_url(f"{empty_server.url}/athlete/2")
    await expect(page.locator("#name")).to_have_text("Demo Athlete 02")


async def test_page_without_readings_never_scrolls_sideways(page, empty_server, client):  # noqa: F811
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(f"{empty_server.url}/athlete/2")
    await expect(page.locator("#started")).to_have_text("No readings yet")
    assert await page.evaluate(OVERFLOW) == 0

    await client.post("/ingest", json=recording(1, ago(60), [199] * 60))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#bpm")).to_have_text("199")
    assert await page.evaluate(OVERFLOW) == 0
