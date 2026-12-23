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
    cards = page.locator(".card")
    await expect(cards.nth(0).locator(".bpm")).to_have_text("131")
    await expect(cards.nth(0).locator(".status")).to_have_text(re.compile(r"^Live, \d s ago"))

    for card in (cards.nth(0), cards.nth(1)):
        await expect(card.locator(".status")).to_have_text(
            re.compile(r"^Stale, 1\d s ago"), timeout=13000
        )
    await expect(page.locator("#summary")).to_have_text("2 athletes, 2 stale")


async def test_missing_reading_and_simulated_label(page, empty_server, client):
    await client.post("/ingest", json=batch_from(1, [0], ago(0), heart_rate=None))
    await client.post("/ingest", json=batch_from(2, [0], ago(0), simulated=False))
    await page.goto(empty_server.url)
    cards = page.locator(".card")
    await expect(cards.nth(0).locator(".bpm")).to_have_text("--")
    await expect(cards.nth(0).locator(".status")).to_have_text(re.compile("^No reading"))
    await expect(cards.nth(0).locator(".simulated")).to_be_visible()
    await expect(cards.nth(1).locator(".simulated")).to_be_hidden()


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
    await expect(connection).to_have_css("color", "rgb(255, 255, 255)")
    await expect(page.locator(".status")).to_have_text(re.compile("^Not live"))

    empty_server.start()
    await expect(connection).to_have_text("Connected", timeout=8000)
    await client.post("/ingest", json=batch_from(1, [1], ago(0), heart_rate=99))
    await expect(page.locator(".bpm")).to_have_text("99")
