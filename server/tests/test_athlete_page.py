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
    await expect(page.locator("#bpm")).to_have_css("color", "rgb(174, 165, 150)")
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


# Where the tip of the marker is, as (segment, share of that segment).
MARKER = """() => {
  const box = (element) => element.getBoundingClientRect();
  const marker = box(document.querySelector("#marker"));
  const tip = marker.left + marker.width / 2;
  const segments = [...document.querySelectorAll("#segments li")].map(box);
  const index = segments.findIndex((s) => tip >= s.left - 0.1 && tip <= s.right + 0.1);
  return [index + 1, index < 0 ? null : (tip - segments[index].left) / segments[index].width];
}"""


async def test_marker_is_inside_the_right_segment_at_every_boundary(
    page, empty_server, client  # noqa: F811
):
    first_and_last = [(95, 113), (114, 132), (133, 151), (152, 170), (171, 190)]
    for zone, bounds in enumerate(first_and_last, start=1):
        for side, heart_rate in enumerate(bounds):
            athlete_id = 2 * zone - 1 + side
            batch = recording(athlete_id, ago(1), [heart_rate, heart_rate])
            await client.post("/ingest", json=batch)
            await page.goto(f"{empty_server.url}/athlete/{athlete_id}")
            await expect(page.locator("#zone-now")).to_have_text(f"Zone {zone}")
            segment, share = await page.evaluate(MARKER)
            assert segment == zone, heart_rate
            assert 0.96 < share < 1 if side else 0 < share < 0.04, heart_rate
            assert await page.locator("#marker").evaluate("(m) => m.className") == ""
    assert await page.locator("#segments li").all_text_contents() == ["95", "114", "133", "152", "171"]


async def test_marker_stops_at_the_ends_and_points_outwards(page, empty_server, client):  # noqa: F811
    cases = [(1, 94, "Below zone 1", [1, 0], "below"), (2, 191, "Zone 5", [5, 1], "above")]
    for athlete_id, heart_rate, zone, place, outside in cases:
        await client.post("/ingest", json=recording(athlete_id, ago(1), [heart_rate, heart_rate]))
        await page.goto(f"{empty_server.url}/athlete/{athlete_id}")
        await expect(page.locator("#zone-now")).to_have_text(zone)
        assert await page.evaluate(MARKER) == pytest.approx(place, abs=0.01)
        await expect(page.locator("#marker")).to_have_attribute("class", outside)


@pytest.mark.parametrize(
    "seconds_ago, heart_rates, label",
    [
        (2, [120, 121, 190], "Sudden jump"),
        (8, [120] + [None] * 8, "No heart rate"),
        (60, [120, 121, 122], "No recent reading"),
    ],
)
async def test_marker_is_hidden_without_a_good_reading(
    page, empty_server, client, seconds_ago, heart_rates, label  # noqa: F811
):
    await client.post("/ingest", json=recording(1, ago(seconds_ago), heart_rates))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#label")).to_have_text(f"bpm {label}")
    await expect(page.locator("#marker")).to_be_hidden()


async def test_marker_only_glides_if_motion_is_welcome(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(1), [120, 121]))
    await page.goto(f"{empty_server.url}/athlete/1")
    await expect(page.locator("#marker")).to_have_css("transition-duration", "0.4s")
    await page.emulate_media(reduced_motion="reduce")
    await expect(page.locator("#marker")).to_have_css("transition-duration", "0s")


async def test_every_digit_is_equally_wide_in_figtree(page, empty_server, client):  # noqa: F811
    await client.post("/ingest", json=recording(1, ago(1), [120, 121]))
    fonts = []
    page.on("request", lambda r: fonts.append(r.url) if r.resource_type == "font" else None)
    for path, selector in [("/", ".bpm"), ("/athlete/1", "#bpm")]:
        await page.goto(empty_server.url + path)
        widths = await page.locator(selector).evaluate(
            """async (element) => {
              await document.fonts.ready;
              const probe = element.cloneNode();
              probe.style.cssText = "position: absolute; display: inline; width: auto";
              element.parentNode.append(probe);
              const widths = {};
              for (const weight of [400, 600, 700]) {
                probe.style.fontWeight = weight;
                widths[weight] = [..."0123456789"].map((digit) => {
                  probe.textContent = digit.repeat(3);
                  return Math.round(probe.getBoundingClientRect().width * 10);
                });
              }
              probe.remove();
              return [document.fonts.check("16px Figtree"), widths];
            }"""
        )
        assert widths[0]
        for per_digit in widths[1].values():
            assert len(set(per_digit)) == 1
    assert fonts and all(url.startswith(empty_server.url) for url in fonts)


LOW_CONTRAST = """() => {
  const parse = (color) => color.match(/[\\d.]+/g).map(Number);
  const luminance = ([r, g, b]) => {
    const [x, y, z] = [r, g, b].map((v) => {
      v /= 255;
      return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * x + 0.7152 * y + 0.0722 * z;
  };
  const behind = (element) => {
    for (let e = element; e; e = e.parentElement) {
      const color = parse(getComputedStyle(e).backgroundColor);
      if (color.length === 3 || color[3] === 1) return color;
    }
  };
  const bad = [];
  let checked = 0;
  for (const element of document.querySelectorAll("body *")) {
    const own = [...element.childNodes].some((n) => n.nodeType === 3 && n.data.trim());
    if (!own || !element.checkVisibility({ visibilityProperty: true })) continue;
    checked += 1;
    const [a, b] = [parse(getComputedStyle(element).color), behind(element)].map(luminance);
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    if (ratio < 4.5) bad.push([element.id || element.className, ratio]);
  }
  return [checked, bad];
}"""


async def test_all_text_meets_wcag_aa(page, empty_server, client):  # noqa: F811
    async def check(at_least):
        checked, bad = await page.evaluate(LOW_CONTRAST)
        assert bad == []
        assert checked >= at_least

    await client.post("/ingest", json=recording(1, ago(40), [190] * 41))
    await client.post("/ingest", json=recording(2, ago(2), [120, 121, 190]))
    await client.post("/ingest", json=recording(3, ago(60), [120, 121]))
    for athlete_id in (1, 2, 3):
        await page.goto(f"{empty_server.url}/athlete/{athlete_id}")
        await expect(page.locator("#past-alerts li").first).to_be_visible()
        await check(30)
    await page.goto(f"{empty_server.url}/athlete/999")
    await check(3)
    await page.goto(empty_server.url)
    await page.locator(".row").first.click()
    await expect(page.locator("#panel-alerts li").first).to_be_visible()
    await check(40)
    empty_server.kill()
    await expect(page.locator("#connection")).to_have_text("Disconnected")
    await check(40)
    empty_server.start()


async def test_chart_scale_ends_at_zone_boundaries(page, empty_server):  # noqa: F811
    await page.goto(empty_server.url)
    scales = await page.evaluate(
        """async () => {
          const { chartScale } = await import("/trace.js");
          const zones = [95, 114, 133, 152, 171];
          return [[135, 148], [100, 160], [58, 71], [150, 204]].map((v) => {
            const { low, high, lines } = chartScale(v, zones);
            return [low, high, lines];
          });
        }"""
    )
    assert scales == [
        [133, 152, [133, 152]],
        [95, 171, [95, 114, 133, 152, 171]],
        [50, 95, [95]],
        [133, 210, [133, 152, 171]],
    ]
