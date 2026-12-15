"""Offline checks: run with python -m unittest discover -s tests -v."""

import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import requests
import yaml


ROOT = Path(__file__).resolve().parents[1]


class CitationUpdaterTests(unittest.TestCase):
    def setUp(self):
        self.updater = runpy.run_path(str(ROOT / "bin/update_scholar_citations.py"))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.temp.name)
        self.today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        Path("_data").mkdir()
        Path("_data/socials.yml").write_text("scholar_userid: profile\n")
        Path("_bibliography").mkdir()
        Path("_bibliography/papers.bib").write_text("@article{test, doi={10.1000/ABC}}")
        self.snapshot = Path("_data/citations.yml")
        self.crossref = Path("_data/crossref_citations.yml")
        self.original = {"metadata": {"last_updated": "2025-01-01"}, "papers": {"profile:abc": {"citations": 7}}}
        self.snapshot.write_text(yaml.safe_dump(self.original))
        self.before = self.snapshot.read_bytes()
        self.refresh = self.updater["refresh"]
        self.profile = (
            '<table><tr class="gsc_a_tr"><td><a class="gsc_a_at" '
            'href="/citations?hl=en&amp;citation_for_view=profile%3Aabc">My paper</a></td>'
            '<td><a class="gsc_a_ac">1,234</a></td><td class="gsc_a_y">2024</td></tr></table>'
        )
        # Do not publish simulated rate limit warnings as Actions annotations.
        self.enterContext(redirect_stdout(StringIO()))
        self.network = mock.patch("requests.get")
        self.get = self.network.start()
        self.addCleanup(self.network.stop)
        self.get.return_value.status_code = 200
        self.get.return_value.headers = {}
        self.get.return_value.content = self.profile.encode()
        self.summary = Path("summary").absolute()
        env = mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(self.summary), "SCHOLAR_SERPAPI_KEY": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_updater_imports_with_installed_dependencies(self):
        # Execute real imports without running the main block,
        # so this catches dependency API breakage without contacting Scholar.
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "_data"
            data.mkdir()
            (data / "socials.yml").write_text("scholar_userid: offline-test\n")
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import runpy, sys; runpy.run_path(sys.argv[1])",
                    str(ROOT / "bin/update_scholar_citations.py"),
                ],
                cwd=directory,
                # No network is needed; ignore host-specific proxy settings.
                env={
                    key: value
                    for key, value in os.environ.items()
                    if key.lower() not in ("http_proxy", "https_proxy", "all_proxy")
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_workflow_preserves_command_status_and_summary(self):
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/update-citations.yml").read_text()
        )
        job = workflow["jobs"]["update-citations"]
        step = next(
            step for step in job["steps"] if step.get("id") == "run_citation_update"
        )
        self.assertFalse(job.get("continue-on-error", False))
        self.assertFalse(step.get("continue-on-error", False))
        # Run the actual workflow shell under Actions' Bash flags. Replace only
        # the external command boundary to simulate success, failure and timeout.
        for status, force in ((0, "false"), (1, "false"), (124, "false"), (0, "true"), (1, "true"), (124, "true")):
            with self.subTest(status=status, force=force), tempfile.TemporaryDirectory() as directory:
                directory = Path(directory)
                command = directory / "timeout"
                command.write_text(
                    "#!/bin/bash\n"
                    'expected="90 python -u bin/update_scholar_citations.py --crossref-fallback"\n'
                    '[[ "$FORCE_UPDATE" == "true" ]] && expected+=" --force"\n'
                    '[[ "$*" == "$expected" ]] || exit 99\n'
                    'exit "$TEST_EXIT_STATUS"\n'
                )
                command.chmod(0o755)
                summary = directory / "summary"
                result = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
                    cwd=directory,
                    env={
                        **os.environ,
                        "PATH": str(directory) + os.pathsep + os.environ["PATH"],
                        "GITHUB_STEP_SUMMARY": str(summary),
                        "TEST_EXIT_STATUS": str(status),
                        "FORCE_UPDATE": force,
                    },
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, status, result.stdout + result.stderr)
                if status:
                    self.assertIn(f"failed with exit code {status}", summary.read_text())

    def test_scholar_only_workflow_forces_fetch_and_rejects_fallback(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/update-citations.yml").read_text())
        steps = workflow["jobs"]["update-citations"]["steps"]
        refresh_step = next(s for s in steps if s.get("id") == "run_citation_update")
        self.assertEqual([s["name"] for s in steps if "SCHOLAR_SERPAPI_KEY" in s.get("env", {})],
                         [refresh_step["name"]])
        command = Path("timeout")
        command.write_text(
            "#!/bin/bash\n"
            '[[ "$*" == "90 python -u bin/update_scholar_citations.py --force" ]] || exit 99\n'
            'exit 1\n'
        )
        command.chmod(0o755)
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", refresh_step["run"]],
            env={**os.environ, "PATH": str(Path.cwd()) + os.pathsep + os.environ["PATH"],
                 "REQUIRE_SCHOLAR": "true", "FORCE_UPDATE": "false"},
            timeout=5,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("No counts published", self.summary.read_text())

    @mock.patch.dict(os.environ, {"SCHOLAR_SERPAPI_KEY": "test-only-key"})
    def test_api_uses_configured_author_and_validates_profile(self):
        self.refresh(fallback=True)
        self.get.assert_called_once()
        call = self.get.call_args
        self.assertEqual(call.args[0], "https://serpapi.com/search")
        self.assertEqual(call.kwargs["params"], {
            "author_id": "profile", "engine": "google_scholar_author",
            "output": "html", "hl": "en", "num": 100, "api_key": "test-only-key",
        })
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertEqual(yaml.safe_load(self.snapshot.read_text())["papers"]["profile:abc"]["citations"], 1234)
        self.assertNotIn("test-only-key", self.summary.read_text() + self.snapshot.read_text())
        self.assertFalse(self.crossref.exists())

    @mock.patch.dict(os.environ, {"SCHOLAR_SERPAPI_KEY": "test-only-key"})
    def test_api_failure_redacts_key_and_preserves_data(self):
        self.get.side_effect = requests.Timeout("https://serpapi.com/search?api_key=test-only-key")
        with mock.patch.object(sys, "argv", ["updater", "--force"]):
            self.assertEqual(self.updater["main"](), 1)
        self.assertNotIn("test-only-key", self.summary.read_text())
        self.assertEqual(self.before, self.snapshot.read_bytes())
        self.assertFalse(self.crossref.exists())

    @mock.patch.dict(os.environ, {"SCHOLAR_SERPAPI_KEY": "test-only-key"})
    def test_api_fails_closed_on_wrong_profile_and_invalid_body(self):
        for status, content in (
            (401, self.profile), (302, self.profile), (429, self.profile),
            (200, self.profile.replace("profile%", "other%")), (200, '{"error": "request failed"}'),
        ):
            with self.subTest(status=status, content=content):
                self.get.return_value.status_code = status
                self.get.return_value.content = content.encode()
                with self.assertRaises(ValueError):
                    self.refresh()
                self.assertEqual(self.snapshot.read_bytes(), self.before)

    def test_one_request_cache_force_and_zero(self):
        self.refresh()
        self.get.assert_called_once()
        self.assertFalse(self.get.call_args.kwargs["allow_redirects"])
        self.assertIn("timeout", self.get.call_args.kwargs)
        self.assertEqual(yaml.safe_load(self.snapshot.read_text())["papers"]["profile:abc"]["citations"], 1234)
        self.refresh()
        self.get.assert_called_once()
        self.get.return_value.content = self.profile.replace("1,234", "").encode()
        self.refresh(force=True)
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(yaml.safe_load(self.snapshot.read_text())["papers"]["profile:abc"]["citations"], 0)

    def test_reverification_updates_date_without_changing_count(self):
        self.get.return_value.content = self.profile.replace("1,234", "7").encode()
        self.refresh()
        result = yaml.safe_load(self.snapshot.read_text())
        self.assertEqual(result["metadata"]["last_updated"], self.today)
        self.assertEqual(result["papers"]["profile:abc"]["citations"], 7)

    def test_invalid_or_incomplete_response_preserves_snapshot(self):
        for content in (
            "unusual traffic",
            self.profile.replace("gsc_a_ac", "missing"),
            self.profile.replace("1,234", "-1"),
            self.profile.replace("profile%", "other%"),
            self.profile.replace("abc", "other"),
            self.profile * 2,
            self.profile + '<button id="gsc_bpf_more">Show more</button>',
        ):
            with self.subTest(content=content):
                self.get.return_value.content = content.encode()
                with self.assertRaises(ValueError):
                    self.refresh()
                self.assertEqual(self.before, self.snapshot.read_bytes())

    def test_saved_profile_offline(self):
        page = Path("profile.html")
        page.write_text(self.profile)
        self.refresh(scholar_html=page, as_of="2025-02-02")
        self.get.assert_not_called()
        with self.assertRaises(ValueError):
            self.refresh(scholar_html=page, as_of="2025-02-01")
        self.assertEqual(yaml.safe_load(self.snapshot.read_text())["metadata"]["last_updated"], "2025-02-02")

    def test_blocked_profile_separate_fallback(self):
        for status in (302, 403, 429):
            with self.subTest(status=status):
                api = mock.Mock()
                api.json.return_value = {"message": {"items": [{"DOI": "10.1000/ABC", "is-referenced-by-count": 0}]}}
                self.get.side_effect = [mock.Mock(status_code=status, headers={}), api]
                self.refresh(fallback=True)
                self.assertIn(f"HTTP {status}", self.summary.read_text())
                self.assertEqual(self.before, self.snapshot.read_bytes())
                self.assertEqual(yaml.safe_load(self.crossref.read_text())["papers"], {"10.1000/abc": 0})

    def test_both_sources_unavailable_is_a_failure(self):
        self.crossref.write_text("metadata: {}\npapers: {}\n")
        saved = self.crossref.read_bytes()
        for items in ([], [{"DOI": "10.1000/other", "is-referenced-by-count": 10}],
                      [{"DOI": "10.1000/ABC", "is-referenced-by-count": None}]):
            api = mock.Mock()
            api.json.return_value = {"message": {"items": items}}
            self.get.side_effect = [requests.Timeout(), api]
            with self.assertRaises(ValueError):
                self.refresh(fallback=True)
            self.assertEqual(self.snapshot.read_bytes(), self.before)
            self.assertEqual(self.crossref.read_bytes(), saved)


if __name__ == "__main__":
    unittest.main()
