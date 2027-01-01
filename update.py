#!/usr/bin/env python3
"""Builds playlist.m3u, guide.xml.gz and STATUS.md from channels.json.

Only the Python standard library is used. Nothing is hidden: a source or a
channel that fails is written to STATUS.md with the reason.
"""
import argparse
import gzip
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape, quoteattr

UTC = timezone.utc
BAKU = timezone(timedelta(hours=4))
AGENT = "iptv-guide-builder/1.0"
KEEP_PAST = timedelta(hours=12)
KEEP_AHEAD = timedelta(days=4)
MAX_BYTES = 1_500_000_000          # stop reading a guide that unpacks to more than this
MIN_CHANNELS = 30                  # fewer channels with a guide than this = the run fails
EMPTY_TITLES = {"proqram yoxdur", "нет программы", "no information", "program bilgisi yok"}


def parse_time(text):
    """XMLTV time ('20261229140000 +0300') or Unix seconds -> aware UTC datetime."""
    text = (text or "").strip()
    if re.fullmatch(r"\d{9,10}", text):
        return datetime.fromtimestamp(int(text), UTC)
    m = re.fullmatch(r"(\d{12})(\d{2})?\s*([+-]\d{4})?", text)
    if not m:
        return None
    try:
        stamp = datetime.strptime(m[1] + (m[2] or "00"), "%Y%m%d%H%M%S")
    except ValueError:
        return None
    zone = m[3] or "+0000"
    shift = timedelta(hours=int(zone[1:3]), minutes=int(zone[3:5]))
    return (stamp - shift if zone[0] == "+" else stamp + shift).replace(tzinfo=UTC)


class Limited:
    """File-like wrapper that refuses to read more than `limit` bytes."""

    def __init__(self, raw, limit):
        self.raw, self.left = raw, limit

    def read(self, size=-1):
        data = self.raw.read(size)
        self.left -= len(data)
        if self.left < 0:
            raise ValueError("guide file is too large")
        return data


def open_url(url, timeout=90):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT})
    return urllib.request.urlopen(request, timeout=timeout)


def read_guide(stream, wanted, start, end):
    """Stream one XMLTV document; return {source id: [(start, stop, title, desc)]}."""
    found = {}
    root = None
    for event, node in ET.iterparse(stream, events=("start", "end")):
        if root is None:
            root = node
        if event != "end" or node.tag != "programme":
            if event == "end" and node.tag == "channel":
                root.clear()
            continue
        channel = node.get("channel")
        if channel in wanted:
            begin, stop = parse_time(node.get("start")), parse_time(node.get("stop"))
            title = " ".join((node.findtext("title") or "").split())
            if begin and title and title.lower() not in EMPTY_TITLES:
                if stop is None or stop <= begin + timedelta(minutes=1):
                    stop = begin + timedelta(minutes=30)
                if stop > start and begin < end:
                    desc = " ".join((node.findtext("desc") or "").split())
                    found.setdefault(channel, []).append((begin, stop, title, desc))
        root.clear()
    return found


def load_source(name, urls, wanted, start, end):
    """Try each address in turn. Returns (programmes, address used, problems)."""
    problems = []
    for url in urls:
        try:
            with open_url(url) as response:
                raw = response
                if url.split("?")[0].endswith(".gz"):
                    raw = gzip.GzipFile(fileobj=response)
                found = read_guide(Limited(raw, MAX_BYTES), wanted, start, end)
            if found:
                return found, url, problems
            problems.append(f"{url}: opened, but has no programmes for our channels")
        except Exception as error:  # one bad source must not stop the others
            problems.append(f"{url}: {type(error).__name__}: {error}"[:250])
    return {}, None, problems


def tidy(programmes):
    """Sort, drop duplicates and cut overlaps."""
    result = []
    for item in sorted(programmes, key=lambda p: (p[0], p[1])):
        if result and item[0] == result[-1][0]:
            continue
        if result and item[0] < result[-1][1]:
            result[-1] = (result[-1][0], item[0], *result[-1][2:])
        result.append(item)
    return result


def join(parts, now):
    """Use the first source that has something ahead; later ones only continue after it ends.

    `parts` is [(source name, programmes)], best first. Returns (programmes, names used).
    """
    result, used = [], []
    for name, programmes in parts:
        programmes = tidy(programmes)
        if not any(p[1] > now for p in programmes):
            continue
        if result:
            edge = result[-1][1]
            programmes = [(max(p[0], edge), *p[1:]) for p in programmes if p[1] >= edge + timedelta(minutes=5)]
        if programmes:
            result += programmes
            if name not in used:
                used.append(name)
    return result, used


def previous_guide(path, start, end):
    """Programmes published last time, used where the sources have nothing."""
    if not path or not os.path.exists(path):
        return {}
    try:
        with gzip.open(path) as stream:
            ids = {node.get("id") for _, node in ET.iterparse(stream) if node.tag == "channel"}
        with gzip.open(path) as stream:
            return read_guide(stream, ids, start, end)
    except Exception as error:
        print(f"previous guide ignored: {error}")
        return {}


