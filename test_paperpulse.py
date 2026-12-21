import csv
import io
import os
import re
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import app
import workflow


class WorkflowTests(unittest.TestCase):
    def test_page_parser_accepts_sections_and_rejects_duplicates(self):
        paper = workflow.parse_paper("A study", "", "[Page Abstract]\nFirst.\n[Page 2]\nSecond.")
        self.assertEqual([p["page"] for p in paper["pages"]], ["Abstract", "2"])
        with self.assertRaisesRegex(workflow.InputError, "unique"):
            workflow.parse_paper("A study", "", "[Page 1]\nFirst.\n[Page 1]\nSecond.")

    def test_quote_checks_page_and_accepts_whitespace(self):
        claim = {"quote": "Café\n   scores", "page": " 1 "}
        pages = [{"page": "1", "text": "Cafe\u0301 scores rose."}]
        self.assertTrue(workflow.quote_result(claim, pages)[0])
        self.assertFalse(workflow.quote_result({**claim, "page": "2"}, pages)[0])
        self.assertFalse(workflow.quote_result({**claim, "quote": "Café sales"}, pages)[0])

    def test_all_30_assignment_quote_cases(self):
        fixture = Path(__file__).parent / "fixtures" / "validation-cases.csv"
        with fixture.open(encoding="utf-8", newline="") as file:
            cases = list(csv.DictReader(file))
        self.assertEqual(len(cases), 30)
        for case in cases:
            with self.subTest(case=case["Case"]):
                claim = {"quote": case["Proposed quote"] or None, "page": case["Page"] or None}
                match, reason = workflow.quote_result(claim, workflow.SAMPLE["paper"]["pages"])
                self.assertEqual(match, case["Expected quote match"] == "true")
                self.assertEqual(reason, case["PaperPulse reason"])

    def test_live_workflow_passes_validated_study_data_to_findings(self):
        demo = workflow.SAMPLE
        expected_study = demo["claims"][:2]
        out = [{"claims": expected_study}, {"claims": demo["claims"][2:]}, {"references": demo["references"]}]
        with patch.dict(os.environ, {"LLM_API_KEY": "fixture", "LLM_FAST_MODEL": "fast-fixture"}):
            with patch.object(workflow, "completion", side_effect=out) as completion:
                run = workflow.analyze(demo["paper"], "fast")
                self.assertEqual(completion.call_args_list[1].args[2]["study"], expected_study)
        self.assertTrue(run["claims"][3]["match"])
        self.assertFalse(run["claims"][4]["match"])
        self.assertEqual(run["references"][0]["grade"], "")

    def test_bad_model_output_stops_chain(self):
        with patch.dict(os.environ, {"LLM_API_KEY": "fixture", "LLM_FAST_MODEL": "fast-fixture"}):
            with patch.object(workflow, "completion", return_value={"claims": [None]}) as completion:
                with self.assertRaises(workflow.ModelError):
                    workflow.analyze(workflow.SAMPLE["paper"], "fast")
        self.assertEqual(completion.call_count, 1)


class WebsiteTests(unittest.TestCase):
    def test_sample_review_export_and_citation(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(app, "DB_PATH", Path(temp) / "test.sqlite3"):
            with app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler) as server:
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    self.exercise_site(server.server_port)
                finally:
                    server.shutdown()
                    worker.join()

    def exercise_site(self, port):
        def request(path, form=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET" if form is None else "POST", path, None if form is None else urlencode(form),
                             {} if form is None else {"Content-Type": "application/x-www-form-urlencoded"})
                res = conn.getresponse()
                return res.status, res.getheader("Location"), res.read().decode("utf-8-sig")
            finally:
                conn.close()
        status, _, home = request("/")
        self.assertEqual(status, 200)
        token = re.search(r'name="token" value="([^"]+)"', home)[1]
        self.assertEqual(request("/analyze", {"mode": "demo", "token": "bad"})[0], 403)
        status, location, _ = request("/analyze", {"mode": "demo", "token": token})
        self.assertEqual((status, location), (303, "/?run=1"))
        self.assertIn("Mean quiz scores reached 90%", request(location)[2])
        review = {"token": token, "run_id": "1", "section": "claims"}
        self.assertEqual(request("/review", {**review, "index": "4", "grade": "Correct"})[0], 400)
        self.assertEqual(request("/review", {**review, "index": "3", "grade": "Wrong", "note": "Quiz scores only."})[0], 303)
        self.assertEqual(request("/review", {**review, "index": "2", "grade": "Correct"})[0], 303)
        logs = list(csv.DictReader(io.StringIO(request("/export/flagged")[2])))
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0]["Note"], "Quiz scores only.")
        self.assertIn("Mean quiz scores increased", request("/matrix")[2])
        citation = {**review, "section": "references", "index": "0", "grade": "Correct"}
        self.assertEqual(request("/review", citation)[0], 400)
        self.assertEqual(request("/review", {**citation, "grade": "Unverifiable"})[0], 303)
        self.assertIn("Unverifiable", request("/export/audit")[2])


if __name__ == "__main__":
    unittest.main()
