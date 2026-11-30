"""Low-cost Lambda + Function URL + DynamoDB CDK stack.

The public workshop UI remains hosted by GitHub Pages. This stack deploys only
its backend adapter and the shared-campaign turn lock.
"""
from __future__ import annotations

from pathlib import Path
import hashlib

from aws_cdk import (
    Aws,
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
)
from constructs import Construct


class MultiplayerStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        game_master_arn: str,
        characters_memory_id: str,
        campaign_session_id: str,
        lock_table_name: str = "",
        lock_lease_seconds: int = 960,
        cors_origin: str = "https://aws-samples.github.io",
        log_level: str = "WARNING",
        reserved_concurrent_executions: int | None = None,
        player_requests_per_minute: int = 60,
        player_turns_per_minute: int = 6,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if len(campaign_session_id) < 33:
            raise ValueError(
                "CAMPAIGN_SESSION_ID must be at least 33 characters for AgentCore Runtime."
            )
        if not game_master_arn.startswith("arn:") or ":runtime/" not in game_master_arn:
            raise ValueError("GAME_MASTER_ARN must be the full Game Master AgentCore Runtime ARN.")
        if not characters_memory_id or characters_memory_id.startswith("REPLACE_"):
            raise ValueError("CHARACTERS_MEMORY_ID must be the ID of the Chapter 8 characters Memory.")
        if lock_lease_seconds <= 900:
            raise ValueError(
                "LOCK_LEASE_SECONDS must exceed the 900-second Lambda timeout so a timed-out turn stays locked."
            )
        if reserved_concurrent_executions is not None and reserved_concurrent_executions < 0:
            raise ValueError("RESERVED_CONCURRENT_EXECUTIONS must be a non-negative integer or blank.")
        if player_requests_per_minute < 1 or player_turns_per_minute < 1:
            raise ValueError("PLAYER_REQUESTS_PER_MINUTE and PLAYER_TURNS_PER_MINUTE must be positive integers.")

        # One on-demand table stores the visible chat feed and the conditional turn lock.
        # The actual campaign conversation and character sheets remain in AgentCore.
        campaign_table = dynamodb.Table(
            self,
            "CampaignDataTable",
            table_name=lock_table_name.strip() or None,
            partition_key=dynamodb.Attribute(
                name="pk", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(
                name="sk", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="expires_at",
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=False
            ),
            removal_policy=RemovalPolicy.DESTROY,
        )

        lambda_dir = Path(__file__).resolve().parent / "lambda_src"
        if not (lambda_dir / "vendor" / "boto3").is_dir():
            raise ValueError(
                "Lambda SDK dependencies are missing. Run `python package_lambda.py` before `cdk synth` or `cdk deploy`."
            )

        name_suffix = hashlib.sha1(self.stack_name.encode("utf-8")).hexdigest()[:8]
        function_name = f"ouaa-multiplayer-{name_suffix}"
        log_group = logs.LogGroup(
            self,
            "MultiplayerLogGroup",
            log_group_name=f"/aws/lambda/{function_name}",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )

        backend = lambda_.Function(
            self,
            "MultiplayerApiFunction",
            function_name=function_name,
            description=(
                "Workshop-only API adapter for the shared Once Upon Agentic AI campaign."
            ),
            runtime=lambda_.Runtime.PYTHON_3_12,
            architecture=lambda_.Architecture.ARM_64,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset(str(lambda_dir)),
            memory_size=512,
            timeout=Duration.seconds(900),
            log_group=log_group,
            environment={
                "GAME_MASTER_ARN": game_master_arn,
                "CHARACTERS_MEMORY_ID": characters_memory_id,
                "CAMPAIGN_SESSION_ID": campaign_session_id,
                "LOCK_TABLE_NAME": campaign_table.table_name,
                "LOCK_LEASE_SECONDS": str(lock_lease_seconds),
                "LOG_LEVEL": log_level.strip().upper() or "WARNING",
                "PLAYER_REQUESTS_PER_MINUTE": str(player_requests_per_minute),
                "PLAYER_TURNS_PER_MINUTE": str(player_turns_per_minute),
            },
            reserved_concurrent_executions=reserved_concurrent_executions,
        )

        # Least-privilege access to the shared campaign table. The Lambda can
        # read player token hashes, query the shared feed, and mutate only the
        # lock/counter/message records used by this handler.
        backend.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"],
                resources=[campaign_table.table_arn],
            )
        )

        # Agent invocation is limited to the one Game Master Runtime and its
        # DEFAULT endpoint. Character reads are limited to the existing Memory.
        backend.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock-agentcore:InvokeAgentRuntime"],
                resources=[
                    game_master_arn,
                    f"{game_master_arn}/runtime-endpoint/DEFAULT",
                ],
            )
        )
        memory_arn = (
            f"arn:{Aws.PARTITION}:bedrock-agentcore:{Aws.REGION}:"
            f"{Aws.ACCOUNT_ID}:memory/{characters_memory_id}"
        )
        backend.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock-agentcore:ListMemoryRecords"],
                resources=[memory_arn],
            )
        )

        function_url = backend.add_function_url(
            auth_type=lambda_.FunctionUrlAuthType.NONE,
            cors=lambda_.FunctionUrlCorsOptions(
                allowed_origins=[cors_origin],
                allowed_methods=[lambda_.HttpMethod.GET, lambda_.HttpMethod.POST],
                allowed_headers=["content-type"],
                allow_credentials=False,
                max_age=Duration.hours(1),
            ),
        )
        public_server_url = function_url.url.rstrip("/")

        CfnOutput(
            self,
            "MultiplayerServerUrl",
            value=public_server_url,
            description=(
                "Pass this base URL to player_access.py to issue a private per-character Server URL."
            ),
        )
        CfnOutput(
            self,
            "MultiplayerFunctionName",
            value=backend.function_name,
            description="Lambda backend function name.",
        )
        CfnOutput(
            self,
            "CampaignDataTableName",
            value=campaign_table.table_name,
            description="On-demand DynamoDB table for the shared message feed, turn lock, and player tokens.",
        )
        CfnOutput(
            self,
            "ReservedConcurrencySetting",
            value=(str(reserved_concurrent_executions) if reserved_concurrent_executions is not None else "Not configured; uses account concurrency"),
            description="Optional function concurrency cap. Blank means no per-function reserved concurrency setting.",
        )
