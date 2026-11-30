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
MAX_CONTENT_LENGTH = 65536

RECAPTCHA_FULL_URL = (
    f"https://recaptchaenterprise.googleapis.com/v1/projects/"
    f"{CLOUD_PROJECT_NUMBER}/assessments"
)

logger = logging.getLogger(__name__)


class DemoServer(BaseHTTPRequestHandler):

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _fetch_assessment(self, token: str, site_key: str) -> dict:
        response = requests.post(
            RECAPTCHA_FULL_URL,
            headers={"X-Goog-Api-Key": API_KEY},
            json={
                "event": {
                    "token": token,
                    "siteKey": site_key,
                    "expectedAction": EXPECTED_ACTION,
                }
            },
            timeout=10,
        )
        response.raise_for_status()
        return response.json()

    def _should_block(self, score: float) -> bool:
        return score < 0.5

    def _evaluate_assessment(self, assessment: object) -> bool:
        if not isinstance(assessment, dict):
            logger.warning("Unexpected assessment payload type; blocking request.")
            return True

        token_properties = assessment.get("tokenProperties")
        if not isinstance(token_properties, dict):
            logger.warning("Assessment missing tokenProperties; blocking request.")
            return True

        if token_properties.get("valid") is not True:
            logger.warning(
                "Invalid reCAPTCHA token (invalidReason=%s); blocking request.",
                token_properties.get("invalidReason"),
            )
            return True

        action = token_properties.get("action")
        if action != EXPECTED_ACTION:
            logger.warning(
                "Unexpected reCAPTCHA action %r (expected %r); blocking request.",
                action,
                EXPECTED_ACTION,
            )
            return True

        risk_analysis = assessment.get("riskAnalysis")
        score = (
            risk_analysis.get("score")
            if isinstance(risk_analysis, dict)
            else None
        )
        if score is None or isinstance(score, bool) or not isinstance(score, (int, float)):
            logger.warning("Assessment missing numeric riskAnalysis.score; blocking request.")
            return True

        return self._should_block(score)

    def do_POST(self):
        if self.path != "/login":
            self._send_json(404, {"error": "Not found"})
            return

        raw_content_type = self.headers.get("content-type")
        if not raw_content_type or self.headers.get_content_type() != "application/json":
            self._send_json(400, {"error": "Content-Type must be application/json"})
            return

        raw_length = self.headers.get("content-length")
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            self._send_json(400, {"error": "Invalid or missing Content-Length header"})
            return

        if length < 0 or length > MAX_CONTENT_LENGTH:
            self._send_json(400, {"error": "Invalid request body size"})
            return

        try:
            body = self.rfile.read(length).decode("utf-8")
            content = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "Invalid JSON body"})
            return

        if not isinstance(content, dict):
            self._send_json(400, {"error": "JSON body must be an object"})
            return

        token = content.get("token")
        if not isinstance(token, str) or not token.strip():
            self._send_json(400, {"error": "Missing or invalid 'token' field"})
            return

        # Always use the server-configured SITE_KEY; ignore any client-supplied siteKey.
        try:
            assessment = self._fetch_assessment(token, SITE_KEY)
        except (requests.RequestException, ValueError) as exc:
            logger.error("Failed to fetch reCAPTCHA assessment: %s", type(exc).__name__)
            self._send_json(
                502,
                {"shouldBlock": True, "error": "Assessment verification failed"},
            )
            return

        should_block = self._evaluate_assessment(assessment)
        response_payload = {"shouldBlock": should_block}
        logger.info("Assessment evaluated: shouldBlock=%s", should_block)
        self._send_json(200, response_payload)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    webServer = HTTPServer((DEFAULT_HOST_NAME, DEFAULT_SERVER_PORT), DemoServer)
    print(f"Server started http://{DEFAULT_HOST_NAME}:{DEFAULT_SERVER_PORT}")

    try:
        webServer.serve_forever()
    except KeyboardInterrupt:
        pass

    webServer.server_close()
    print("Server stopped.")
