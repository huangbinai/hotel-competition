"""Read only public listings. Never send PMS content or follow event detail links."""

import json
import re
from datetime import datetime
from html import unescape
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from time import sleep
from urllib.request import Request, urlopen


LABELS = json.loads((Path(__file__).parent / "data" / "sources.zh.json").read_text(encoding="utf-8"))
URLS = {
    "douban": "https://www.douban.com/location/jiaxing/events/future-all",
    "heilian": "https://heilianapp.com/tags/475732",
    "showstart": "https://www.showstart.com/venue/16480757",
}


def _page(url):
    req = Request(url, headers={"User-Agent": "HotelB/1.0 (Jiaxing public event calendar)"})
    with urlopen(req, timeout=6) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Unexpected listing size")
    return raw.decode("utf-8")


def _field(pattern, html):
    match = re.search(pattern, html)
    if not match:
        raise ValueError("Listing format changed")
    return " ".join(unescape(match[1]).split())


def _douban(html):
    for block in html.split('<li class="list-entry" itemscope')[1:]:
        url = _field(r'href="(https://www\.douban\.com/event/\d+/)"', block)
        start = datetime.fromisoformat(_field(r'itemprop="startDate" datetime="([^"]+)"', block))
        end = datetime.fromisoformat(_field(r'itemprop="endDate" datetime="([^"]+)"', block))
        venue = _field(r'itemprop="location" content="([^"]+)"', block)
        coords = dict(re.findall(r'itemprop="(latitude|longitude)" content="([\d.]+)"', block))
        point = (float(coords["latitude"]), float(coords["longitude"])) if len(coords) == 2 else None
        yield url, {
            "title": _field(r'itemprop="summary">([^<]+)', block), "venue": venue,
            "date": start.date(), "time": start.strftime("%H:%M"), "end_date": end.date(),
            "distance_km": distance(venue, point),
        }


def _heilian(html):
    raw = re.search(r'<script data-page="app" type="application/json">(.+?)</script>', html, re.S)
    if not raw:
        raise ValueError("No race calendar")
    for event in json.loads(raw[1])["props"]["events"]["data"]:
        if event["start_date_tbd"] or not event["start_date"]:
            continue
        url = f"https://heilianapp.com/events/{int(event['id'])}"
        yield url, {
            "title": event["name"], "venue": event["loc_text"] or event["loc_region_text"],
            "date": event["start_date"], "category": "sports",
        }


def _showstart(html):
    for event_id, block in re.findall(r'<a href="/event/(\d+)"[^>]*>(.*?)</a>', html, re.S):
        start = _field(r'<p class="time"[^>]*>([^<]+)', block)
        stamp = datetime.strptime(start, "%Y/%m/%d %H:%M")
        yield "https://www.showstart.com/event/" + event_id, {
            "title": _field(r'<p class="name"[^>]*>([^<]+)', block),
            "venue": _field(r'<p class="addr"[^>]*>.*?</i>\s*([^<]+)', block),
            "date": stamp.date(), "time": stamp.strftime("%H:%M"), "category": "concert",
        }


def distance(venue, point=None):
    if not point:
        point = next((p for name, p in LABELS["venues"].items() if name in venue), None)
    if not point or not (29 < point[0] < 32 and 119 < point[1] < 123):
        return None
    lat1, lon1 = map(radians, LABELS["hotel"])
    lat2, lon2 = map(radians, point)
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return round(12742 * asin(sqrt(h)), 1)


def listings(source):
    parser = {"douban": _douban, "showstart": _showstart, "heilian": _heilian}[source]
    url = URLS[source]
    # Respect the five-second interval between public calendar pages.
    for page in range(5):
        html = _page(url)
        count = 0
        for link, row in parser(html):
            count += 1
            text = (row["title"] + " " + row["venue"]).lower()
            if "category" not in row:
                row["category"] = next((key for key, words in LABELS["keywords"].items()
                                        if any(word in text for word in words)), "other")
            row["cancelled"] = any(word in row["title"] for word in LABELS["cancelled"])
            if "distance_km" not in row:
                row["distance_km"] = distance(row["venue"])
            yield link, row
        if not count:
            raise ValueError("No verifiable entries")
        if source != "douban" or not re.search(r'<link rel="next" href="\?start=\d+"', html):
            return
        if page == 4:
            return
        url = URLS[source] + "?start=" + str((page + 1) * 10)
        sleep(5)
