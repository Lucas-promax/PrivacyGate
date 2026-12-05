from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
import httpx

from gateway.api import create_app
from gateway.config import Route, Settings
from gateway.privacy import TOKEN


class ProfileTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "profiles-data"
        self.env = self.enterContext(patch.dict(os.environ, {
            "PG_PROFILE_A_KEY": "provider-a-key", "PG_PROFILE_B_KEY": "provider-b-key",
            "PG_MAPPING_TEST_KEY": "A" * 43,
        }))
        self.captured = []
        self.settings = Settings({"main": Route(
            "https://alpha.example/v1", "alpha-model", api_key_env="PG_PROFILE_A_KEY", gate2=False, restore_pii=True,
        )})
        self.client = self.enterContext(self.client_for(self.settings))
        self.alpha = self.client.get("/admin/profiles").json()["default_profile_id"]

    def client_for(self, settings=None):
        app = create_app(settings, data_dir=self.root, transport=httpx.MockTransport(self.upstream), authenticated=False)
        return TestClient(app, base_url="http://127.0.0.1:8787")

    def upstream(self, request):
        body = json.loads(request.content)
        text = body["messages"][-1]["content"]
        self.captured.append((request.url.host, request.headers.get("authorization"), body["model"], text))
        return httpx.Response(200, json={"choices": [{"index": 0, "message": {
            "role": "assistant", "content": text,
        }, "finish_reason": "stop"}]})

    def create_beta(self, **options):
        response = self.client.post("/admin/profiles", json={
            "name": "用户乙",
            "routes": {"main": {"base_url": "https://beta.example/v1", "model": "beta-model",
                               "api_key_env": "PG_PROFILE_B_KEY", "gate2": False, "restore_pii": True}},
            **options,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def configure(self, key, **settings):
        response = self.client.patch(f"/admin/profiles/{key}", json=settings)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def session(self, key):
        response = self.client.post(f"/admin/profiles/{key}/sessions", json={"model": "main"})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def complete(self, key, text, *, session=None, client=None):
        path = f"/profiles/{key}" if key else ""
        headers = {"X-PrivacyGate-Session": session} if session else {}
        return (client or self.client).post(f"{path}/v1/chat/completions", headers=headers, json={
            "model": "main", "messages": [{"role": "user", "content": text}],
        })

    def assert_content(self, response, content):
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["choices"][0]["message"]["content"], content)

    def test_profiles_route_and_audit_independently_and_legacy_is_fixed(self):
        beta = self.create_beta()
        self.configure(beta, name="用户乙新名称", workspace="/tmp/profiles-demo")
        with ThreadPoolExecutor() as pool:
            first = pool.submit(self.complete, self.alpha, "alpha message")
            second = pool.submit(self.complete, beta, "beta message")
            a, b = first.result(), second.result()
        self.assert_content(a, "alpha message")
        self.assert_content(b, "beta message")
        self.assertIn(("alpha.example", "Bearer provider-a-key", "alpha-model", "alpha message"), self.captured)
        self.assertIn(("beta.example", "Bearer provider-b-key", "beta-model", "beta message"), self.captured)

        legacy = self.complete(None, "legacy")
        self.assert_content(legacy, "legacy")
        self.assertEqual(self.captured[-1][0], "alpha.example")
        for key, result in ((self.alpha, a), (beta, b)):
            self.assertTrue((self.root / "profiles" / key / "settings.json").exists())
            self.assertTrue((self.root / "profiles" / key / "privacy.sqlite3").exists())
            audit = self.client.get(f"/admin/profiles/{key}/audit?model=main&action=completed").json()["events"]
            self.assertIn(result.headers["x-request-id"], [event["request_id"] for event in audit])
        self.assertEqual(self.client.get(f"/admin/profiles/{beta}/audit/{a.headers['x-request-id']}").status_code, 404)

    def test_disabled_profile_and_conflicting_update(self):
        beta = self.create_beta()
        self.configure(beta, enabled=False, config_version=1)
        self.assertEqual(self.complete(beta, "do not send").status_code, 403)
        self.assertFalse(self.captured)
        self.assertEqual(self.client.patch(f"/admin/profiles/{beta}", json={
            "config_version": 1, "enabled": True,
        }).status_code, 409)
        self.configure(beta, enabled=True, config_version=2)
        self.assert_content(self.complete(beta, "enabled"), "enabled")

    def test_encrypted_mapping_survives_restart_in_its_own_session(self):
        beta = self.create_beta(mapping_mode="session")
        self.configure(self.alpha, mapping_mode="persistent", mapping_key_env="PG_MAPPING_TEST_KEY")
        session = self.session(self.alpha)
        original = "fixture@example.com"
        first = self.complete(self.alpha, f"邮箱 {original}。", session=session)
        self.assert_content(first, f"邮箱 {original}。")
        self.assertEqual(first.headers["x-privacygate-mapping"], "persistent")
        token = TOKEN.search(self.captured[-1][-1]).group()
        self.assertNotIn(original, self.captured[-1][-1])
        repeated = self.complete(self.alpha, f"邮箱 {original}。", session=session)
        self.assert_content(repeated, f"邮箱 {original}。")
        self.assertIn(token, self.captured[-1][-1])

        path = self.root / "profiles" / self.alpha / "privacy.sqlite3"
        with sqlite3.connect(path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mappings").fetchone()[0], 1)
        self.assertNotIn(original.encode(), path.read_bytes())
        summary_path = f"/admin/profiles/{self.alpha}/sessions/{session}/mappings"
        summary = self.client.get(summary_path).json()["mappings"]
        self.assertEqual([(item["placeholder"], item["entity_type"]) for item in summary], [(token, "email")])
        self.assertNotIn(original, json.dumps(summary))
        self.assertEqual(self.client.get(f"/admin/profiles/{beta}/sessions/{session}/mappings").status_code, 404)
        self.assert_content(self.complete(beta, token, session=self.session(beta)), token)
        self.assertEqual(self.complete(beta, token, session=session).status_code, 404)
        self.assert_content(self.complete(self.alpha, token, session=self.session(self.alpha)), token)
        self.assert_content(self.complete(self.alpha, token), token)

        with self.client_for() as restarted:
            self.assert_content(self.complete(self.alpha, token, session=session, client=restarted), original)
            self.assertEqual(restarted.get(
                f"/admin/profiles/{self.alpha}/audit/{first.headers['x-request-id']}"
            ).status_code, 200)
            response = restarted.get(f"/admin/profiles/{self.alpha}/backup")
            self.assertEqual(response.status_code, 200)
            with ZipFile(BytesIO(response.content)) as backup:
                self.assertEqual(set(backup.namelist()), {"settings.json", "privacy.sqlite3"})
                self.assertEqual(json.loads(backup.read("settings.json"))["id"], self.alpha)
                self.assertNotIn(original.encode(), backup.read("privacy.sqlite3"))

    def test_memory_map_and_missing_encryption_key(self):
        self.configure(self.alpha, mapping_mode="session")
        session = self.session(self.alpha)
        self.assert_content(self.complete(self.alpha, "fixture@example.com", session=session), "fixture@example.com")
        token = TOKEN.search(self.captured[-1][-1]).group()
        self.assert_content(self.complete(self.alpha, token, session=session), "fixture@example.com")
        with self.client_for() as restarted:
            self.assert_content(self.complete(self.alpha, token, session=session, client=restarted), token)

        self.env.pop("PG_MAPPING_TEST_KEY")
        profile = self.configure(self.alpha, mapping_mode="persistent", mapping_key_env="PG_MAPPING_TEST_KEY")
        self.assertEqual(profile["effective_mapping_mode"], "request")
        self.assertEqual(self.complete(self.alpha, token, session=session).status_code, 404)
        result = self.complete(self.alpha, "fixture@example.com", session=self.session(self.alpha))
        self.assert_content(result, "fixture@example.com")
        self.assertEqual(result.headers["x-privacygate-mapping"], "request")
