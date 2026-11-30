#  Copyright 2026 Google LLC
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.

import http.client
import io
import json
import os
import sys
import types
import unittest
from unittest import mock

# Allow running tests from the repo root or from examples/server/.
SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

# Provide a lightweight stub only if `requests` is not installed in the test
# environment; `requests.post` is always mocked in these unit tests.
try:
    import requests  # noqa: F401
except ModuleNotFoundError:
    _requests_stub = types.ModuleType("requests")
    _requests_stub.RequestException = Exception
    _requests_stub.post = None
    sys.modules["requests"] = _requests_stub

import main


class _FakeSocket:
    """In-memory socket for exercising BaseHTTPRequestHandler without binding ports."""

    def __init__(self, raw_request: bytes):
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode, *args, **kwargs):
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes):
        self._wfile.write(data)

    @property
    def response_bytes(self) -> bytes:
        return self._wfile.getvalue()


class _BytesSocket:
    """Minimal socket adapter for parsing raw HTTP response bytes with http.client."""

    def __init__(self, data: bytes):
        self._stream = io.BytesIO(data)

    def makefile(self, mode, *args, **kwargs):
        return self._stream


class _SilentDemoServer(main.DemoServer):
    """DemoServer subclass that suppresses per-request stderr access logs in tests."""

    def log_message(self, format, *args):  # noqa: A002
        pass


