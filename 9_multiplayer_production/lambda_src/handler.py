"""HTTP API for the existing Once Upon Agentic AI GitHub Pages game.

Implemented for a Lambda Function URL (payload format v2.0). The browser UI
remains on GitHub Pages and calls this API using its Server URL setting.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
import sys
from pathlib import Path
from typing import Any

from urllib.parse import unquote

_VENDOR = Path(__file__).resolve().parent / "vendor"
if _VENDOR.is_dir():
    sys.path.insert(0, str(_VENDOR))

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

LOG = logging.getLogger("once-upon-agentic-ai-multiplayer")
LOG.setLevel(os.getenv("LOG_LEVEL", "WARNING").upper())

MAX_QUESTION_LENGTH = 8000
MAX_BODY_BYTES = 16 * 1024
MAX_MESSAGES = 500
MESSAGE_TTL_SECONDS = 7 * 24 * 60 * 60
CAMPAIGN_PK = "CAMPAIGN#SHARED"
LOCK_SK = "LOCK"
COUNTER_SK = "MESSAGE_COUNTER"


def _log_json(level: int, event_name: str, **fields: Any) -> None:
    """Emit one structured CloudWatch log entry without logging prompt contents or secrets."""
    record = {"event": event_name, **fields}
    LOG.log(level, json.dumps(record, ensure_ascii=False, default=str, sort_keys=True))


def _redacted_path(path: str) -> str:
    """Remove bearer tokens from paths before writing them to CloudWatch."""
    match = re.match(r"^(.*?/player/[^/]+)/[^/]+(/.*)?$", path, flags=re.IGNORECASE)
    if match:
        return f"{match.group(1)}/<token>{match.group(2) or ''}"
    return path


def _safe_request_metadata(event: dict[str, Any]) -> dict[str, Any]:
    """Keep only low-risk request metadata; never log bodies, headers, or bearer URLs."""
    return {
        "method": _http_method(event),
        "path": _redacted_path(_path(event)),
        "request_id": str(event.get("requestContext", {}).get("requestId", "")),
    }


class ApiError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def _json_response(status_code: int, payload: Any) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {
            "content-type": "application/json; charset=utf-8",
            "cache-control": "no-store",
        },
        "body": json.dumps(payload, ensure_ascii=False, default=str),
        "isBase64Encoded": False,
    }


def _settings() -> dict[str, str]:
    required = ("GAME_MASTER_ARN", "CHARACTERS_MEMORY_ID", "CAMPAIGN_SESSION_ID", "LOCK_TABLE_NAME")
    values = {key: os.getenv(key, "").strip() for key in required}
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise ApiError(503, f"Backend is not configured: missing {', '.join(missing)}")
    return values


def _ddb_table():
    table_name = os.getenv("LOCK_TABLE_NAME", "").strip()
    if not table_name:
        raise ApiError(503, "Backend is not configured: LOCK_TABLE_NAME is missing")
    return boto3.resource("dynamodb").Table(table_name)


def _agentcore_client():
    client = boto3.client(
        "bedrock-agentcore",
        config=Config(
            connect_timeout=10,
            read_timeout=850,
            retries={"max_attempts": 1, "mode": "standard"},
        ),
    )
    try:
        client.meta.service_model.operation_model("InvokeAgentRuntime")
        client.meta.service_model.operation_model("ListMemoryRecords")
    except Exception as exc:  # pragma: no cover - depends on managed Lambda SDK
        raise ApiError(
            503,
            "The Lambda runtime boto3 version does not include the required Bedrock AgentCore operations. "
            "Update the Lambda dependency bundle to boto3 1.40 or newer.",
        ) from exc
    return client


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body") or "{}"
    if isinstance(raw, str):
        raw_size = len(raw.encode("utf-8"))
    else:
        raw_size = len(raw) if isinstance(raw, (bytes, bytearray)) else 0
    if event.get("isBase64Encoded"):
        raw_size = (raw_size * 3) // 4
    if raw_size > MAX_BODY_BYTES:
        raise ApiError(413, f"Request body is too large (maximum {MAX_BODY_BYTES} bytes).")
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        except Exception as exc:
            raise ApiError(400, "Request body is not valid base64.") from exc
    try:
        payload = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ApiError(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise ApiError(400, "Request body must be a JSON object.")
    return payload



def _http_method(event: dict[str, Any]) -> str:
    return str(event.get("requestContext", {}).get("http", {}).get("method", "GET")).upper()


def _path(event: dict[str, Any]) -> str:
    path = str(event.get("rawPath") or "/")
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
    return path


def _invoke_runtime(payload: dict[str, Any], request_id: str = "") -> Any:
    settings = _settings()
    started = time.perf_counter()
    _log_json(logging.INFO, "agentcore_invoke_started", request_id=request_id)
    try:
        response = _agentcore_client().invoke_agent_runtime(
        agentRuntimeArn=settings["GAME_MASTER_ARN"],
        runtimeSessionId=settings["CAMPAIGN_SESSION_ID"],
        contentType="application/json",
        accept="application/json",
            payload=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )
    except Exception as exc:
        _log_json(logging.ERROR, "agentcore_invoke_failed", request_id=request_id, exception_type=type(exc).__name__)
        raise
    stream = response.get("response")
    if stream is None:
        raise RuntimeError("AgentCore Runtime response did not contain a 'response' stream.")
    try:
        raw = stream.read()
        if isinstance(raw, bytes):
            text = raw.decode("utf-8")
        else:
            text = str(raw)
    finally:
        close = getattr(stream, "close", None)
        if callable(close):
            close()
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        result = {"response": text}
    _log_json(
        logging.INFO,
        "agentcore_invoke_completed",
        request_id=request_id,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        response_type=type(result).__name__,
        response_keys=sorted(result.keys()) if isinstance(result, dict) else None,
    )
    return result


def _list_characters() -> list[dict[str, Any]]:
    settings = _settings()
    client = _agentcore_client()
    paginator = client.get_paginator("list_memory_records")
    characters: list[dict[str, Any]] = []
    pages = paginator.paginate(
        memoryId=settings["CHARACTERS_MEMORY_ID"],
        namespacePath="/characters/",
    )
    page_count = 0
    record_count = 0
    for page in pages:
        page_count += 1
        for record in page.get("memoryRecordSummaries", []):
            record_count += 1
            try:
                text = record.get("content", {}).get("text")
                if not text:
                    continue
                character = json.loads(text)
                if isinstance(character, dict):
                    characters.append(character)
            except (AttributeError, TypeError, json.JSONDecodeError):
                LOG.warning("Skipped a malformed character record in AgentCore Memory")
    _log_json(logging.INFO, "characters_memory_list_completed", pages=page_count, records_seen=record_count, characters_parsed=len(characters))
    return characters


def _find_character(name: str) -> dict[str, Any] | None:
    wanted = name.strip().casefold()
    if not wanted:
        return None
    for character in _list_characters():
        actual = str(character.get("name", "")).strip().casefold()
        if actual == wanted:
            return character
    return None


def _player_partition_key(character_name: str) -> str:
    normalized = character_name.strip().casefold()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return f"PLAYER#{digest}"


def _character_name_with_source(event: dict[str, Any], body: dict[str, Any]) -> tuple[str, str]:
    """Resolve identity only from an authenticated player URL prefix."""
    del body
    name = str(event.get("_player_name_from_path", "")).strip()
    if name:
        return name[:100], "authenticated_player_url"
    return "", "not_found"


def _verify_player_token(character_name: str, token: str) -> bool:
    """Validate a per-player bearer token using only a one-way hash in DynamoDB."""
    if not character_name or not token or len(token) > 128:
        return False
    result = _ddb_table().get_item(
        Key={"pk": _player_partition_key(character_name), "sk": "AUTH"},
        ConsistentRead=True,
        ProjectionExpression="token_hash, #status",
        ExpressionAttributeNames={"#status": "status"},
    )
    item = result.get("Item")
    if not item or item.get("status") != "ACTIVE":
        return False
    expected = str(item.get("token_hash", ""))
    actual = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return bool(expected) and hmac.compare_digest(expected, actual)


def _consume_rate_limit(character_name: str, limit_name: str, limit: int, message: str) -> None:
    """Atomically count one request in a per-player, per-minute DynamoDB bucket."""
    if limit < 1:
        raise ApiError(503, f"{limit_name} must be set to a positive integer.")
    now = int(time.time())
    minute_bucket = now // 60
    action_key = "TURN" if limit_name == "PLAYER_TURNS_PER_MINUTE" else "REQUEST"
    try:
        _ddb_table().update_item(
            Key={
                "pk": _player_partition_key(character_name),
                "sk": f"RATE#{action_key}#{minute_bucket:012d}",
            },
            UpdateExpression="SET expires_at = :expires ADD request_count :one",
            ConditionExpression="attribute_not_exists(request_count) OR request_count < :limit",
            ExpressionAttributeValues={
                ":expires": now + 180,
                ":one": 1,
                ":limit": limit,
            },
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ApiError(429, message) from exc
        raise


def _enforce_player_rate_limits(character_name: str, method: str, path: str) -> None:
    """Apply broad per-player request limits and a stricter Game Master turn limit."""
    request_limit = int(os.getenv("PLAYER_REQUESTS_PER_MINUTE", "60"))
    _consume_rate_limit(
        character_name,
        "PLAYER_REQUESTS_PER_MINUTE",
        request_limit,
        f"Request limit reached ({request_limit} requests per minute). Please wait until the next minute and retry.",
    )
    if method == "POST" and path in ("/inquire", "/turn"):
        turn_limit = int(os.getenv("PLAYER_TURNS_PER_MINUTE", "6"))
        _consume_rate_limit(
            character_name,
            "PLAYER_TURNS_PER_MINUTE",
            turn_limit,
            f"Action limit reached ({turn_limit} turns per minute). Please wait before sending another action.",
        )


def _stable_player_id(character_name: str, character: dict[str, Any] | None) -> str:
    del character
    digest = hashlib.sha256(character_name.strip().casefold().encode("utf-8")).hexdigest()[:24]
    return f"character-{digest}"


def _acquire_turn_lock() -> str:
    table = _ddb_table()
    now = int(time.time())
    lease = int(os.getenv("LOCK_LEASE_SECONDS", "960"))
    lock_id = str(uuid.uuid4())
    try:
        table.update_item(
            Key={"pk": CAMPAIGN_PK, "sk": LOCK_SK},
            UpdateExpression="SET lock_owner = :owner, lock_until = :until, expires_at = :ttl",
            ConditionExpression="attribute_not_exists(lock_until) OR lock_until < :now",
            ExpressionAttributeValues={
                ":owner": lock_id,
                ":until": now + lease,
                ":ttl": now + (lease * 2),
                ":now": now,
            },
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise ApiError(
                409,
                "Another player is taking a turn. Your action has not been sent; please try again shortly.",
            ) from exc
        raise
    return lock_id


def _release_turn_lock(lock_id: str) -> None:
    try:
        _ddb_table().update_item(
            Key={"pk": CAMPAIGN_PK, "sk": LOCK_SK},
            UpdateExpression="SET expires_at = :ttl REMOVE lock_owner, lock_until",
            ConditionExpression="lock_owner = :owner",
            ExpressionAttributeValues={
                ":owner": lock_id,
                ":ttl": int(time.time()) + 86400,
            },
        )
    except Exception:
        LOG.error("Could not release the campaign turn lock; its lease will expire")


def _append_message(
    role: str,
    content: str,
    *,
    response_payload: Any | None = None,
) -> None:
    """Persist a visible message and, for GM turns, its structured result."""
    table = _ddb_table()
    counter = table.update_item(
        Key={"pk": CAMPAIGN_PK, "sk": COUNTER_SK},
        UpdateExpression="ADD message_sequence :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    sequence = int(counter["Attributes"]["message_sequence"])
    now = int(time.time())
    item = {
        "pk": CAMPAIGN_PK,
        "sk": f"MESSAGE#{sequence:020d}",
        "role": role,
        "content": content,
        "created_at": now,
        "expires_at": now + MESSAGE_TTL_SECONDS,
    }
    if response_payload is not None:
        item["response_json"] = json.dumps(
            response_payload, ensure_ascii=False, default=str
        )
    table.put_item(Item=item)


def _read_messages() -> list[dict[str, Any]]:
    """Return the exact message shape consumed by the published Vue frontend.

    The frontend maps user text blocks from content[*].text and assistant
    StoryOutput tool-use blocks from content[*].toolUse.input. Reconstruct
    those shapes from the shared DynamoDB feed.
    """
    result = _ddb_table().query(
        KeyConditionExpression=Key("pk").eq(CAMPAIGN_PK) & Key("sk").begins_with("MESSAGE#"),
        FilterExpression=Attr("expires_at").gt(int(time.time())),
        ScanIndexForward=False,
        ConsistentRead=True,
        Limit=MAX_MESSAGES,
    )
    items = list(reversed(result.get("Items", [])))
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": [{"text": "Shared campaign history preamble."}]}
    ]
    for item in items:
        role = str(item.get("role", "assistant"))
        text = str(item.get("content", ""))
        if role == "user":
            content_blocks: list[dict[str, Any]] = [{"text": text}]
        elif role == "assistant":
            story_output: Any = None
            response_json = item.get("response_json")
            if response_json:
                try:
                    story_output = json.loads(response_json)
                except (TypeError, json.JSONDecodeError):
                    _log_json(logging.WARNING, "invalid_stored_response_json")
            if not isinstance(story_output, dict):
                story_output = {"response": text, "dice_rolls": [], "actions_suggestions": []}
            else:
                story_output.setdefault("response", text)
                story_output.setdefault("dice_rolls", [])
                story_output.setdefault("actions_suggestions", [])
            content_blocks = [{"toolUse": {"name": "StoryOutput", "input": story_output}}]
        else:
            content_blocks = [{"text": text}]
        messages.append({"role": role, "content": content_blocks})
    return messages


def _visible_text(result: Any) -> str:
    """Extract only the user-facing Game Master narration for the shared feed."""
    def find_text(value: Any) -> str:
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, list):
            parts = [find_text(item) for item in value]
            return "\n".join(part for part in parts if part)
        if isinstance(value, dict):
            for key in ("response", "narrative", "text", "content", "message", "result", "output"):
                if key in value:
                    found = find_text(value[key])
                    if found:
                        return found
        return ""

    narrative = find_text(result)
    extras: list[str] = []
    if isinstance(result, dict):
        rolls = result.get("dice_rolls")
        if isinstance(rolls, list) and rolls:
            formatted = []
            for die in rolls:
                if isinstance(die, dict):
                    formatted.append(f"{die.get('dice_type', 'Roll')}: {die.get('result', '?')}")
            if formatted:
                extras.append("Dice: " + "; ".join(formatted))
        suggestions = result.get("actions_suggestions")
        if isinstance(suggestions, list) and suggestions:
            extras.append("Possible actions: " + " · ".join(str(x) for x in suggestions[:5]))
    return "\n\n".join(part for part in [narrative, *extras] if part).strip() or json.dumps(result, ensure_ascii=False, default=str)



def _extract_initial_character_name(question: str) -> str:
    """Extract the name from the hosted game's initial character-creation prompt."""
    patterns = (
        r"\bnew player named\s+(.+?)\s+who is\b",
        r"\bnew character named\s+(.+?)\s+who is\b",
        r"\bcharacter named\s+(.+?)\s+who is\b",
    )
    for pattern in patterns:
        match = re.search(pattern, question, flags=re.IGNORECASE)
        if match:
            return match.group(1).strip().strip("'\"")[:100]
    return ""

