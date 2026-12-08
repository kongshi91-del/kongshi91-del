import json
import sys
import unittest
import xml.dom.minidom
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import contrib_watch as cw  # noqa: E402

DATA = json.loads((ROOT / "tests" / "fixture.json").read_text(encoding="utf-8"))
EMPTY = {"prs": [], "issues": [], "candidates": []}


class StatsTest(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(cw.stats(DATA), {"merged": 1, "open_prs": 1, "issues": 1, "repos": 1, "candidates": 1})

    def test_stage_ladder(self):
        self.assertEqual(cw.stage(cw.stats(EMPTY))[0], 0)
        only_issue = {**EMPTY, "issues": DATA["issues"]}
        self.assertEqual(cw.stage(cw.stats(only_issue))[0], 1)
        open_pr = {**only_issue, "prs": [DATA["prs"][1]]}
        self.assertEqual(cw.stage(cw.stats(open_pr))[0], 2)
        self.assertEqual(cw.stage(cw.stats(DATA))[0], 3)


class RenderTest(unittest.TestCase):
    def test_readme_section_replaced_and_idempotent(self):
        readme = f"head\n{cw.START}\nold\n{cw.END}\ntail\n"
        once = cw.update_readme(readme, cw.render_section(DATA))
        twice = cw.update_readme(once, cw.render_section(DATA))
        self.assertEqual(once, twice)
        self.assertTrue(once.startswith("head\n") and once.endswith("tail\n"))
        self.assertNotIn("old", once)

    def test_pipe_in_title_escaped(self):
        self.assertIn("Fix \\| pipe in title", cw.render_section(DATA))

    def test_missing_markers_rejected(self):
        with self.assertRaises(ValueError):
            cw.update_readme("no markers", cw.render_section(DATA))

    def test_svg_is_valid_xml_in_both_themes(self):
        for theme in cw.THEMES:
            xml.dom.minidom.parseString(cw.render_svg(DATA, theme).encode("utf-8"))


class FetchTest(unittest.TestCase):
    def test_rate_limit_retried_and_no_actions_token_sent(self):
        import io
        import urllib.error
        from email.message import Message
        from unittest import mock

        headers = Message()
        headers["Retry-After"] = "1"
        limited = urllib.error.HTTPError("u", 403, "rate limit", headers, io.BytesIO(b"{}"))
        ok = mock.MagicMock()
        ok.__enter__.return_value = io.BytesIO(b'{"items": []}')
        sent = []

        def fake_urlopen(request, timeout):
            sent.append(request.get_header("Authorization"))
            if len(sent) == 1:
                raise limited
            return ok

        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "actions-token"}, clear=False), \
             mock.patch.object(cw.urllib.request, "urlopen", fake_urlopen), \
             mock.patch.object(cw.time, "sleep") as sleep:
            self.assertEqual(cw._search("x"), [])
        self.assertEqual(sent, [None, None])
        sleep.assert_called_once_with(1)


class DiffTest(unittest.TestCase):
    def test_merge_and_comment_events(self):
        old = cw.snapshot(DATA)
        newer = json.loads(json.dumps(DATA))
        newer["prs"][1].update(merged=True, state="closed", comments=3)
        events = cw.diff(old, cw.snapshot(newer))
        self.assertTrue(any(e.startswith("🎉 PR 已合并") for e in events))
        self.assertTrue(any(e.startswith("💬 新评论 +3") for e in events))

    def test_no_change_no_events(self):
        self.assertEqual(cw.diff(cw.snapshot(DATA), cw.snapshot(DATA)), [])


if __name__ == "__main__":
    unittest.main()