class DemoServerTest(unittest.TestCase):

    def _post(
        self,
        path,
        body,
        content_type="application/json; charset=utf-8",
        include_content_length=True,
    ):
        raw_body = body.encode("utf-8") if isinstance(body, str) else body
        header_lines = [f"POST {path} HTTP/1.1", "Host: localhost"]
        if content_type is not None:
            header_lines.append(f"Content-Type: {content_type}")
        if include_content_length:
            header_lines.append(f"Content-Length: {len(raw_body)}")
        raw_request = ("\r\n".join(header_lines) + "\r\n\r\n").encode("utf-8") + raw_body

        fake_sock = _FakeSocket(raw_request)
        _SilentDemoServer(fake_sock, ("127.0.0.1", 0), mock.MagicMock())

        response = http.client.HTTPResponse(_BytesSocket(fake_sock.response_bytes))
        response.begin()
        resp_body = response.read().decode("utf-8")
        return response.status, dict(response.getheaders()), json.loads(resp_body)

    @staticmethod
    def _mock_assessment_response(payload):
        response = mock.MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = payload
        return response

    @mock.patch.object(main, "SITE_KEY", "server-configured-site-key")
    @mock.patch.object(main.requests, "post")
    def test_client_site_key_is_ignored_and_server_site_key_used(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {"valid": True, "action": "login"},
                "riskAnalysis": {"score": 0.9},
            }
        )

        status, headers, body = self._post(
            "/login",
            json.dumps(
                {
                    "username": "alice",
                    "password": "secret",
                    "token": "test-token-123",
                    "siteKey": "attacker-supplied-site-key",
                }
            ),
        )

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": False})
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        mock_post.assert_called_once()
        sent_payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_payload["event"]["siteKey"], "server-configured-site-key")
        self.assertEqual(sent_payload["event"]["token"], "test-token-123")
        self.assertEqual(sent_payload["event"]["expectedAction"], "login")

    @mock.patch.object(main, "SITE_KEY", "server-configured-site-key")
    @mock.patch.object(main.requests, "post")
    def test_request_without_client_site_key_succeeds(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {"valid": True, "action": "login"},
                "riskAnalysis": {"score": 0.8},
            }
        )

        status, _, body = self._post("/login", json.dumps({"token": "valid-token"}))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": False})
        sent_payload = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_payload["event"]["siteKey"], "server-configured-site-key")

    @mock.patch.object(main.requests, "post")
    def test_invalid_token_blocks_even_with_high_score(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {
                    "valid": False,
                    "invalidReason": "EXPIRED",
                    "action": "login",
                },
                "riskAnalysis": {"score": 0.95},
            }
        )

        with self.assertLogs(main.logger, level="WARNING") as logs:
            status, _, body = self._post("/login", json.dumps({"token": "expired-token"}))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": True})
        self.assertTrue(any("EXPIRED" in msg for msg in logs.output))

    @mock.patch.object(main.requests, "post")
    def test_non_boolean_valid_property_blocks(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {"valid": "true", "action": "login"},
                "riskAnalysis": {"score": 0.95},
            }
        )

        status, _, body = self._post("/login", json.dumps({"token": "tok"}))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": True})

    @mock.patch.object(main.requests, "post")
    def test_unexpected_action_blocks(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {"valid": True, "action": "signup"},
                "riskAnalysis": {"score": 0.95},
            }
        )

        with self.assertLogs(main.logger, level="WARNING") as logs:
            status, _, body = self._post("/login", json.dumps({"token": "wrong-action-token"}))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": True})
        self.assertTrue(any("signup" in msg for msg in logs.output))

    @mock.patch.object(main.requests, "post")
    def test_valid_token_low_score_blocks(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {"valid": True, "action": "login"},
                "riskAnalysis": {"score": 0.2},
            }
        )

        status, _, body = self._post("/login", json.dumps({"token": "low-score-token"}))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": True})

    @mock.patch.object(main.requests, "post")
    def test_missing_risk_score_blocks(self, mock_post):
        mock_post.return_value = self._mock_assessment_response(
            {
                "tokenProperties": {"valid": True, "action": "login"},
                "riskAnalysis": {},
            }
        )

        status, _, body = self._post("/login", json.dumps({"token": "no-score-token"}))

        self.assertEqual(status, 200)
        self.assertEqual(body, {"shouldBlock": True})

    @mock.patch.object(main.requests, "post")
    def test_missing_token_returns_400(self, mock_post):
        for payload in [{}, {"token": ""}, {"token": "   "}, {"token": 123}]:
            with self.subTest(payload=payload):
                status, _, body = self._post("/login", json.dumps(payload))
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        mock_post.assert_not_called()

    @mock.patch.object(main.requests, "post")
    def test_malformed_json_returns_400(self, mock_post):
        for raw_body in ["{not valid json", "[]", '"just a string"']:
            with self.subTest(raw_body=raw_body):
                status, _, body = self._post("/login", raw_body)
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        mock_post.assert_not_called()

    @mock.patch.object(main.requests, "post")
    def test_invalid_or_missing_content_type_returns_400(self, mock_post):
        for content_type in ["text/plain", None]:
            with self.subTest(content_type=content_type):
                status, _, body = self._post(
                    "/login",
                    json.dumps({"token": "tok"}),
                    content_type=content_type,
                )
                self.assertEqual(status, 400)
                self.assertIn("error", body)
        mock_post.assert_not_called()

    @mock.patch.object(main.requests, "post")
    def test_missing_content_length_returns_400(self, mock_post):
        status, _, body = self._post(
            "/login",
            json.dumps({"token": "tok"}),
            include_content_length=False,
        )
        self.assertEqual(status, 400)
        self.assertIn("error", body)
        mock_post.assert_not_called()

    @mock.patch.object(main.requests, "post")
    def test_upstream_failure_fails_closed(self, mock_post):
        mock_post.side_effect = main.requests.RequestException("network error")

        status, _, body = self._post("/login", json.dumps({"token": "tok"}))

        self.assertEqual(status, 502)
        self.assertTrue(body.get("shouldBlock"))

    @mock.patch.object(main.requests, "post")
    def test_unknown_path_returns_404(self, mock_post):
        status, _, body = self._post("/other", json.dumps({"token": "tok"}))
        self.assertEqual(status, 404)
        self.assertIn("error", body)
        mock_post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
