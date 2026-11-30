#!/usr/bin/env python3
"""Issue or revoke per-character bearer URLs for the Chapter 9 workshop API."""
from __future__ import annotations

import argparse
import hashlib
import secrets
import time
from urllib.parse import quote
from pathlib import Path

import boto3
from dotenv import load_dotenv
from botocore.exceptions import ClientError


def player_key(name: str) -> str:
    normalized = name.strip().casefold()
    return "PLAYER#" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("issue", "revoke"))
    parser.add_argument("--name", required=True, help="Exact character name used in the game")
    parser.add_argument("--table-name", help="DynamoDB table name (defaults to LOCK_TABLE_NAME)")
    parser.add_argument("--region", help="AWS Region (defaults to AWS_DEFAULT_REGION/AWS_REGION)")
    parser.add_argument("--base-url", help="Public Server URL printed by CDK (required for issue)")
    parser.add_argument("--rotate", action="store_true", help="Replace an existing token")
    args = parser.parse_args()
    if args.action == "issue" and not args.base_url:
        parser.error("issue requires --base-url")
    return args


def main() -> int:
    args = parse_args()
    import os

    load_dotenv(Path(__file__).resolve().parent / ".env")
    name = args.name.strip()
    if not name or len(name) > 100 or "/" in name or name in {".", ".."}:
        raise SystemExit("Character name must be 1–100 characters and must not contain '/'.")
    table_name = (args.table_name or os.getenv("LOCK_TABLE_NAME", "")).strip()
    region = (args.region or os.getenv("AWS_DEFAULT_REGION") or os.getenv("AWS_REGION") or "").strip() or None
    if not table_name:
        raise SystemExit("Provide --table-name or set LOCK_TABLE_NAME in your .env file.")

    table = boto3.resource("dynamodb", region_name=region).Table(table_name)
    key = {"pk": player_key(name), "sk": "AUTH"}

    if args.action == "revoke":
        table.delete_item(Key=key)
        print(f"Revoked the player URL for {name!r}. Existing URLs stop authorizing requests.")
        return 0

    token = secrets.token_urlsafe(32)
    now = int(time.time())
    item = {
        **key,
        "player_name": name,
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "status": "ACTIVE",
        "created_at": now,
        "updated_at": now,
    }
    try:
        if args.rotate:
            table.put_item(Item=item)
        else:
            table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise SystemExit(
                f"A player URL already exists for {name!r}. Use --rotate to invalidate the old URL and issue a new one."
            ) from exc
        raise

    url = args.base_url.rstrip("/") + f"/player/{quote(name, safe='')}/{token}"
    print("Player Server URL (share privately; it is a bearer credential):")
    print(url)
    if args.rotate:
        print("The previous URL for this character is now invalid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
