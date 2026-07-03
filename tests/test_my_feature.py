from __future__ import annotations

import unittest

from careflow.config import Config
from careflow.my_feature import run_feature


class MyFeatureTests(unittest.TestCase):
    def test_run_feature_returns_greeting_payload(self) -> None:
        config = Config(
            app_name="CareFlow Test",
            host="127.0.0.1",
            port=0,
            data_dir="/tmp",
            database_path="/tmp/test.db",
            worker_enabled=False,
            hold_minutes=5,
            llm_api_url="",
            llm_api_key="",
            llm_model="test-model",
            smtp_host="",
            smtp_port=587,
            smtp_user="",
            smtp_password="",
            smtp_from="test@example.com",
            smtp_tls=True,
            calendar_mode="mock",
            google_client_id="",
            google_client_secret="",
            google_refresh_token="",
        )

        result = run_feature({"name": "Ava", "message": "Connected"}, config)

        self.assertTrue(result["ok"])
        self.assertEqual(result["feature"], "my_feature")
        self.assertEqual(result["received"]["name"], "Ava")
        self.assertEqual(result["received"]["message"], "Connected")
        self.assertIn("CareFlow Test", result["app"])


if __name__ == "__main__":
    unittest.main()
