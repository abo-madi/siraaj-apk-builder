from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
from runner import WorkerHTTPError, worker_request_retry


class WorkerRetryTests(unittest.TestCase):
    @patch("runner.time.sleep")
    @patch("runner.worker_request")
    def test_retries_404_with_bounded_backoff_then_returns_response(self, request, sleep):
        expected = ({"content-type": "application/json"}, b'{"status":"building"}')
        request.side_effect = [WorkerHTTPError(404), WorkerHTTPError(404), expected]

        result = worker_request_retry("https://worker.example", "token", "/runner/jobs/test/config")

        self.assertEqual(result, expected)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(0.5), call(1.0)])

    @patch("runner.time.sleep")
    @patch("runner.worker_request")
    def test_does_not_retry_auth_or_other_http_errors(self, request, sleep):
        request.side_effect = WorkerHTTPError(401)

        with self.assertRaises(WorkerHTTPError) as raised:
            worker_request_retry("https://worker.example", "token", "/runner/jobs/test/config")

        self.assertEqual(raised.exception.status, 401)
        request.assert_called_once()
        sleep.assert_not_called()

    @patch("runner.time.sleep")
    @patch("runner.worker_request")
    def test_missing_job_retries_are_bounded(self, request, sleep):
        request.side_effect = WorkerHTTPError(404)

        with self.assertRaises(WorkerHTTPError):
            worker_request_retry("https://worker.example", "token", "/runner/jobs/test/config", attempts=3)

        self.assertEqual(request.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(0.5), call(1.0)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
