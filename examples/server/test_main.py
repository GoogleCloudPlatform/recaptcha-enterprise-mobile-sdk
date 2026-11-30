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

"""Unit tests for main.py; run `pip3 install -r requirements.txt` first."""

import http.client
import io
import json
import unittest
from unittest import mock

import main


def assessment(score=0.9, **token_properties):
    """Builds an Assessments API response; fields set to None are omitted."""
    token_properties = {"valid": True, "action": "login", **token_properties}
    return {
        "tokenProperties": {k: v for k, v in token_properties.items() if v is not None},
        "riskAnalysis": {} if score is None else {"score": score},
    }


class FakeSocket:
    """In-memory socket, so requests are handled without opening real ports."""

    def __init__(self, data: bytes):
        self.rfile, self.sent = io.BytesIO(data), bytearray()

    def makefile(self, *args, **kwargs):
        return self.rfile

    def sendall(self, data: bytes):
        self.sent += data


class BlockReasonTest(unittest.TestCase):

    def test_allows_valid_login_token_with_good_score(self):
        for score in (0.5, 0.9, 1):
            with self.subTest(score=score):
                self.assertIsNone(main.block_reason(assessment(score=score)))

    def test_blocks_everything_else(self):
        cases = [
            (assessment(score=0.1), "low score (0.1)"),
            (assessment(score=None), "missing action or numeric score"),
            (assessment(score="0.9"), "missing action or numeric score"),
            (assessment(action=None), "missing action or numeric score"),
            (assessment(action="signup"), "unexpected action 'signup'"),
            (assessment(valid=False, invalidReason="EXPIRED"), "invalid token (EXPIRED)"),
            (assessment(valid="true"), "unexpected assessment format"),
            ({}, "unexpected assessment format"),
        ]
        for payload, reason in cases:
            with self.subTest(payload=payload):
                self.assertEqual(main.block_reason(payload), reason)


class DemoServerTest(unittest.TestCase):

    def setUp(self):
        self.api = self.enterContext(mock.patch.object(main.requests, "post"))
        self.api.return_value.json.return_value = assessment()
        self.logger = self.enterContext(mock.patch.object(main, "logger"))
        self.enterContext(mock.patch.object(main.DemoServer, "log_message"))

    def post(self, body, path="/login", headers=None):
        """Sends a POST through DemoServer and returns (status, headers, JSON body)."""
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        headers = {"Content-Type": "application/json", "Content-Length": len(data)} | (headers or {})
        header_lines = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if v is not None)
        sock = FakeSocket(f"POST {path} HTTP/1.1\r\n{header_lines}\r\n".encode() + data)
        main.DemoServer(sock, ("127.0.0.1", 0), None)  # Handles the request on construction.
        response = http.client.HTTPResponse(FakeSocket(bytes(sock.sent)))
        response.begin()
        return response.status, response.headers, json.loads(response.read())

    @mock.patch.object(main, "SITE_KEY", "server-key")
    def test_verifies_token_with_server_site_key(self):
        status, headers, body = self.post({"token": "tok", "siteKey": "attacker-key"})
        self.assertEqual((status, body), (200, {"shouldBlock": False}))
        self.api.assert_called_once_with(
            main.RECAPTCHA_FULL_URL,
            headers={"X-Goog-Api-Key": main.API_KEY},
            json={"event": {"token": "tok", "siteKey": "server-key", "expectedAction": "login"}},
            timeout=10,
        )
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_blocks_and_logs_reason(self):
        self.api.return_value.json.return_value = assessment(valid=False, invalidReason="EXPIRED")
        status, _, body = self.post({"token": "tok"})
        self.assertEqual((status, body), (200, {"shouldBlock": True}))
        self.logger.warning.assert_called_once_with("Blocking login: %s", "invalid token (EXPIRED)")

    def test_rejects_malformed_requests(self):
        cases = [
            ({}, None),
            ({"token": ""}, None),
            ({"token": "   "}, None),
            ({"token": 123}, None),
            ("{not valid json", None),
            ("[]", None),
            ({"token": "tok"}, {"Content-Type": "text/plain"}),
            ({"token": "tok"}, {"Content-Type": None}),
            ({"token": "tok"}, {"Content-Length": None}),
            ({"token": "tok"}, {"Content-Length": "abc"}),
            ({"token": "tok"}, {"Content-Length": main.MAX_CONTENT_LENGTH + 1}),
        ]
        for body, headers in cases:
            with self.subTest(body=body, headers=headers):
                status, _, response = self.post(body, headers=headers)
                self.assertEqual(status, 400)
                self.assertIn("error", response)
        self.api.assert_not_called()

    def test_fails_closed_when_assessment_request_fails(self):
        self.api.return_value.raise_for_status.side_effect = main.requests.HTTPError("403")
        status, _, body = self.post({"token": "tok"})
        self.assertEqual((status, body["shouldBlock"]), (502, True))

    def test_unknown_path_returns_404(self):
        status, _, _ = self.post({"token": "tok"}, path="/other")
        self.assertEqual(status, 404)
        self.api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
