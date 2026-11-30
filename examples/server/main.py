#  Copyright 2022 Google LLC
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

"""Local reCAPTCHA Enterprise verification server for the Android and iOS demo apps."""

from contextlib import suppress
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import logging
import os

import requests


DEFAULT_HOST_NAME = "localhost"
DEFAULT_SERVER_PORT = 8080
CLOUD_PROJECT_NUMBER = os.environ.get("CLOUD_PROJECT_NUMBER", "CLOUD_PROJECT_NUMBER")
API_KEY = os.environ.get("API_KEY", "API_KEY")
# Configure the reCAPTCHA site key server-side and never trust a client-supplied
# siteKey from the request body; otherwise an attacker could submit a valid token
# generated against their own site key.
SITE_KEY = os.environ.get("RECAPTCHA_SITE_KEY", "YOUR_SITE_KEY")
EXPECTED_ACTION = "login"
SCORE_THRESHOLD = 0.5
MAX_CONTENT_LENGTH = 64 * 1024

RECAPTCHA_FULL_URL = (
    "https://recaptchaenterprise.googleapis.com/v1/projects/"
    f"{CLOUD_PROJECT_NUMBER}/assessments"
)

logger = logging.getLogger(__name__)


def fetch_assessment(token: str, site_key: str) -> dict:
    """Creates a reCAPTCHA Enterprise assessment for the token."""
    response = requests.post(
        RECAPTCHA_FULL_URL,
        headers={"X-Goog-Api-Key": API_KEY},
        json={"event": {"token": token, "siteKey": site_key, "expectedAction": EXPECTED_ACTION}},
        timeout=10,
    )
    response.raise_for_status()
    return response.json()


def block_reason(assessment: dict) -> str | None:
    """Returns why the login should be blocked, or None to allow it.

    Fails closed: only a valid token for EXPECTED_ACTION with a numeric score of at
    least SCORE_THRESHOLD is allowed.
    """
    match assessment:
        case {
            "tokenProperties": {"valid": True, "action": action},
            "riskAnalysis": {"score": int() | float() as score},
        } if action == EXPECTED_ACTION:
            return None if score >= SCORE_THRESHOLD else f"low score ({score})"
        case {"tokenProperties": {"valid": True, "action": action}} if action != EXPECTED_ACTION:
            return f"unexpected action {action!r}"
        case {"tokenProperties": {"valid": True}}:
            return "missing action or numeric score"
        case {"tokenProperties": {"invalidReason": reason}}:
            return f"invalid token ({reason})"
        case _:
            return "unexpected assessment format"


class DemoServer(BaseHTTPRequestHandler):

    def do_POST(self) -> None:
        if self.path == "/login":
            self._send_json(*self._handle_login())
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def _handle_login(self) -> tuple[HTTPStatus, dict]:
        if (token := self._read_token()) is None:
            return HTTPStatus.BAD_REQUEST, {"error": "Expected JSON with a non-empty 'token'"}
        try:
            # Always use the server-configured SITE_KEY; ignore any client-supplied siteKey.
            assessment = fetch_assessment(token, SITE_KEY)
        except (requests.RequestException, ValueError) as exc:
            logger.error("Assessment request failed: %s", exc)
            return HTTPStatus.BAD_GATEWAY, {"shouldBlock": True, "error": "Assessment error"}
        if reason := block_reason(assessment):
            logger.warning("Blocking login: %s", reason)
        return HTTPStatus.OK, {"shouldBlock": reason is not None}

    def _read_token(self) -> str | None:
        """Returns the non-empty 'token' string from the JSON body, or None if malformed."""
        with suppress(ValueError):  # Invalid Content-Length, UTF-8, or JSON.
            length = int(self.headers.get("Content-Length", 0))
            is_json = self.headers.get_content_type() == "application/json"
            if is_json and 0 < length <= MAX_CONTENT_LENGTH:
                match json.loads(self.rfile.read(length)):
                    case {"token": str(token)} if token.strip():
                        return token
        return None

    def _send_json(self, status: HTTPStatus, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with (
        HTTPServer((DEFAULT_HOST_NAME, DEFAULT_SERVER_PORT), DemoServer) as server,
        suppress(KeyboardInterrupt),
    ):
        print(f"Server started http://{DEFAULT_HOST_NAME}:{DEFAULT_SERVER_PORT}")
        server.serve_forever()
    print("Server stopped.")
