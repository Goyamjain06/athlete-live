"""Builds the static demo: the pages from web/ under /athlete-live/, fed by the recording.

Try it with: python3 -m http.server 8080 --bind 127.0.0.1 --directory demo/build
Then open http://127.0.0.1:8080/athlete-live/
"""

import json
import shutil
from pathlib import Path

DEMO = Path(__file__).parent
WEB = DEMO.parent / "web"
BASE = "/athlete-live"
SITE = DEMO / "build" / BASE.strip("/")
REPOSITORY = "https://github.com/Goyamjain06/athlete-live"

HEAD = f"""  <link rel="stylesheet" href="{BASE}/replay.css">
  <script src="{BASE}/replay.js"></script>
</head>"""
LINE = f"""<body>
  <p id="replay"><span>Recorded simulated data, replayed in your browser</span>
    <a href="{REPOSITORY}">Source code</a></p>"""


def replace(text, old, new):
    # Fails instead of publishing a broken demo after a page has changed.
    if old not in text:
        raise SystemExit(f"not found in web/: {old}")
    return text.replace(old, new)


def page(name):
    html = (WEB / name).read_text()
    html = html.replace('href="/', f'href="{BASE}/').replace('src="/', f'src="{BASE}/')
    return replace(replace(html, "</head>", HEAD), "<body>", LINE)


def write(path, text):
    target = SITE / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


shutil.rmtree(SITE, ignore_errors=True)
shutil.copytree(WEB, SITE, ignore=shutil.ignore_patterns("*.html", ".*"))
for name in ("replay.js", "replay.css", "recording.json"):
    shutil.copy(DEMO / name, SITE)

write("style.css", replace((WEB / "style.css").read_text(), 'url("/', f'url("{BASE}/'))
write("dashboard.js", replace((WEB / "dashboard.js").read_text(), "`/athlete/", f"`{BASE}/athlete/"))
write("index.html", page("index.html"))
write("404.html", page("not-found.html"))
for athlete_id in json.loads((DEMO / "recording.json").read_text())["athletes"]:
    # A folder each, so a direct link works on any static server.
    write(f"athlete/{athlete_id}/index.html", page("athlete.html"))
print(f"built {SITE}")