def _handle_inquire(event: dict[str, Any], body: dict[str, Any], request_id: str = "") -> dict[str, Any]:
    question_key = next((key for key in ("question", "prompt", "message") if body.get(key)), None)
    question = body.get(question_key) if question_key else None
    if not isinstance(question, str) or not question.strip():
        _log_json(logging.WARNING, "inquire_rejected_missing_question", request_id=request_id, body_keys=sorted(body.keys()), body_field_types={key: type(value).__name__ for key, value in body.items()})
        raise ApiError(400, "The request must include a non-empty 'question' string.")
    question = question.strip()
    if len(question) > MAX_QUESTION_LENGTH:
        raise ApiError(413, f"Question is too long (maximum {MAX_QUESTION_LENGTH} characters).")

    character_name, identity_source = _character_name_with_source(event, body)
    if not character_name:
        raise ApiError(401, "A valid player-specific Server URL is required. Use the URL generated by player_access.py.")
    _log_json(
        logging.INFO,
        "player_turn_accepted",
        request_id=request_id,
        character_name_sha256=hashlib.sha256(character_name.casefold().encode("utf-8")).hexdigest()[:12],
        question_chars=len(question),
    )
    initial_name = _extract_initial_character_name(question)
    if initial_name and initial_name.casefold() != character_name.casefold():
        raise ApiError(400, "The player URL is registered for a different character than the name in the creation form.")
    character = _find_character(character_name)
    _log_json(logging.INFO, "inquire_character_lookup", request_id=request_id, character_found=character is not None, character_name_sha256=hashlib.sha256(character_name.casefold().encode("utf-8")).hexdigest()[:12])
    player_id = _stable_player_id(character_name, character)
    character_json = (
        json.dumps(character, ensure_ascii=False)
        if character
        else f"No saved character record was found for {character_name!r}."
    )
    prompt = (
        f"[Current player character: {character_name}]\n"
        f"[Current player ID: {player_id}]\n"
        "The player submitting this turn is controlling the character named above. "
        "When the player says 'I' or 'my character', use this character, not another "
        "participant's character from the shared campaign.\n"
        f"[Current character sheet: {character_json}]\n\n"
        f"Player action: {question}"
    )

    lock_id = _acquire_turn_lock()
    try:
        feed_text = (
            f"{character_name} joined the campaign."
            if initial_name
            else f"{character_name}: {question}"
        )
        _append_message("user", feed_text)
        result = _invoke_runtime({"prompt": prompt}, request_id=request_id)
        visible_response = _visible_text(result)
        if visible_response:
            _append_message(
                "assistant",
                visible_response,
                response_payload=result,
            )
        return {"response": result}
    finally:
        _release_turn_lock(lock_id)


