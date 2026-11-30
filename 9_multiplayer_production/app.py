#!/usr/bin/env python3
"""CDK application for the Once Upon Agentic AI multiplayer adapter."""
from __future__ import annotations

import os
from pathlib import Path

from aws_cdk import App, Environment
from dotenv import load_dotenv

from multiplayer_stack import MultiplayerStack

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value or "REPLACE_" in value:
        raise ValueError(
            f"{name} is missing or still contains a placeholder. Complete {HERE / '.env'} using values from Chapter 8."
        )
    return value


def runtime_arn_parts(arn: str) -> tuple[str, str]:
    parts = arn.split(":", 5)
    valid = (
        len(parts) == 6
        and parts[0] == "arn"
        and bool(parts[1])
        and parts[2] == "bedrock-agentcore"
        and bool(parts[3])
        and len(parts[4]) == 12
        and parts[4].isdigit()
        and parts[5].startswith("runtime/")
        and bool(parts[5][len("runtime/"):])
        and "/" not in parts[5][len("runtime/"):]
    )
    if not valid:
        raise ValueError(
            "GAME_MASTER_ARN must be the full Chapter 8 Game Master AgentCore Runtime ARN "
            "(including its 12-digit AWS account ID)."
        )
    return parts[3], parts[4]


app = App()

game_master_arn = required("GAME_MASTER_ARN")
runtime_region, runtime_account = runtime_arn_parts(game_master_arn)
region = (
    os.getenv("CDK_DEFAULT_REGION")
    or os.getenv("AWS_DEFAULT_REGION")
    or os.getenv("AWS_REGION")
    or runtime_region
)
account = (
    os.getenv("CDK_DEFAULT_ACCOUNT")
    or os.getenv("AWS_ACCOUNT_ID")
    or runtime_account
)
if region != runtime_region:
    raise ValueError(
        f"CDK Region ({region}) does not match the Game Master Runtime Region ({runtime_region}). "
        "Use the same Region as Chapter 8 in .env."
    )
if account != runtime_account:
    raise ValueError(
        f"CDK account ({account}) does not match the Game Master Runtime account ({runtime_account}). "
        "Use the same AWS account as Chapter 8."
    )

MultiplayerStack(
    app,
    "OnceUponAgenticAIMultiplayerStack",
    env=Environment(account=account, region=region),
    game_master_arn=game_master_arn,
    characters_memory_id=required("CHARACTERS_MEMORY_ID"),
    campaign_session_id=os.getenv(
        "CAMPAIGN_SESSION_ID", "once-upon-agentic-ai-shared-campaign-0001"
    ).strip(),
    lock_table_name=os.getenv("LOCK_TABLE_NAME", "").strip(),
    lock_lease_seconds=int(os.getenv("LOCK_LEASE_SECONDS", "960")),
    cors_origin=os.getenv("CORS_ORIGIN", "https://aws-samples.github.io").strip(),
    log_level=os.getenv("LOG_LEVEL", "WARNING").strip(),
    reserved_concurrent_executions=(
        int(os.getenv("RESERVED_CONCURRENT_EXECUTIONS", "").strip())
        if os.getenv("RESERVED_CONCURRENT_EXECUTIONS", "").strip()
        else None
    ),
    player_requests_per_minute=int(os.getenv("PLAYER_REQUESTS_PER_MINUTE", "60")),
    player_turns_per_minute=int(os.getenv("PLAYER_TURNS_PER_MINUTE", "6")),
)

app.synth()