def check_link(channel):
    """'ok' if the address answers with a stream list. Run from GitHub, not from Baku."""
    try:
        with open_url(channel["url"], timeout=15) as response:
            head = response.read(2048).decode("utf-8", "replace")
        return "ok" if "#EXTM3U" in head else "no stream list"
    except Exception as error:
        code = getattr(error, "code", None)
        return f"HTTP {code}" if code else type(error).__name__


def write_playlist(path, channels, guide_url):
    lines = [f'#EXTM3U url-tvg="{guide_url}" x-tvg-url="{guide_url}"']
    for c in channels:
        lines.append(f'#EXTINF:-1 tvg-id="{c["id"]}" tvg-name="{c["name"]}" tvg-chno="{c["number"]}" '
                     f'tvg-logo="{c["logo"]}" group-title="{c["group"]}",{c["name"]}')
        lines.append(c["url"])
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        out.write("\n".join(lines) + "\n")


def write_guide(path, channels, guide):
    stamp = lambda moment: moment.strftime("%Y%m%d%H%M%S +0000")
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as out:
        out.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="iptv-guide-builder">\n')
        for c in channels:
            if guide.get(c["id"]):
                out.write(f'<channel id={quoteattr(c["id"])}><display-name>{escape(c["name"])}</display-name></channel>\n')
        for c in channels:
            for begin, stop, title, desc in guide.get(c["id"], []):
                out.write(f'<programme start="{stamp(begin)}" stop="{stamp(stop)}" channel={quoteattr(c["id"])}>'
                          f"<title>{escape(title)}</title>")
                if desc:
                    out.write(f"<desc>{escape(desc)}</desc>")
                out.write("</programme>\n")
        out.write("</tv>\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="channels.json")
    parser.add_argument("--out", default="public")
    parser.add_argument("--previous", help="guide.xml.gz from the last run")
    parser.add_argument("--base-url", default="", help="address the output folder is served from")
    parser.add_argument("--skip-links", action="store_true")
    args = parser.parse_args()

    with open(args.config, encoding="utf-8") as handle:
        config = json.load(handle)
    channels, sources = config["channels"], config["sources"]
    for number, channel in enumerate(channels, 1):
        channel["number"] = number

    now = datetime.now(UTC)
    start, end = now - KEEP_PAST, now + KEEP_AHEAD
    wanted = {}
    for channel in channels:
        for source, source_id in channel["guide"]:
            wanted.setdefault(source, set()).add(source_id)

    loaded, notes = {}, []
    for name, urls in sources.items():
        if name not in wanted:
            continue
        found, used, problems = load_source(name, urls, wanted[name], start, end)
        loaded[name] = found
        notes.append((name, used, len(found), len(wanted[name]), problems))
        print(f"{name}: {len(found)}/{len(wanted[name])} channels from {used or 'nowhere'}")
        for problem in problems:
            print(f"  ! {problem}")

    old = previous_guide(args.previous, start, end)
    guide, origin = {}, {}
    for channel in channels:
        key = channel["id"]
        parts = [(source, loaded.get(source, {}).get(source_id, [])) for source, source_id in channel["guide"]]
        programmes, used = join(parts + [("last run", old.get(key, []))], now)
        if programmes:
            guide[key], origin[key] = programmes, " + ".join(used)

    links = {}
    if not args.skip_links:
        with ThreadPoolExecutor(12) as pool:
            links = dict(zip((c["id"] for c in channels), pool.map(check_link, channels)))

    os.makedirs(args.out, exist_ok=True)
    guide_url = f'{args.base_url.rstrip("/")}/guide.xml.gz' if args.base_url else "guide.xml.gz"
    write_playlist(os.path.join(args.out, "playlist.m3u"), channels, guide_url)
    write_guide(os.path.join(args.out, "guide.xml.gz"), channels, guide)

    lines = ["# Status", "", f'Updated: {now.astimezone(BAKU):%d.%m.%Y %H:%M} (Baku)', "",
             f"Channels: {len(channels)}. With a guide: {len(guide)}.", "",
             "## Guide sources", "", "| Source | Channels found | Problem |", "|---|---|---|"]
    for name, used, count, total, problems in notes:
        lines.append(f'| {name} | {count} of {total} | {"<br>".join(problems).replace("|", "/") or "-"} |')
    lines += ["", "## Channels", "",
              "The link column is checked from GitHub's servers abroad, so a channel that is "
              "open only in Azerbaijan or Turkey can fail here and still work at home.", "",
              "| No | Channel | Link | Guide from | Guide until |", "|---|---|---|---|---|"]
    for c in channels:
        last = guide[c["id"]][-1][1].astimezone(BAKU).strftime("%d.%m %H:%M") if c["id"] in guide else "-"
        lines.append(f'| {c["number"]} | {c["name"]} | {links.get(c["id"], "not checked")} | {origin.get(c["id"], "**none**")} | {last} |')
    with open(os.path.join(args.out, "STATUS.md"), "w", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")

    print(f"{len(guide)} of {len(channels)} channels have a guide")
    if len(guide) < MIN_CHANNELS:
        print(f"ERROR: fewer than {MIN_CHANNELS} channels have a guide", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
