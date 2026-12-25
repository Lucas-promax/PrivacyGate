from io import BytesIO
from base64 import b64encode
import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from zlib import compress, crc32

from fastapi.testclient import TestClient
import httpx

from gateway.api import create_app


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.sent = []
        self.answer = None
        self.app = create_app(data_dir=self.root, transport=httpx.MockTransport(self.upstream))
        self.client = self.enterContext(TestClient(self.app))

    def upstream(self, request):
        body = json.loads(request.content)
        text = body["messages"][-1]["content"]
        self.sent.append((request.url.host, request.headers.get("authorization"), body["model"], text))
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": self.answer if self.answer is not None else text,
        }}]})

    def account(self, name):
        data = {"username": name, "password": "fixture-password"}
        response = self.client.post("/auth/register", json=data)
        self.assertEqual(response.status_code, 201, response.text)
        result = self.client.post("/auth/login", json=data)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def headers(self, account):
        return {"Authorization": f"Bearer {account['token']}"}

    def route(self, login, alias="one", **changes):
        data = {"base_url": f"https://{alias}.example/v1", "model": f"{alias}-model",
                "api_key": f"fixture-upstream-{alias}", **changes}
        result = self.client.put(f"/account/routes/{alias}", headers=self.headers(login), json=data)
        self.assertEqual(result.status_code, 200, result.text)
        if data["api_key"]:
            self.assertNotIn(data["api_key"], result.text)
        return result.json()

    def harness(self, login):
        result = self.client.post("/account/tokens", headers=self.headers(login), json={"label": "MiniAgent"})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def complete(self, token, text, path="/v1/chat/completions"):
        return self.client.post(path, headers=self.headers(token), json={
            "model": "default", "messages": [{"role": "user", "content": text}],
        })

    def test_password_change_keeps_only_current_login_and_harness(self):
        first = self.account("alice")
        owner = self.headers(first)
        login = {"username": "alice", "password": "fixture-password"}
        second = self.headers(self.client.post("/auth/login", json=login).json())
        harness = self.headers(self.harness(first))
        path = "/account/password"
        change = {"current_password": login["password"], "new_password": "different-password"}
        self.assertEqual(self.client.put(path, headers=harness, json=change).status_code, 401)
        for invalid in ({"current_password": "wrong"}, {"new_password": "short"},
                        {"new_password": login["password"]}, {"username": "admin"}):
            self.assertIn(self.client.put(path, headers=owner, json={**change, **invalid}).status_code, (400, 403))
        self.client.put(path, headers=owner, json=change).raise_for_status()
        self.assertEqual(self.client.get("/account/routes", headers=owner).status_code, 200)
        self.assertEqual(self.client.get("/account/routes", headers=second).status_code, 401)
        self.assertEqual(self.client.get("/v1/models", headers=harness).status_code, 200)
        self.assertEqual(self.client.post("/auth/login", json=login).status_code, 401)
        with TestClient(create_app(data_dir=self.root)) as restarted:
            restarted.post("/auth/login", json={**login, "password": change["new_password"]}).raise_for_status()

    def test_transfer_portable_and_authenticated_snapshot(self):
        alice, bob = self.account("alice"), self.account("bob")
        a, b = self.headers(alice), self.headers(bob)
        self.route(alice)
        key = alice["profile_id"]
        token = self.harness(alice)
        self.client.post("/account/semantic/rules", headers=a, json={"name": "测试", "text": "隐去财务信息"}).raise_for_status()
        self.complete(token, "demo@example.com").raise_for_status()
        base = f"/admin/profiles/{key}"
        self.client.post(base + "/sessions", headers=a, json={"model": "default"}).raise_for_status()
        portable = self.client.get("/account/export", headers=a).raise_for_status().json()
        backup = self.client.get("/account/backup", headers=a).raise_for_status().json()
        self.assertEqual(len(portable["history"]["audit"]), 1)
        self.assertEqual(len(portable["history"]["sessions"]), 1)
        self.assertNotIn("demo@example.com", str(portable))
        self.assertNotIn("credential_id", str(portable))
        self.assertNotIn("隐去财务信息", str(backup))
        for data in (portable, backup):
            for secret in (token["token"], "fixture-password", "fixture-upstream-one", key):
                self.assertNotIn(secret, str(data))
        self.assertEqual(self.client.get("/account/backup", headers=self.headers(token)).status_code, 401)

        def restore(user, data, version=None):
            headers = self.headers(user)
            if version is None:
                version = self.client.get("/admin/profiles/" + user["profile_id"], headers=headers).json()["config_version"]
            return self.client.post("/account/import", headers=headers, json={"config_version": version, "data": data})

        self.assertEqual(restore(bob, backup).status_code, 400)
        self.assertEqual(restore(alice, {**backup, "payload": "AAAA" + backup["payload"][4:]}).status_code, 400)
        self.assertEqual(restore(alice, portable, 0).status_code, 409)
        self.assertEqual(restore(bob, {**portable, "settings": {**portable["settings"], "enabled": False}}).status_code, 400)
        self.assertEqual(restore(bob, portable).raise_for_status().json()["rules"], 1)
        self.assertFalse(self.client.get("/account/routes", headers=b).json()["routes"][0]["has_api_key"])
        self.assertEqual(self.client.get("/admin/audit", headers=b).json()["events"], [])
        self.client.delete("/account/routes/one", headers=a).raise_for_status()
        db = self.app.state.gateway.profiles.db(key)
        with db.connect() as connection:
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM audit_events")
        self.assertTrue(restore(alice, backup).raise_for_status().json()["backup"])
        restore(alice, backup).raise_for_status()
        self.assertEqual(len(db.events()), 1)
        self.assertEqual(len(db.sessions(100, 0)), 1)
        self.complete(token, "hello").raise_for_status()
        self.assertEqual(self.sent[-1][1], "Bearer fixture-upstream-one")

    def test_restore_rolls_back_failed_settings_write(self):
        from unittest.mock import patch
        from gateway.profiles import atomic_json

        alice = self.account("alice")
        self.route(alice)
        headers = self.headers(alice)
        backup = self.client.get("/account/backup", headers=headers).json()
        self.client.delete("/account/routes/one", headers=headers).raise_for_status()
        store = self.app.state.gateway.profiles
        key = alice["profile_id"]
        before = store.get(key)

        def write(path, data):
            if path.name == "settings.json":
                raise OSError("disk full")
            atomic_json(path, data)

        with patch("gateway.storage.persistence.atomic_json", side_effect=write):
            result = self.client.post("/account/import", headers=headers,
                                      json={"config_version": before.config_version, "data": backup})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(store.get(key), before)
        self.assertFalse((store.profiles / key / "avatar.json").exists())
        with store.db(key).connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM upstream_keys").fetchone()[0], 0)

    def test_export_full_inference_result_uses_capture_lifetime(self):
        alice, bob = self.account("alice"), self.account("bob")
        self.route(alice)
        owner = self.headers(alice)
        self.client.put("/account/debug", headers=owner, json={"enabled": True}).raise_for_status()
        self.answer = "长回复" * 10000
        request = self.complete(self.harness(alice), "input@example.com").raise_for_status()
        path = "/account/debug/" + request.headers["x-request-id"] + "/result"
        data = self.client.get(path, headers=owner).raise_for_status().json()
        self.assertEqual(data["result"], request.json())
        self.assertNotIn("input@example.com", str(data))
        self.assertEqual(self.client.get(path, headers=self.headers(bob)).status_code, 404)
        self.client.put("/account/debug", headers=owner, json={"enabled": False}).raise_for_status()
        self.assertEqual(self.client.get(path, headers=owner).status_code, 404)

    def test_migration_preserves_existing_admin_named_user(self):
        import sqlite3
        from gateway.accounts import Accounts, password_hash
        from gateway.profiles import ProfileStore

        store = ProfileStore(self.root / "legacy")
        profile = store.create({"name": "admin"})
        with sqlite3.connect(store.root / "accounts.sqlite3") as db:
            db.execute("CREATE TABLE accounts(username TEXT PRIMARY KEY, profile_id TEXT UNIQUE, "
                       "salt BLOB, password_hash BLOB)")
            salt = b"migration-fixture"
            db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?)",
                       ("admin", profile.id, salt, password_hash("existing-password", salt)))
        db.close()
        accounts = Accounts(store)
        login = {"username": "admin", "password": "existing-password"}
        existing = accounts.login(login)
        self.assertFalse(existing["is_admin"])
        self.assertEqual(existing["profile_id"], profile.id)
        accounts.grant_admin("admin")
        self.assertTrue(accounts.login(login)["is_admin"])

    def test_review_expiry_and_disconnect_do_not_forward(self):
        from threading import Event
        from unittest.mock import patch
        from gateway.errors import GatewayError

        owner = self.account("alice")
        self.route(owner, level=3, policies=["Hide plans"])
        service = self.app.state.gateway
        service.privacy.ner.detect = lambda _: []
        service.privacy.redactor.analyze = lambda *_: "- plan"
        service.privacy.redactor.rewrite = lambda text, _: text
        for disconnected in (True, False):
            stop = Event()
            if disconnected:
                stop.set()
            clock = [0, 1, 1] if disconnected else [0, 61, 61]
            with patch("gateway.review.monotonic", side_effect=clock), self.assertRaises(GatewayError) as error:
                service.complete({"model": "default", "messages": [{"role": "user", "content": "plan"}]},
                                 profile_id=owner["profile_id"], disconnected=stop)
            self.assertEqual(error.exception.code, "review_expired")
            self.assertEqual(service.reviews.pending(owner["profile_id"]), [])
            self.assertEqual(self.sent, [])

    def test_admin_activation_and_account_controls(self):
        login = {"username": "admin", "password": "admin"}
        path = "/admin/accounts"
        first = self.client.post("/auth/login", json=login)
        self.assertEqual(first.json()["error"]["code"], "initial_password")
        self.assertNotIn("token", first.json())
        admin = self.client.post("/auth/login", json={**login, "new_password": "changed-password"}).raise_for_status().json()
        self.assertTrue(admin["is_admin"])
        self.assertEqual(self.client.post("/auth/login", json=login).status_code, 401)
        headers = self.headers(admin)
        alice = self.account("alice")
        self.assertFalse(alice["is_admin"])
        owner = self.headers(alice)
        harness = self.headers(self.harness(alice))
        self.assertEqual(self.client.get(path, headers=owner).status_code, 403)
        self.assertEqual(self.client.get(path, headers=harness).status_code, 401)
        self.assertEqual(self.client.get(f"/admin/profiles/{alice['profile_id']}", headers=headers).status_code, 403)
        members = self.client.get(path, headers=headers).json()["accounts"]
        self.assertEqual([m["username"] for m in members], ["admin", "alice"])
        self.assertEqual(members[1]["harness_tokens"], 1)
        self.assertEqual(set(members[0]), {"username", "is_admin", "disabled", "harness_tokens"})
        def change(action, name="alice", auth=headers):
            return self.client.post(path, headers=auth, json={"username": name, "action": action}).status_code
        self.assertEqual(change("disable", "admin"), 403)
        self.assertEqual(change("disable", auth=owner), 403)
        self.assertEqual(change("revoke"), 200)
        self.assertEqual(self.client.get("/v1/models", headers=harness).status_code, 401)
        harness = self.headers(self.harness(alice))
        self.assertEqual(change("disable"), 200)
        user = {"username": "alice", "password": "fixture-password"}
        self.assertEqual(self.client.post("/auth/login", json=user).status_code, 401)
        self.assertEqual(change("enable"), 200)
        self.assertEqual(self.client.get("/account/tokens", headers=owner).status_code, 401)
        self.assertEqual(self.client.get("/v1/models", headers=harness).status_code, 401)
        self.assertEqual(self.client.post("/auth/login", json=user).status_code, 200)
        with TestClient(create_app(data_dir=self.root)) as reopened:
            self.assertEqual(reopened.post("/auth/login", json=login).status_code, 401)

    def test_manual_review_stays_scoped_and_rescans_when_skipped(self):
        from concurrent.futures import ThreadPoolExecutor
        from time import sleep

        alice, bob = self.account("alice"), self.account("bob")
        self.route(alice, level=3, policies=["Hide plans"])
        token = self.harness(alice)
        privacy = self.app.state.gateway.privacy
        privacy.ner.detect = lambda _: []
        privacy.redactor.analyze = lambda *_: "- private plan"
        privacy.redactor.rewrite = lambda text, _: text
        path = "/account/reviews"
        for decision in ("edit", "ignore_gate3"):
            with ThreadPoolExecutor() as pool:
                future = pool.submit(self.complete, token, "plan demo@example.com")
                for _ in range(100):
                    pending = self.client.get(path, headers=self.headers(alice)).json()["reviews"]
                    if pending or future.done():
                        break
                    sleep(.02)
                self.assertTrue(pending)
                review = pending[0]
                self.assertEqual(review["reason"], "unchanged")
                self.assertFalse(self.sent)
                self.assertEqual(self.client.get(path, headers=self.headers(bob)).json()["reviews"], [])
                url = path + "/" + review["request_id"]
                body = {"decision": decision}
                self.assertEqual(self.client.post(url, headers=self.headers(bob), json=body).status_code, 404)
                self.client.post(url, headers=self.headers(alice), json=body).raise_for_status()
                response = future.result(timeout=5)
                self.assertEqual(self.client.post(url, headers=self.headers(alice), json=body).status_code, 404)
                if decision == "edit":
                    self.assertEqual(response.json()["error"]["code"], "review_edit_requested")
                    self.assertFalse(self.sent)
                else:
                    self.assertNotIn("demo@example.com", self.sent[0][-1])
                    self.assertIn("demo@example.com", response.text)

    def test_registration_model_selection_and_bidirectional_redaction(self):
        alice = self.account("alice")
        self.route(alice)
        self.route(alice, "two")
        harness = self.harness(alice)
        self.assertEqual(self.client.get("/v1/models").status_code, 401)
        self.assertEqual(self.client.get("/v1/models", headers=self.headers(alice)).status_code, 401)
        self.assertEqual(self.client.get("/account/routes", headers=self.headers(harness)).status_code, 401)
        self.answer = "reply@example.com"
        result = self.complete(harness, "request@example.com")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.sent[-1][:3], ("one.example", "Bearer fixture-upstream-one", "one-model"))
        self.assertNotIn("request@example.com", self.sent[-1][-1])
        self.assertIn("reply@example.com", result.text)
        self.assertEqual(result.json()["model"], "default")

        switched = self.client.post("/account/active-route", headers=self.headers(alice), json={"alias": "two"})
        self.assertEqual(switched.status_code, 200, switched.text)
        self.assertEqual(self.complete(harness, "hello").status_code, 200)
        self.assertEqual(self.sent[-1][:3], ("two.example", "Bearer fixture-upstream-two", "two-model"))
        token_list = self.client.get("/account/tokens", headers=self.headers(alice))
        self.assertNotIn(harness["token"], token_list.text)
        self.assertEqual(self.client.delete(f"/account/tokens/{harness['id']}", headers=self.headers(alice)).status_code, 200)
        self.assertEqual(self.complete(harness, "hello").status_code, 401)
        self.assertNotIn(b"fixture-password", (self.root / "accounts.sqlite3").read_bytes())

    def test_account_scope_and_endpoint_bound_key(self):
        alice, bob = self.account("alice"), self.account("bob")
        self.route(alice)
        self.route(bob, api_key="fixture-bob-key")
        harness = self.harness(bob)
        alice_base = f"/profiles/{alice['profile_id']}/v1"
        self.assertEqual(self.complete(harness, "hello", f"{alice_base}/chat/completions").status_code, 403)
        self.assertEqual(self.client.get(f"/admin/profiles/{alice['profile_id']}",
                                         headers=self.headers(bob)).status_code, 403)
        self.assertEqual(self.client.patch(f"/admin/profiles/{bob['profile_id']}", headers=self.headers(bob), json={
            "routes": {},
        }).status_code, 400)
        result = self.client.put("/account/routes/one", headers=self.headers(bob), json={
            "base_url": "https://changed.example/v1",
        })
        self.assertEqual(result.status_code, 400)
        self.assertEqual(self.complete(harness, "hello").status_code, 200)
        self.assertEqual(self.sent[-1][:2], ("one.example", "Bearer fixture-bob-key"))
        backup = self.client.get(f"/admin/profiles/{bob['profile_id']}/backup", headers=self.headers(bob))
        with ZipFile(BytesIO(backup.content)) as archive:
            for file in archive.namelist():
                self.assertNotIn(b"fixture-bob-key", archive.read(file))

    def test_block_and_restore_modes(self):
        alice = self.account("alice")
        self.route(alice, mode="block")
        harness = self.harness(alice)
        response = self.complete(harness, "request@example.com")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "privacy_blocked")
        self.assertEqual(self.sent, [])
        self.answer = "reply@example.com"
        reply = self.complete(harness, "hello")
        self.assertEqual(reply.status_code, 200)
        self.assertIn("reply@example.com", reply.text)
        self.answer = None
        self.route(alice, mode="redact")
        response = self.complete(harness, "request@example.com")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("request@example.com", self.sent[-1][-1])
        self.assertIn("request@example.com", response.text)

    def test_desktop_preview_uses_local_pipeline_and_is_bound_to_login(self):
        alice, bob = self.account("alice"), self.account("bob")
        preview = self.client.post("/account/preview/send", headers=self.headers(alice), json={
            "model": None, "text": "Email is request@example.com",
        }).raise_for_status().json()
        self.assertNotIn("request@example.com", preview["forwarded"])
        self.assertIn("request@example.com", [item["value"] for item in preview["findings"]])
        body = {"preview_id": preview["preview_id"], "text": f"{preview['forwarded']} and new@example.com"}
        receive = "/account/preview/receive"
        self.assertEqual(self.client.post(receive, headers=self.headers(bob), json=body).status_code, 404)
        reply = self.client.post(receive, headers=self.headers(alice), json=body).raise_for_status().json()
        self.assertEqual(reply["returned"], "Email is request@example.com and new@example.com")
        self.route(alice, mode="block")
        blocked = self.client.post("/account/preview/send", headers=self.headers(alice), json={
            "model": "default", "text": "request@example.com",
        }).raise_for_status().json()
        self.assertIsNone(blocked["forwarded"])
        self.assertIsNone(blocked["preview_id"])
        self.assertEqual(blocked["action"], "privacy_blocked")
        self.assertEqual(self.client.post(receive, headers=self.headers(alice), json=body).status_code, 404)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.client.get("/admin/audit", headers=self.headers(alice)).json()["events"], [])

    def test_semantic_library_groups_are_live_and_account_scoped(self):
        alice, bob = self.account("alice"), self.account("bob")
        owner = self.headers(alice)
        base = "/account/semantic"
        library = self.client.post(f"{base}/rules", headers=owner, json={
            "name": "代号", "text": "隐藏项目代号。",
        }).raise_for_status().json()
        codename = next(iter(library["rules"]))
        library = self.client.post(f"{base}/rules", headers=owner, json={
            "name": "雇主", "text": "隐藏雇主身份。",
        }).raise_for_status().json()
        employer = next(key for key in library["rules"] if key != codename)
        library = self.client.post(f"{base}/groups", headers=owner, json={
            "name": "项目保护", "rule_ids": [codename, employer],
        }).raise_for_status().json()
        group = next(iter(library["groups"]))
        route = self.route(alice, level=3, semantic_refs=[employer, group])
        self.assertEqual(route["policies"], ["隐藏雇主身份。", "隐藏项目代号。"])
        self.assertEqual(self.client.get(base, headers=self.headers(bob)).json(), {"rules": {}, "groups": {}})
        self.assertEqual(self.client.delete(f"{base}/rules/{codename}", headers=owner).status_code, 409)
        self.assertEqual(self.client.delete(f"{base}/groups/{group}", headers=owner).status_code, 409)
        self.client.put(f"{base}/rules/{codename}", headers=owner, json={
            "name": "新代号规则", "text": "删除内部代号。",
        }).raise_for_status()
        effective = self.client.get("/account/routes", headers=owner).raise_for_status().json()["routes"][0]
        self.assertEqual(effective["policies"], ["隐藏雇主身份。", "删除内部代号。"])
        self.assertEqual(effective["semantic_refs"], [employer, group])
        gateway = self.app.state.gateway
        policies = []
        gateway.privacy.ner.detect = lambda _: []
        gateway.privacy.redactor.analyze = lambda text, selected: policies.append(selected) or "- None"
        self.complete(self.harness(alice), "fixture").raise_for_status()
        self.assertEqual(policies[-1][:-1], ("隐藏雇主身份。", "删除内部代号。"))
        with TestClient(create_app(data_dir=self.root)) as reopened:
            self.assertEqual(reopened.get(base, headers=owner).json()["groups"][group]["rule_ids"], [codename, employer])

    def test_desktop_preview_can_select_policy_independently_of_active_route(self):
        alice = self.account("alice")
        owner = self.headers(alice)
        self.route(alice, mode="block")
        path = "/account/preview/send"
        selection = {"text": "request@example.com", "level": 1, "mode": "redact", "semantic_refs": []}
        local = self.client.post(path, headers=owner, json=selection).raise_for_status().json()
        self.assertEqual(local["action"], "completed")
        self.assertNotIn("request@example.com", local["forwarded"])
        active = self.complete(self.harness(alice), selection["text"])
        self.assertEqual(active.status_code, 422)
        self.assertEqual(self.sent, [])
        rule = self.client.post("/account/semantic/rules", headers=owner, json={
            "name": "仅测试", "text": "隐藏测试代号。",
        }).raise_for_status().json()
        gateway = self.app.state.gateway
        policies = []
        gateway.privacy.ner.detect = lambda _: []
        gateway.privacy.redactor.analyze = lambda text, selected: policies.append(selected) or "- None"
        preview = self.client.post(path, headers=owner, json={
            **selection, "level": 3, "semantic_refs": list(rule["rules"]),
        }).raise_for_status().json()
        self.assertEqual(preview["action"], "completed")
        self.assertEqual(policies[-1][:-1], ("隐藏测试代号。",))
        self.assertIsNone(preview["rewrite"])
        gateway.privacy.redactor.analyze = lambda *_: "- 测试代号"
        for candidate, outcome in (
            ("", "empty"),
            ("请隐藏代号。", "unchanged"),
            ("请检查 [PG_ORCHID]。", "placeholders_changed"),
            ("请联系 new@example.com。", "sensitive_content"),
            ("请检查工作安排。", "passed"),
        ):
            with self.subTest(outcome=outcome):
                gateway.privacy.redactor.rewrite = lambda *_: candidate
                result = self.client.post(path, headers=owner, json={
                    **selection, "text": "请隐藏代号。", "level": 3, "semantic_refs": list(rule["rules"]),
                }).raise_for_status().json()
                self.assertEqual(result["rewrite"]["candidate"], candidate)
                self.assertEqual(result["rewrite"]["result"], outcome)
                self.assertEqual(result["forwarded"], candidate if outcome == "passed" else None)
                self.assertEqual(bool(result["preview_id"]), outcome == "passed")
                if outcome == "sensitive_content":
                    self.assertEqual(result["rewrite"]["hits"]["gate1"], 1)
        self.assertEqual(self.sent, [])

    def test_desktop_debug_keeps_raw_trace_private_and_audit_on_disk(self):
        alice, bob = self.account("alice"), self.account("bob")
        self.route(alice)
        login = self.headers(alice)
        harness = self.harness(alice)
        email = "original@example.com"
        self.assertTrue(self.client.get("/account/debug", headers=login).json()["enabled"])
        captured = self.complete(harness, email).raise_for_status().headers["x-request-id"]
        path = f"/account/debug/{captured}"
        reply = self.client.get(path, headers=login).raise_for_status()
        self.assertEqual(reply.headers["cache-control"], "no-store")
        result = reply.json()
        self.assertIn(email, result["stages"]["received"])
        self.assertNotIn(email, result["stages"]["forwarded"])
        self.assertNotIn(email, result["stages"]["upstream_reply"])
        self.assertIn(email, result["stages"]["returned"])
        self.assertEqual(json.loads(result["stages"]["mappings"])[0]["original"], email)
        self.assertEqual(result["findings"][0]["value"], email)
        outbound, inbound = result["changes"]
        self.assertEqual((outbound["before"], inbound["after"]), (email, email))
        self.assertEqual(outbound["after"], inbound["before"])
        self.assertTrue(outbound["outgoing"])
        self.assertFalse(inbound["outgoing"])
        self.assertEqual(self.client.get(path, headers=self.headers(bob)).status_code, 404)
        self.assertEqual(self.client.get(path, headers=self.headers(harness)).status_code, 401)
        self.client.put("/account/debug", headers=login, json={"enabled": False}).raise_for_status()
        self.assertEqual(self.client.get(path, headers=login).status_code, 404)
        event = self.client.get("/admin/audit", headers=login).raise_for_status().json()["events"][0]
        self.assertEqual(event["request_id"], captured)
        database = self.root / "profiles" / alice["profile_id"] / "privacy.sqlite3"
        self.assertNotIn(email.encode(), database.read_bytes())

    def test_saved_route_key_and_harness_token_survive_restart(self):
        user = self.account("alice")
        self.route(user)
        self.route(user, "two")
        token = self.harness(user)
        self.client.post("/account/active-route", headers=self.headers(user),
                         json={"alias": "two"}).raise_for_status()
        self.client.post("/auth/logout", headers=self.headers(user)).raise_for_status()
        self.assertEqual(self.client.get("/account/routes", headers=self.headers(user)).status_code, 401)
        with TestClient(create_app(data_dir=self.root, transport=httpx.MockTransport(self.upstream))) as reopened:
            response = reopened.post("/v1/chat/completions", headers=self.headers(token), json={
                "model": "default", "messages": [{"role": "user", "content": "hello"}],
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.sent[-1][:3], ("two.example", "Bearer fixture-upstream-two", "two-model"))

    def test_avatar_is_validated_and_stays_in_its_own_account(self):
        def chunk(kind, data):
            return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        png += chunk(b"IDAT", compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b"")
        avatar = {"image": b64encode(png).decode("ascii")}
        path = "/account/avatar"
        alice, bob = self.account("alice"), self.account("bob")
        owner = self.headers(alice)
        self.assertIsNone(self.client.get(path, headers=owner).json()["image"])
        self.assertEqual(self.client.put(path, headers=owner, json={"image": "not a PNG"}).status_code, 400)
        saved = self.client.put(path, headers=owner, json=avatar).raise_for_status()
        self.assertEqual(saved.json(), avatar)
        self.assertEqual(saved.headers["cache-control"], "no-store")
        self.assertIsNone(self.client.get(path, headers=self.headers(bob)).json()["image"])
        self.assertEqual(self.client.get(path, headers=self.headers(self.harness(alice))).status_code, 401)
        with TestClient(create_app(data_dir=self.root)) as reopened:
            self.assertEqual(reopened.get(path, headers=owner).raise_for_status().json(), avatar)
        self.client.put(path, headers=owner, json={"image": None}).raise_for_status()
        self.assertIsNone(self.client.get(path, headers=owner).json()["image"])

    def test_detector_selection_preview_harness_and_reset(self):
        from unittest.mock import Mock, patch
        gateway = self.app.state.gateway
        runtime = gateway.detectors = Mock()
        alice, bob = self.account("alice"), self.account("bob")
        auth = self.headers(alice)
        path = "/admin/profiles/" + alice["profile_id"]
        self.route(alice, level=3, policies=["hide plans"])
        self.route(bob, level=2)
        selected = {"gate2": "deepseek-flash", "gate3": "gpt-6.2-sol"}

        def configure(models):
            return self.client.patch(path, headers=auth, json={"detector_models": models})

        self.assertEqual(configure(selected).status_code, 400)
        self.route(alice, "ds", model=selected["gate2"], base_url="https://api.deepseek.com")
        self.route(alice, "gpt", model=selected["gate3"], base_url="https://ckffai.com/v1")
        configure(selected).raise_for_status()
        self.assertEqual(self.client.get(path, headers=auth).json()["detector_models"], selected)
        self.client.post("/account/warmup", headers=auth).raise_for_status()
        self.assertFalse(runtime.mock_calls)
        self.assertEqual(self.client.delete("/account/routes/ds", headers=auth).status_code, 400)
        text = "苏小白来了，苏小白回去了"
        local = gateway.privacy.ner.detect = Mock(return_value=[])
        calls = []
        original = gateway.upstream.complete

        def complete(route, body, **kwargs):
            if route.model not in selected.values():
                return original(route, body, **kwargs)
            calls.append((route.model, kwargs["managed_key"]))
            content = '{"entities":[{"type":"姓名","value":"苏小白"}]}' if route.model == selected["gate2"] else "- None"
            return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

        with patch.object(gateway.upstream, "complete", side_effect=complete):
            preview = self.client.post("/account/preview/send", headers=auth,
                                       json={"text": text, "model": "default"}).json()
            self.assertEqual(preview["hits"]["gate2"], 2)
            self.assertNotIn("苏小白", preview["forwarded"])
            response = self.complete(self.harness(alice), text)
            self.assertEqual(response.json()["choices"][0]["message"]["content"], text)
            self.assertNotIn("苏小白", self.sent[-1][-1])
            self.assertEqual(len(calls), 4)
            self.assertEqual(set(calls), {("deepseek-flash", "fixture-upstream-ds"),
                                          ("gpt-6.2-sol", "fixture-upstream-gpt")})
            local.assert_not_called()
            self.assertFalse(runtime.mock_calls)
            self.complete(self.harness(bob), text).raise_for_status()
            local.assert_called_once()
            configure({"gate3": selected["gate3"]}).raise_for_status()
            runtime.reset_mock()
            self.complete(self.harness(alice), text).raise_for_status()
            runtime.ensure_gate2.assert_called_once()
            runtime.ensure_gate3.assert_not_called()
            configure({}).raise_for_status()
            self.client.post("/account/warmup", headers=auth).raise_for_status()
            runtime.ensure.assert_called_once()
        gateway.detectors = None

    def test_detector_preview_rewrite_recheck_and_logs_match_local_format(self):
        from unittest.mock import patch
        from gateway.privacy import TOKEN

        login = self.account("alice")
        owner = self.headers(login)
        token = self.harness(login)
        self.route(login, level=3, policies=["隐藏收购计划"])
        self.route(login, "ds", model="deepseek-flash", base_url="https://api.deepseek.com")
        path = "/admin/profiles/" + login["profile_id"]
        self.client.patch(path, headers=owner, json={
            "detector_models": {"gate2": "deepseek-flash", "gate3": "deepseek-flash"},
            "gate3_failure": "continue",
        }).raise_for_status()
        gateway = self.app.state.gateway
        original = gateway.upstream.complete
        calls = []
        failure = False

        def complete(route, body, **options):
            if route.model != "deepseek-flash":
                return original(route, body, **options)
            self.assertEqual(body["thinking"], {"type": "disabled"})
            fields = json.loads(body["messages"][1]["content"])
            if "policies" in fields:
                calls.append("analysis")
                output = "- 收购计划"
            elif "parts" in fields:
                calls.append("rewrite")
                output = '{"keep":["p0"]}'
            else:
                calls.append("entities")
                matches = [{"type": "姓名", "value": "苏小白"}] if "苏小白" in fields["text"] else []
                output = json.dumps({"entities": matches})
            return {"choices": [{"finish_reason": "length" if failure else "stop",
                                 "message": {"content": output, "reasoning_content": "private-thought"}}]}

        text = "请联系苏小白，讨论收购计划"
        with patch.object(gateway.upstream, "complete", side_effect=complete), \
                patch("gateway.memory.headroom", return_value=0):
            preview = self.client.post("/account/preview/send", headers=owner, json={
                "model": "default", "text": text + "。" * 1650,
            }).raise_for_status().json()
            self.assertEqual(calls, ["analysis", "entities", "rewrite", "entities"])
            self.assertEqual(preview["rewrite"]["result"], "passed")
            self.assertRegex(preview["forwarded"], TOKEN)
            self.assertNotIn("苏小白", preview["forwarded"])
            self.assertNotIn("收购", preview["forwarded"])
            reply = self.client.post("/account/preview/receive", headers=owner, json={
                "preview_id": preview["preview_id"], "text": preview["forwarded"],
            }).raise_for_status().json()
            self.assertEqual(reply["returned"], "请联系苏小白")
            ner = [step for step in preview["steps"] if step["stage"] == "gate2"]
            self.assertEqual([step["phase"] for step in ner], ["detect", "recheck"])
            for step in ner:
                self.assertEqual(set(step), {"stage", "phase", "input", "hits"})
            semantic = [step for step in preview["steps"] if step["stage"].startswith("gate3")]
            self.assertEqual([step["stage"] for step in semantic], ["gate3_analysis", "gate3_rewrite"])
            for step in semantic:
                self.assertEqual(set(step["request"]), {"model", "messages", "max_tokens", "stream"})
                self.assertEqual(step["request"]["model"], "deepseek-flash")
            response = self.complete(token, text).raise_for_status()
            self.assertEqual(response.json()["choices"][0]["message"]["content"], "请联系苏小白")
            self.assertNotIn("X-PrivacyGate-Fallback", response.headers)
            self.route(login, level=3, policies=["隐藏收购计划"], mode="block")
            self.assertEqual(self.complete(token, text).status_code, 422)
            self.assertEqual(len(self.sent), 1)
            self.route(login, level=3, mode="redact", policies=["隐藏收购计划"])
            failure = True
            response = self.complete(token, text).raise_for_status()
            self.assertEqual(response.headers["X-PrivacyGate-Fallback"], "l1")
        logs = (self.root / "runtime.log").read_text()
        for value in ("private-thought", "api.deepseek.com", "fixture-upstream-ds", "thinking", "reasoning_content"):
            self.assertNotIn(value, str(preview))
            self.assertNotIn(value, logs)
