from __future__ import annotations

import hashlib
import json
import os
import unittest
from unittest.mock import patch

from botocore.exceptions import ClientError

from lambda_src import handler


class FakeStream:
    def __init__(self, value):
        self.value = value

    def read(self):
        return json.dumps(self.value).encode("utf-8")

    def close(self):
        pass


class FakeServiceModel:
    def operation_model(self, name):
        return object()


class FakeMeta:
    service_model = FakeServiceModel()


class FakeAgentCore:
    meta = FakeMeta()

    def __init__(self):
        self.invocations = []
        self.pages = [
            {
                "memoryRecordSummaries": [
                    {
                        "content": {
                            "text": json.dumps(
                                {
                                    "name": "Aurundicus",
                                    "character_id": "character-123",
                                    "race": "Dwarf",
                                    "character_class": "Barbarian",
                                    "stats": {"strength": 12},
                                }
                            )
                        }
                    }
                ]
            }
        ]

    def invoke_agent_runtime(self, **kwargs):
        self.invocations.append(kwargs)
        body = json.loads(kwargs["payload"].decode("utf-8"))
        result = {"messages": [{"role": "assistant", "content": "A shared story."}]} if body.get("messages") else {"response": "A shared story."}
        return {"response": FakeStream(result)}

    def get_paginator(self, name):
        assert name == "list_memory_records"

        class Paginator:
            def __init__(self, pages):
                self.pages = pages
                self.kwargs = None

            def paginate(self, **kwargs):
                self.kwargs = kwargs
                return iter(self.pages)

        return Paginator(self.pages)


