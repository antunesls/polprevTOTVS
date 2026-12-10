import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

import src.protheus_api as protheus_api
from src.protheus_api import ProtheusAPI


BASE = {"base_url": "https://appserver:8080/rest", "api_username": "u", "api_password": "p"}


class VerifySslTest(unittest.TestCase):
    def setUp(self):
        protheus_api._insecure_warning_shown = False

    def test_verify_ssl_defaults_to_true(self):
        api = ProtheusAPI(dict(BASE))
        self.assertTrue(api.verify_ssl)

    def test_insecure_mode_warns_once(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            ProtheusAPI(dict(BASE, verify_ssl=False))
            ProtheusAPI(dict(BASE, verify_ssl=False))
        self.assertEqual(stderr.getvalue().count("Verify SSL desligado"), 1)

    def test_requests_use_configured_verify_flag(self):
        api = ProtheusAPI(dict(BASE))
        with patch("src.protheus_api.requests.post") as post:
            post.return_value.status_code = 401
            api.authenticate()
        self.assertTrue(post.call_args.kwargs["verify"])


if __name__ == "__main__":
    unittest.main()