def _handle_messages(request_id: str = "") -> list[dict[str, Any]]:
    messages = _read_messages()
    _log_json(
        logging.INFO,
        "messages_feed_read",
        request_id=request_id,
        message_count=len(messages),
        roles=[message.get("role") for message in messages[-5:]],
        content_shape="user_text_blocks_and_assistant_story_output_tool_use",
    )
    return messages


def _strip_player_prefix(path: str) -> tuple[str, str, str]:
    """Extract a player name and bearer token from /player/<name>/<token>/... ."""
    match = re.match(r"^/player/([^/]+)/([A-Za-z0-9_-]{40,80})(/.*)?$", path, flags=re.IGNORECASE)
    if not match:
        if path.casefold().startswith("/player/"):
            raise ApiError(401, "Invalid player URL. Use the complete URL generated by player_access.py.")
        return path, "", ""
    player_name = unquote(match.group(1)).strip()
    token = match.group(2)
    route_path = match.group(3) or "/"
    if not player_name or player_name in {".", ".."} or "/" in player_name or len(player_name) > 100:
        raise ApiError(400, "Invalid player name in Server URL.")
    return route_path, player_name, token


def _route(event: dict[str, Any], request_id: str = "") -> tuple[int, Any]:
    method = _http_method(event)
    original_path = _path(event)
    if method == "OPTIONS":
        return 204, {}
    if method == "GET" and original_path in ("/", "/health", "/healthz"):
        return 200, {"status": "ok", "service": "once-upon-agentic-ai-multiplayer", "shared_campaign": True}

    path, player_name, player_token = _strip_player_prefix(original_path)
    if not player_name or not _verify_player_token(player_name, player_token):
        raise ApiError(401, "A valid player-specific Server URL is required. Generate one with player_access.py.")

    event = dict(event)
    event["_player_name_from_path"] = player_name
    _enforce_player_rate_limits(player_name, method, path)
    _log_json(
        logging.INFO,
        "authenticated_player_request",
        request_id=request_id,
        method=method,
        path=_redacted_path(original_path),
    )

    if method == "GET" and path == "/characters":
        character = _find_character(player_name)
        return 200, [character] if character is not None else []
    if method == "GET" and path == "/messages":
        return 200, _handle_messages(request_id=request_id)
    if method == "POST" and path in ("/inquire", "/turn"):
        body = _parse_body(event)
        return 200, _handle_inquire(event, body, request_id=request_id)
    if method == "GET" and path.startswith("/user/"):
        name = unquote(path[len("/user/"):]).strip()
        if not name:
            raise ApiError(400, "A character name is required in /user/{character_name}.")
        if name.casefold() != player_name.casefold():
            raise ApiError(403, "This player URL is not authorized to read a different character.")
        character = _find_character(name)
        if character is None:
            raise ApiError(404, f"Character '{name}' was not found in the Chapter 8 characters Memory.")
        return 200, character

    raise ApiError(404, f"Unknown endpoint: {method} {_redacted_path(original_path)}")


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    started = time.perf_counter()
    request_id = getattr(context, "aws_request_id", "") if context is not None else ""
    if not request_id:
        request_id = str(event.get("requestContext", {}).get("requestId", ""))
    metadata = _safe_request_metadata(event)
    metadata["request_id"] = request_id
    try:
        status_code, payload = _route(event, request_id=request_id)
        if status_code == 204:
            return {"statusCode": 204, "headers": {"cache-control": "no-store"}, "body": ""}
        response = _json_response(status_code, payload)
        if status_code >= 400:
            _log_json(logging.WARNING, "http_request_rejected", **metadata, status_code=status_code,
                      elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        elif LOG.isEnabledFor(logging.INFO):
            _log_json(logging.INFO, "http_request_completed", **metadata, status_code=status_code,
                      elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        return response
    except ApiError as exc:
        _log_json(
            logging.WARNING,
            "http_request_rejected",
            **metadata,
            status_code=exc.status_code,
            reason=exc.message,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return _json_response(exc.status_code, {"detail": exc.message, "error": exc.message})
    except ClientError as exc:
        error = exc.response.get("Error", {})
        code = error.get("Code", "AWSServiceError")
        _log_json(logging.ERROR, "aws_service_error", **metadata, aws_error_code=code,
                  elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        if code in {"AccessDeniedException", "AccessDenied", "UnrecognizedClientException"}:
            return _json_response(502, {
                "detail": "AWS denied access to the configured AgentCore Runtime or Memory. Check the Lambda role and Chapter 8 resource IDs.",
                "error_code": code,
                "request_id": request_id,
            })
        return _json_response(502, {"detail": "An AWS service request failed.", "error_code": code, "request_id": request_id})
    except Exception as exc:
        _log_json(logging.ERROR, "http_request_unhandled_error", **metadata,
                  exception_type=type(exc).__name__,
                  elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        LOG.error("Unhandled multiplayer API error (%s)", type(exc).__name__)
        return _json_response(502, {
            "detail": "The multiplayer backend could not complete the request. Check Lambda logs using the request ID.",
            "request_id": request_id,
        })