class FakeTable:
    def __init__(self):
        self.locked = False
        self.update_calls = []
        self.message_sequence = 0
        self.items = []

    def update_item(self, **kwargs):
        self.update_calls.append(kwargs)
        condition = kwargs.get("ConditionExpression", "")
        expression = kwargs.get("UpdateExpression", "")
        key = kwargs.get("Key", {})
        if "lock_until < :now" in condition:
            if self.locked:
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "locked"}},
                    "UpdateItem",
                )
            self.locked = True
            return {}
        if "lock_owner = :owner" in condition and "REMOVE lock_owner" in expression:
            self.locked = False
            return {}
        if str(key.get("sk", "")).startswith("RATE#"):
            existing = next((item for item in self.items if item.get("pk") == key.get("pk") and item.get("sk") == key.get("sk")), None)
            current = int(existing.get("request_count", 0)) if existing else 0
            limit = int(kwargs.get("ExpressionAttributeValues", {}).get(":limit", 1))
            if "ConditionExpression" in kwargs and current >= limit:
                raise ClientError(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": "rate limited"}},
                    "UpdateItem",
                )
            if existing is None:
                existing = {**key, "request_count": 0}
                self.items.append(existing)
            existing["request_count"] = current + 1
            existing["expires_at"] = kwargs.get("ExpressionAttributeValues", {}).get(":expires")
            return {"Attributes": {"request_count": existing["request_count"]}}
        if key.get("sk") == "MESSAGE_COUNTER":
            self.message_sequence += 1
            return {"Attributes": {"message_sequence": self.message_sequence}}
        return {}

    def put_item(self, **kwargs):
        item = kwargs["Item"]
        self.items = [existing for existing in self.items if not (existing.get("pk") == item.get("pk") and existing.get("sk") == item.get("sk"))]
        self.items.append(item)
        return {}

    def get_item(self, **kwargs):
        key = kwargs["Key"]
        item = next((item for item in self.items if item.get("pk") == key.get("pk") and item.get("sk") == key.get("sk")), None)
        return {"Item": item} if item else {}

    def delete_item(self, **kwargs):
        key = kwargs["Key"]
        self.items = [item for item in self.items if not (item.get("pk") == key.get("pk") and item.get("sk") == key.get("sk"))]
        return {}

    def query(self, **kwargs):
        items = sorted(
            [item for item in self.items if item["pk"] == "CAMPAIGN#SHARED"],
            key=lambda item: item["sk"],
            reverse=not kwargs.get("ScanIndexForward", True),
        )
        return {"Items": items[: kwargs.get("Limit", len(items))]}


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "GAME_MASTER_ARN": "arn:aws:bedrock-agentcore:us-west-2:123456789012:runtime/gm-test",
                "CHARACTERS_MEMORY_ID": "mem-test",
                "CAMPAIGN_SESSION_ID": "once-upon-agentic-ai-shared-campaign-0001",
                "LOCK_TABLE_NAME": "test-locks",
                "LOCK_LEASE_SECONDS": "960",
            },
        )
        self.env.start()
        self.agent = FakeAgentCore()
        self.table = FakeTable()
        self.client_patch = patch.object(handler.boto3, "client", return_value=self.agent)
        self.resource_patch = patch.object(
            handler.boto3,
            "resource",
            return_value=type("Resource", (), {"Table": lambda _self, _name: self.table})(),
        )
        self.client_patch.start()
        self.resource_patch.start()
        self.player_tokens = {}
        for name in ("Aurundicus", "LKJHGFD_prod", "OtherPlayer", "Alice", "Bob"):
            self.register_player(name)
        self.addCleanup(self.env.stop)
        self.addCleanup(self.client_patch.stop)
        self.addCleanup(self.resource_patch.stop)

    def register_player(self, name, token=None):
        token = token or (hashlib.sha256(("test-token:" + name).encode()).hexdigest() + "xyz")
        self.player_tokens[name.casefold()] = token
        self.table.put_item(Item={
            "pk": handler._player_partition_key(name),
            "sk": "AUTH",
            "player_name": name,
            "token_hash": hashlib.sha256(token.encode()).hexdigest(),
            "status": "ACTIVE",
        })
        return token

    def player_url(self, name):
        return f"/player/{name}/{self.player_tokens[name.casefold()]}"

    @staticmethod
    def event(method="GET", path="/health", body=None, query=""):
        return {
            "version": "2.0",
            "rawPath": path,
            "rawQueryString": query,
            "headers": {"content-type": "application/json", "origin": "https://aws-samples.github.io"},
            "requestContext": {"http": {"method": method, "path": path}},
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
        }

    def invoke(self, event):
        response = handler.lambda_handler(event, None)
        return response["statusCode"], json.loads(response["body"]) if response.get("body") else {}

    def test_health_does_not_call_agentcore(self):
        status, body = self.invoke(self.event())
        self.assertEqual(status, 200)
        self.assertTrue(body["shared_campaign"])
        self.assertEqual(self.agent.invocations, [])

    def test_user_lookup_reads_the_existing_characters_namespace(self):
        status, body = self.invoke(self.event(path=self.player_url("Aurundicus") + "/user/Aurundicus"))
        self.assertEqual(status, 200)
        self.assertEqual(body["character_id"], "character-123")

    def test_characters_route_is_scoped_to_the_authenticated_player(self):
        status, body = self.invoke(self.event(path=self.player_url("Aurundicus") + "/characters"))
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]["name"], "Aurundicus")

        # A different player must not receive Aurundicus or any other Memory record.
        status, body = self.invoke(self.event(path=self.player_url("OtherPlayer") + "/characters"))
        self.assertEqual(status, 200)
        self.assertEqual(body, [])

    def test_inquire_uses_one_shared_runtime_session_and_character_identity(self):
        status, body = self.invoke(
            self.event(
                method="POST",
                path=self.player_url("Aurundicus") + "/inquire",
                body={"question": "I look around.", "character_name": "Aurundicus"},
            )
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["response"]["response"], "A shared story.")
        invocation = self.agent.invocations[0]
        self.assertEqual(invocation["runtimeSessionId"], os.environ["CAMPAIGN_SESSION_ID"])
        payload = json.loads(invocation["payload"].decode("utf-8"))
        self.assertNotIn("player_id", payload)  # Chapter 8 Game Master consumes prompt only.
        self.assertIn("Aurundicus", payload["prompt"])
        self.assertIn("[Current player ID: character-", payload["prompt"])
        self.assertFalse(self.table.locked)
        self.assertEqual([item["role"] for item in self.table.items if item.get("role")], ["user", "assistant"])

    def test_shared_feed_attributes_turns_and_summarizes_character_creation(self):
        creation_prompt = "Create a new player named LKJHGFD_prod who is a Female Half-Orc Druid. You can then welcome them to the game."
        status, _ = self.invoke(
            self.event(
                method="POST",
                path=self.player_url("LKJHGFD_prod") + "/inquire",
                body={"question": creation_prompt},
            )
        )
        self.assertEqual(status, 200)
        user_messages = [item["content"] for item in self.table.items if item.get("role") == "user"]
        self.assertEqual(user_messages, ["LKJHGFD_prod joined the campaign."])

        status, _ = self.invoke(
            self.event(
                method="POST",
                path=self.player_url("Aurundicus") + "/inquire",
                body={"question": "I approach the gate."},
            )
        )
        self.assertEqual(status, 200)
        user_messages = [item["content"] for item in self.table.items if item.get("role") == "user"]
        self.assertIn("Aurundicus: I approach the gate.", user_messages)
        self.assertNotIn(creation_prompt, user_messages)

    def test_character_player_id_is_stable_before_and_after_memory_creation(self):
        before = handler._stable_player_id("Aurundicus", None)
        after = handler._stable_player_id("Aurundicus", {"character_id": "saved-id"})
        self.assertEqual(before, after)

    def test_messages_reads_shared_feed_without_invoking_agentcore(self):
        self.table.items.extend([
            {"pk": "CAMPAIGN#SHARED", "sk": "MESSAGE#00000000000000000001", "role": "user", "content": "I enter."},
            {"pk": "CAMPAIGN#SHARED", "sk": "MESSAGE#00000000000000000002", "role": "assistant", "content": "A shared story."},
        ])
        status, body = self.invoke(self.event(path=self.player_url("Aurundicus") + "/messages"))
        self.assertEqual(status, 200)
        self.assertEqual(body[0], {"role": "user", "content": [{"text": "Shared campaign history preamble."}]})
        self.assertEqual(body[1], {"role": "user", "content": [{"text": "I enter."}]})
        self.assertEqual(
            body[2],
            {"role": "assistant", "content": [{"toolUse": {"name": "StoryOutput", "input": {"response": "A shared story.", "dice_rolls": [], "actions_suggestions": []}}}]},
        )
        self.assertEqual(self.agent.invocations, [])

    def test_assistant_message_preserves_structured_game_master_result(self):
        handler._append_message(
            "assistant",
            "A shared story.\n\nDice: d20: 17",
            response_payload={
                "response": "A shared story.",
                "dice_rolls": [{"dice_type": "d20", "result": 17}],
            },
        )
        # Structured details remain available in DynamoDB for server-side use,
        # while the public /messages response matches the Chapter 8 Strands UI shape.
        self.assertEqual(
            json.loads(self.table.items[-1]["response_json"])["dice_rolls"][0]["result"],
            17,
        )
        messages = handler._read_messages()
        self.assertEqual(
            messages[-1]["content"],
            [{"toolUse": {"name": "StoryOutput", "input": {"response": "A shared story.", "dice_rolls": [{"dice_type": "d20", "result": 17}], "actions_suggestions": []}}}],
        )

    def test_second_concurrent_turn_is_rejected(self):
        self.table.locked = True
        status, body = self.invoke(
            self.event(
                method="POST",
                path=self.player_url("Aurundicus") + "/inquire",
                body={"question": "I attack.", "character_name": "Aurundicus"},
            )
        )
        self.assertEqual(status, 409)
        self.assertIn("Another player", body["detail"])
        self.assertEqual(self.agent.invocations, [])


    def test_published_frontend_player_prefix_identifies_subsequent_turn(self):
        status, body = self.invoke(
            self.event(
                method="POST",
                path=self.player_url("LKJHGFD_prod") + "/inquire",
                body={"question": "give me all players in the game"},
            )
        )
        self.assertEqual(status, 200)
        invocation = self.agent.invocations[-1]
        self.assertEqual(invocation["runtimeSessionId"], os.environ["CAMPAIGN_SESSION_ID"])
        payload = json.loads(invocation["payload"].decode("utf-8"))
        self.assertIn("[Current player character: LKJHGFD_prod]", payload["prompt"])
        self.assertIn("[Current player ID: character-", payload["prompt"])

    def test_new_game_requires_matching_player_prefix_from_first_turn(self):
        prompt = "Create a new player named LKJHGFD_prod who is a Female Half-Orc Druid."
        # A player-specific URL matching the character name succeeds.
        status, _ = self.invoke(
            self.event(method="POST", path=self.player_url("LKJHGFD_prod") + "/inquire", body={"question": prompt})
        )
        self.assertEqual(status, 200)

    def test_new_game_rejects_mismatched_player_prefix(self):
        prompt = "Create a new player named LKJHGFD_prod who is a Female Half-Orc Druid."
        status, body = self.invoke(
            self.event(method="POST", path=self.player_url("OtherPlayer") + "/inquire", body={"question": prompt})
        )
        self.assertEqual(status, 400)
        self.assertIn("different character", body["detail"])

    def test_new_game_rejects_bare_server_url_with_actionable_message(self):
        prompt = "Create a new player named LKJHGFD_prod who is a Female Half-Orc Druid."
        status, body = self.invoke(self.event(method="POST", path="/inquire", body={"question": prompt}))
        self.assertEqual(status, 401)
        self.assertIn("player-specific Server URL", body["detail"])

    def test_prefixed_user_lookup_rejects_wrong_character(self):
        status, body = self.invoke(
            self.event(path=self.player_url("Aurundicus") + "/user/SomebodyElse")
        )
        self.assertEqual(status, 403)
        self.assertIn("not authorized to read a different character", body["detail"])

    def test_two_player_prefixes_share_same_runtime_session(self):
        for player in ("Alice", "Bob"):
            status, _ = self.invoke(
                self.event(method="POST", path=self.player_url(player) + "/inquire", body={"question": "I look around."})
            )
            self.assertEqual(status, 200)
        self.assertEqual(len(self.agent.invocations), 2)
        sessions = [call["runtimeSessionId"] for call in self.agent.invocations]
        self.assertEqual(sessions, [os.environ["CAMPAIGN_SESSION_ID"]] * 2)
        prompts = [json.loads(call["payload"].decode("utf-8"))["prompt"] for call in self.agent.invocations]
        self.assertIn("[Current player character: Alice]", prompts[0])
        self.assertIn("[Current player character: Bob]", prompts[1])

    def test_player_prefixed_messages_reads_shared_feed(self):
        self.table.items.extend([
            {"pk": "CAMPAIGN#SHARED", "sk": "MESSAGE#00000000000000000001", "role": "user", "content": "Alice acts."},
            {"pk": "CAMPAIGN#SHARED", "sk": "MESSAGE#00000000000000000002", "role": "assistant", "content": "The GM replies.", "response_json": json.dumps({"response": "The GM replies.", "dice_rolls": [], "actions_suggestions": []})},
        ])
        status, body = self.invoke(self.event(path=self.player_url("Bob") + "/messages"))
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 3)
        self.assertEqual(body[0]["content"], [{"text": "Shared campaign history preamble."}])
        self.assertEqual(body[1]["content"], [{"text": "Alice acts."}])
        self.assertEqual(body[2]["content"][0]["toolUse"]["name"], "StoryOutput")

    def test_inquire_requires_a_question(self):
        status, body = self.invoke(self.event(method="POST", path=self.player_url("Aurundicus") + "/inquire", body={}))
        self.assertEqual(status, 400)
        self.assertIn("question", body["detail"])

    def test_request_body_size_limit_is_enforced(self):
        status, body = self.invoke(
            self.event(
                method="POST",
                path=self.player_url("Aurundicus") + "/inquire",
                body={"question": "x" * (handler.MAX_BODY_BYTES + 10)},
            )
        )
        self.assertEqual(status, 413)
        self.assertIn("too large", body["detail"])
        self.assertEqual(self.agent.invocations, [])

    def test_inquire_requires_character_identity(self):
        status, body = self.invoke(
            self.event(
                method="POST",
                path="/inquire",
                body={"question": "I look around."},
            )
        )
        self.assertEqual(status, 401)
        self.assertIn("player-specific Server URL", body["detail"])
        self.assertEqual(self.agent.invocations, [])


    def test_player_url_requires_a_valid_registered_token(self):
        status, body = self.invoke(self.event(path="/player/Aurundicus/" + "A" * 43 + "/messages"))
        self.assertEqual(status, 401)
        self.assertNotIn("token", body["detail"].lower())

    def test_revoking_player_token_blocks_existing_url(self):
        token = self.player_tokens["aurundicus"]
        key = {"pk": handler._player_partition_key("Aurundicus"), "sk": "AUTH"}
        self.table.delete_item(Key=key)
        status, body = self.invoke(self.event(path=f"/player/Aurundicus/{token}/messages"))
        self.assertEqual(status, 401)
        self.assertIn("valid player-specific Server URL", body["detail"])

    def test_one_players_token_cannot_impersonate_another_player(self):
        alice_token = self.player_tokens["alice"]
        status, _ = self.invoke(self.event(method="POST", path=f"/player/Bob/{alice_token}/inquire", body={"question": "I look around."}))
        self.assertEqual(status, 401)
        self.assertEqual(self.agent.invocations, [])

    def test_message_feed_requires_a_player_token(self):
        status, _ = self.invoke(self.event(path="/messages"))
        self.assertEqual(status, 401)

    def test_bearer_token_is_redacted_from_request_log_path(self):
        token = self.player_tokens["aurundicus"]
        self.assertNotIn(token, handler._redacted_path(f"/player/Aurundicus/{token}/messages"))

    def test_initial_character_name_parser_allows_punctuation_in_name(self):
        prompt = "Create a new player named Mira, the Bold who is a Female Elf Ranger. You can then welcome them to the game."
        self.assertEqual(handler._extract_initial_character_name(prompt), "Mira, the Bold")

    def test_initial_character_name_must_match_registered_player_url(self):
        prompt = "Create a new player named Alice who is a Female Elf Wizard."
        status, body = self.invoke(self.event(method="POST", path=self.player_url("Aurundicus") + "/inquire", body={"question": prompt}))
        self.assertEqual(status, 400)
        self.assertIn("different character", body["detail"])
        self.assertEqual(self.agent.invocations, [])

    def test_turn_rate_limit_returns_429_before_a_second_runtime_invocation(self):
        os.environ["PLAYER_TURNS_PER_MINUTE"] = "1"
        statuses = []
        for _ in range(2):
            status, _ = self.invoke(
                self.event(
                    method="POST",
                    path=self.player_url("Alice") + "/inquire",
                    body={"question": "I look around."},
                )
            )
            statuses.append(status)
        self.assertEqual(statuses, [200, 429])
        self.assertEqual(len(self.agent.invocations), 1)

    def test_general_request_rate_limit_returns_429_for_repeated_reads(self):
        os.environ["PLAYER_REQUESTS_PER_MINUTE"] = "1"
        first, _ = self.invoke(self.event(path=self.player_url("Alice") + "/messages"))
        second, body = self.invoke(self.event(path=self.player_url("Alice") + "/messages"))
        self.assertEqual(first, 200)
        self.assertEqual(second, 429)
        self.assertIn("next minute", body["detail"])

    def test_request_body_is_not_logged_in_safe_metadata(self):
        event = self.event(method="POST", path=self.player_url("Alice") + "/inquire", body={"question": "private prompt"})
        metadata = handler._safe_request_metadata(event)
        self.assertNotIn("private prompt", json.dumps(metadata))
        self.assertNotIn(self.player_tokens["alice"], json.dumps(metadata))

if __name__ == "__main__":
    unittest.main()
