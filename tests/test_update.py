import gzip, http.server, json, os, pathlib, sys, tempfile, threading, unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import update

NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
at = lambda hours: (NOW + timedelta(hours=hours))
x = lambda moment: moment.astimezone(timezone(timedelta(hours=3))).strftime("%Y%m%d%H%M%S +0300")


def xml(rows):
    return ("<?xml version='1.0'?><!DOCTYPE tv SYSTEM 'http://x/xmltv.dtd'><tv><channel id='a'/>" + "".join(
        f'<programme start="{s}" stop="{e}" channel="{c}"><title>{t}</title><desc>d &amp; d</desc></programme>'
        for c, s, e, t in rows) + "</tv>").encode()


class Times(unittest.TestCase):
    def test_formats_agree(self):
        want = datetime(2026, 12, 29, 11, 0, tzinfo=timezone.utc)
        for text in ("20261229140000 +0300", "20261229150000 +0400", "20261229110000", "202612291100", str(int(want.timestamp()))):
            self.assertEqual(update.parse_time(text), want, text)

    def test_bad_values(self):
        for text in ("", None, "abc", "20261399000000 +0000"):
            self.assertIsNone(update.parse_time(text))


class Tidy(unittest.TestCase):
    def test_overlap_and_duplicates(self):
        rows = [(at(1), at(3), "B", ""), (at(0), at(2), "A", ""), (at(1), at(3), "B again", "")]
        got = update.tidy(rows)
        self.assertEqual([(r[0], r[1], r[2]) for r in got], [(at(0), at(1), "A"), (at(1), at(3), "B")])


class Join(unittest.TestCase):
    def test_later_source_continues_where_the_first_ends(self):
        first = [(at(-1), at(1), "A", ""), (at(1), at(2), "B", "")]
        second = [(at(0), at(1), "other A", ""), (at(1), at(3), "spans the end", ""), (at(3), at(4), "C", "")]
        got, used = update.join([("s1", first), ("s2", second)], NOW)
        self.assertEqual([(r[0], r[1], r[2]) for r in got],
                         [(at(-1), at(1), "A"), (at(1), at(2), "B"), (at(2), at(3), "spans the end"), (at(3), at(4), "C")])
        self.assertEqual(used, ["s1", "s2"])

    def test_source_that_adds_nothing_is_not_named(self):
        rows = [(at(0), at(2), "A", "")]
        self.assertEqual(update.join([("s1", rows), ("s2", rows), ("s3", [])], NOW), (rows, ["s1"]))

    def test_only_old_programmes_do_not_count(self):
        late = [(at(0), at(1), "Now", "")]
        self.assertEqual(update.join([("s1", [(at(-3), at(-2), "Past", "")]), ("s2", late)], NOW), (late, ["s2"]))
        self.assertEqual(update.join([("s1", [(at(-3), at(-2), "Past", "")])], NOW), ([], []))


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        files = {
            "/good.xml.gz": gzip.compress(xml([("a", x(at(-1)), x(at(1)), "Now &lt;1&gt;"), ("a", x(at(1)), x(at(2)), "Next"),
                                               ("a", x(at(-90)), x(at(-89)), "Old"), ("a", x(at(200)), x(at(201)), "Far"),
                                               ("b", x(at(0)), x(at(1)), "Proqram yoxdur"), ("zzz", x(at(0)), x(at(1)), "Other")])),
            "/unix.xml": xml([("1", int(at(1).timestamp()), int(at(-20).timestamp()), "Broken stop")]),
            "/broken.xml": b"<tv><programme", "/ok.m3u8": b"#EXTM3U\n", "/page": b"<html>",
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = files.get(self.path)
                self.send_response(200 if body is not None else 404); self.end_headers(); self.wfile.write(body or b"")
            def log_message(self, *a): pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.dir.cleanup()

    def run_main(self, sources, channels, previous=None, minimum=1):
        config = os.path.join(self.dir.name, "c.json"); out = os.path.join(self.dir.name, "out")
        rows = [{"id": i, "name": n, "group": "G", "logo": "", "url": self.base + u, "guide": g} for i, n, u, g in channels]
        with open(config, "w") as f:
            json.dump({"sources": {k: [self.base + u for u in v] for k, v in sources.items()}, "channels": rows}, f)
        argv = ["update.py", "--config", config, "--out", out, "--base-url", "https://h/x/"] + (["--previous", previous] if previous else [])
        with mock.patch.object(sys, "argv", argv), mock.patch.object(update, "MIN_CHANNELS", minimum):
            code = update.main()
        read = lambda n: pathlib.Path(out, n).read_text(encoding="utf-8")
        with gzip.open(os.path.join(out, "guide.xml.gz")) as f:
            tree = ET.parse(f).getroot()
        return code, read("playlist.m3u"), tree, read("STATUS.md"), os.path.join(out, "guide.xml.gz")

    def test_fallback_filter_and_status(self):
        code, playlist, tree, status, _ = self.run_main(
            {"s1": ["/missing.xml", "/good.xml.gz"], "s2": ["/broken.xml"], "s3": ["/unix.xml"]},
            [("A.x", "Aa", "/ok.m3u8", [["s1", "a"]]), ("B.x", "Bb", "/page", [["s1", "b"]]),
             ("C.x", "Cc", "/none", [["s2", "c"], ["s3", "1"]])])
        self.assertEqual(code, 0)
        self.assertTrue(playlist.startswith('#EXTM3U url-tvg="https://h/x/guide.xml.gz"'))
        titles = {(p.get("channel"), p.findtext("title")) for p in tree.iter("programme")}
        self.assertEqual(titles, {("A.x", "Now <1>"), ("A.x", "Next"), ("C.x", "Broken stop")})
        first = next(p for p in tree.iter("programme") if p.findtext("title") == "Next")
        self.assertEqual(update.parse_time(first.get("start")), at(1))
        self.assertIn("HTTPError", status); self.assertIn("ParseError", status)
        self.assertIn("| 1 | Aa | ok | s1 |", status)
        self.assertIn("| 2 | Bb | no stream list | **none** |", status)
        self.assertIn("| 3 | Cc | HTTP 404 | s3 |", status)

    def test_previous_guide_is_used_and_named(self):
        *_, guide = self.run_main({"s1": ["/good.xml.gz"]}, [("A.x", "Aa", "/ok.m3u8", [["s1", "a"]])])
        keep = os.path.join(self.dir.name, "old.xml.gz"); os.replace(guide, keep)
        code, _, tree, status, _ = self.run_main({"s1": ["/missing"]}, [("A.x", "Aa", "/ok.m3u8", [["s1", "a"]])], previous=keep)
        self.assertEqual(code, 0); self.assertEqual(len(list(tree.iter("programme"))), 2); self.assertIn("last run", status)

    def test_empty_guide_fails_the_run(self):
        code, *_ = self.run_main({"s1": ["/missing"]}, [("A.x", "Aa", "/ok.m3u8", [["s1", "a"]])])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
