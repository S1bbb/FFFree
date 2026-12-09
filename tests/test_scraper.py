import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests
import scraper


def timetable(group="101", *, lesson=True):
    cell = '<td class="tditem1">ФИЗИКА <nobr>1-32</nobr></td>' if lesson else '<td></td>'
    return (
        '<title>Расписание</title><table><tr class="tdheader">'
        f'<td></td><td>ГРУППЫ</td><td>{group}</td></tr>'
        '<tr><td><img src="/img/day1.gif"></td>'
        f'<td class="tdtime">9:00</td>{cell}</tr></table>'
    )


def response(html="", status=200, location=None):
    r = requests.Response()
    r.status_code = status
    r.url = scraper.BASE + "/1/1.htm"
    r._content = html.encode("utf-8")
    r.headers["Content-Type"] = "text/html; charset=utf-8"
    if location:
        r.headers["Location"] = location
    return r


class ScraperTest(unittest.TestCase):
    def setUp(self):
        stop_delays = patch("scraper.time.sleep")
        self.addCleanup(stop_delays.stop)
        self.sleep = stop_delays.start()
        self.session = Mock()

    def test_bad_html_retries_and_recovers(self):
        self.session.get.side_effect = [
            response("<title>Временно недоступно</title>"),
            requests.Timeout("timeout"),
            response(timetable()),
        ]
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rows = scraper.load_page(self.session, 1, "1/1.htm", None)
        self.assertEqual(self.session.get.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertIn("1/1.htm", stderr.getvalue())
        self.assertIn("HTTP 200", stderr.getvalue())
        self.assertEqual([(r["group"], r["room"], r["day"], r["pair"]) for r in rows],
                         [("101", "1-32", 1, 1)])

    def test_only_department_redirect_to_parent_is_optional(self):
        self.session.get.return_value = response(status=302, location="/table/5/2.htm")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scraper.load_page(self.session, 5, "5/2/1.htm", None), [])
            with self.assertRaisesRegex(scraper.ScheduleError, "5/2.htm.*редирект"):
                scraper.load_page(self.session, 5, "5/2.htm", None)
            self.session.get.return_value = response(status=302, location="/")
            with self.assertRaisesRegex(scraper.ScheduleError, "5/2/1.htm.*редирект"):
                scraper.load_page(self.session, 5, "5/2/1.htm", None)

    def test_empty_mandatory_stream_is_rejected(self):
        self.session.get.return_value = response(timetable(lesson=False))
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(scraper.ScheduleError, "обязательном потоке нет занятий"):
                scraper.load_page(self.session, 1, "1/1.htm", None)

    def test_failed_second_stream_preserves_file_even_after_first_stream_parsed(self):
        self.session.get.side_effect = [response(timetable())] + [response("<title>Error</title>")] * 3
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "schedule.json"
            previous = b'[{"previous":"complete"}]\n'
            output.write_bytes(previous)
            with patch.object(scraper, "PAGES", [(1, "1/1.htm"), (1, "1/2.htm")]), \
                 patch.object(scraper.requests, "Session", return_value=self.session), \
                 patch("sys.argv", ["scraper.py", "-o", str(output)]), \
                 contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(SystemExit, "1/2.htm.*tdheader"):
                    scraper.main()
            self.assertEqual(output.read_bytes(), previous)
            self.assertEqual(list(output.parent.iterdir()), [output])

    def test_complete_run_replaces_schedule_with_valid_json(self):
        self.session.get.side_effect = [response(timetable("101")), response(timetable("102"))]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "schedule.json"
            output.write_text("[]\n")
            with patch.object(scraper, "PAGES", [(1, "1/1.htm"), (1, "1/2.htm")]), \
                 patch.object(scraper.requests, "Session", return_value=self.session), \
                 patch("sys.argv", ["scraper.py", "-o", str(output)]), \
                 contextlib.redirect_stderr(io.StringIO()):
                scraper.main()
            self.assertEqual([r["group"] for r in json.loads(output.read_text())], ["101", "102"])
            self.assertEqual(list(output.parent.iterdir()), [output])

    def test_replace_failure_preserves_file_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "schedule.json"
            output.write_text("old")
            with patch.object(Path, "replace", side_effect=OSError("cannot replace")):
                with self.assertRaises(OSError):
                    scraper.write_schedule(output, "new")
            self.assertEqual(output.read_text(), "old")
            self.assertEqual(list(output.parent.iterdir()), [output])


if __name__ == "__main__":
    unittest.main()
