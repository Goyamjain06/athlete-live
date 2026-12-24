"""Checks the page in a real Chrome, because staleness is decided there."""

import re

import pytest
from playwright.async_api import async_playwright, expect

from batches import ago, batch_from

pytestmark = pytest.mark.anyio


@pytest.fixture
async def page(empty_server):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome", timeout=30000)
        yield await browser.new_page()
        await browser.close()


async def test_reading_goes_from_live_to_stale_with_its_age(page, empty_server, client):
    # One clock is an hour ahead; both readings must still turn stale.
    await client.post("/ingest", json=batch_from(1, [0], ago(6), heart_rate=131))
    await client.post("/ingest", json=batch_from(2, [0], ago(-3600), heart_rate=142))
    await page.goto(empty_server.url)
    rows = page.locator(".row")
    await expect(rows.nth(0).locator(".bpm")).to_have_text("131")
    await expect(rows.nth(0).locator(".status")).to_have_text("Live")
    await expect(rows.nth(0).locator(".age")).to_have_text(re.compile(r"^\d s ago"))

    for row in (rows.nth(0), rows.nth(1)):
        await expect(row.locator(".status")).to_have_text("Stale", timeout=13000)
        await expect(row.locator(".age")).to_have_text(re.compile(r"^1\d s ago"))
    await expect(page.locator("#counts")).to_have_text(
        re.compile(r"0 live\s+2 stale\s+0 no reading\s+2 athletes")
    )


async def test_missing_reading_and_simulated_label(page, empty_server, client):
    await client.post("/ingest", json=batch_from(1, [0], ago(0), heart_rate=None))
    await client.post("/ingest", json=batch_from(2, [0], ago(0), simulated=False))
    await page.goto(empty_server.url)
    rows = page.locator(".row")
    await expect(rows.nth(0).locator(".bpm")).to_have_text("--")
    await expect(rows.nth(0).locator(".status")).to_have_text("No reading")
    await expect(rows.nth(0).locator(".simulated")).to_be_visible()
    await expect(rows.nth(1).locator(".simulated")).to_be_hidden()


async def test_html_in_a_name_is_shown_as_text(page, empty_server, client, db):
    name = "<img src=x onerror=\"document.title='hacked'\">"
    await db.execute("INSERT INTO athletes VALUES (13, $1)", name)
    await client.post("/ingest", json=batch_from(13, [0], ago(0)))
    await page.goto(empty_server.url)
    await expect(page.locator(".name")).to_have_text(name)
    assert await page.locator("img").count() == 0
    assert await page.title() == "athlete-live"


async def test_page_shows_disconnection_and_recovers(page, empty_server, client):
    await client.post("/ingest", json=batch_from(1, [0], ago(0), heart_rate=131))
    await page.goto(empty_server.url)
    connection = page.locator("#connection")
    await expect(connection).to_have_text("Connected")

    empty_server.kill()
    await expect(connection).to_have_text(re.compile("^Disconnected"))
    # Dark text on the inverted strip. An unreadable warning is no warning.
    await expect(connection).to_have_css("color", "rgb(13, 16, 18)")
    await expect(page.locator("header")).to_have_css("background-color", "rgb(242, 244, 243)")
    await expect(page.locator(".status")).to_have_text("Not live")

    empty_server.start()
    await expect(connection).to_have_text("Connected", timeout=8000)
    await client.post("/ingest", json=batch_from(1, [1], ago(0), heart_rate=99))
    await expect(page.locator(".bpm")).to_have_text("99")


async def names(page):
    return await page.locator(".name").all_text_contents()


async def test_rows_keep_their_order_unless_problems_go_first(page, empty_server, client):
    await client.post("/ingest", json=batch_from(3, [0], ago(60)))
    await client.post("/ingest", json=batch_from(2, [0], ago(0), heart_rate=None))
    await client.post("/ingest", json=batch_from(1, [0], ago(0)))
    await page.goto(empty_server.url)
    await expect(page.locator(".row")).to_have_count(3)
    in_order = ["Demo Athlete 01", "Demo Athlete 02", "Demo Athlete 03"]
    assert await names(page) == in_order

    await page.get_by_label("Problems first").check()
    assert await names(page) == ["Demo Athlete 02", "Demo Athlete 03", "Demo Athlete 01"]
    await page.get_by_label("Problems first").uncheck()
    assert await names(page) == in_order


async def test_one_athlete_is_singular(page, empty_server, client):
    await client.post("/ingest", json=batch_from(1, [0], ago(0)))
    await page.goto(empty_server.url)
    await expect(page.locator("#counts li").last).to_have_text("1 athlete")


async def test_side_panel_opens_by_click_or_keyboard(page, empty_server, client):
    await client.post("/ingest", json=batch_from(1, [0], ago(300), heart_rate=100))
    await client.post("/ingest", json=batch_from(1, [1], ago(0), heart_rate=140))
    await page.goto(empty_server.url)
    panel = page.locator("#panel")

    # Far from the name, because the whole row is clickable.
    await page.locator(".row").click(position={"x": 1100, "y": 20})
    await expect(panel).to_be_visible()
    await expect(page.locator("#panel-min")).to_have_text("100")
    await expect(page.locator("#panel-average")).to_have_text("120")
    await expect(page.locator("#panel-max")).to_have_text("140")
    await page.get_by_role("button", name="Close").click()
    await expect(panel).to_be_hidden()

    # Closing returned the focus to the row, so Enter opens it again.
    await page.keyboard.press("Enter")
    await expect(panel).to_be_visible()
    await page.keyboard.press("Escape")
    await expect(panel).to_be_hidden()
    await expect(page.locator(".name")).to_be_focused()


async def test_missing_readings_split_the_line(page, empty_server):
    await page.goto(empty_server.url)
    lines = await page.evaluate(
        """async () => {
          const { splitAtGaps } = await import("/trace.js");
          const at = (second, heartRate) => ({ time: second * 1000, heartRate });
          const points = [at(1, 100), at(2, 101), at(3, null), at(4, 102), at(9, 103)];
          return splitAtGaps(points).map((line) => line.map((point) => point.heartRate));
        }"""
    )
    assert lines == [[100, 101], [102], [103]]


async def test_twelve_rows_fit_a_laptop_and_a_phone_never_scrolls_sideways(
    page, empty_server, client
):
    for athlete_id in range(1, 13):
        await client.post("/ingest", json=batch_from(athlete_id, [0], ago(0)))
    # 1440x900 minus the browser's own toolbars.
    await page.set_viewport_size({"width": 1440, "height": 780})
    await page.goto(empty_server.url)
    await expect(page.locator(".row")).to_have_count(12)
    overflow = """() => {
      const page = document.documentElement;
      return [page.scrollWidth - page.clientWidth, page.scrollHeight - page.clientHeight];
    }"""
    assert await page.evaluate(overflow) == [0, 0]
    await page.locator(".row").first.click()
    assert await page.evaluate(overflow) == [0, 0]
    await page.keyboard.press("Escape")

    await page.set_viewport_size({"width": 390, "height": 844})
    assert (await page.evaluate(overflow))[0] == 0
    await page.locator(".row").first.click()
    assert (await page.evaluate(overflow))[0] == 0
