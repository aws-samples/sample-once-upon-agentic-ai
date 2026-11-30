from __future__ import annotations

import unittest

from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from multiplayer_stack import MultiplayerStack


class MultiplayerStackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App()
        cls.stack = MultiplayerStack(
            cls.app,
            "TestMultiplayerStack",
            env=Environment(account="123456789012", region="us-west-2"),
            game_master_arn="arn:aws:bedrock-agentcore:us-west-2:123456789012:runtime/gm-test",
            characters_memory_id="mem-test",
            campaign_session_id="once-upon-agentic-ai-shared-campaign-0001",
            lock_table_name="test-once-upon-locks",
        )
        cls.template = Template.from_stack(cls.stack)

    def test_one_lambda_and_one_on_demand_table(self):
        self.template.resource_count_is("AWS::Lambda::Function", 1)
        self.template.resource_count_is("AWS::DynamoDB::Table", 1)
        self.template.resource_count_is("AWS::Lambda::Url", 1)
        self.template.resource_count_is("AWS::Logs::LogGroup", 1)

    def test_no_always_on_or_extra_network_services(self):
        for resource_type in (
            "AWS::ECS::Cluster",
            "AWS::ECS::Service",
            "AWS::ElasticLoadBalancingV2::LoadBalancer",
            "AWS::EC2::VPC",
            "AWS::ApiGateway::RestApi",
            "AWS::ApiGatewayV2::Api",
            "AWS::S3::Bucket",
            "AWS::StepFunctions::StateMachine",
        ):
            self.template.resource_count_is(resource_type, 0)

    def test_function_url_is_public_but_cors_is_limited_to_workshop_origin(self):
        self.template.has_resource_properties(
            "AWS::Lambda::Url",
            {
                "AuthType": "NONE",
                "Cors": {
                    "AllowOrigins": ["https://aws-samples.github.io"],
                    "AllowMethods": ["GET", "POST"],
                    "AllowHeaders": ["content-type"],
                    "AllowCredentials": False,
                },
            },
        )

    def test_lambda_timeout_and_arm_architecture(self):
        self.template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Timeout": 900,
                "Architectures": ["arm64"],
                "Runtime": "python3.12",
            },
        )


    def test_no_cloudfront_acm_or_route53_resources(self):
        for resource_type in (
            "AWS::CloudFront::Distribution",
            "AWS::CloudFront::OriginAccessControl",
            "AWS::Route53::RecordSet",
            "AWS::CertificateManager::Certificate",
        ):
            self.template.resource_count_is(resource_type, 0)

    def test_rate_limits_are_configured_in_lambda_environment(self):
        self.template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": {
                        "PLAYER_REQUESTS_PER_MINUTE": "60",
                        "PLAYER_TURNS_PER_MINUTE": "6",
                    }
                }
            },
        )

    def test_optional_reserved_concurrency_sets_a_ceiling(self):
        app = App()
        stack = MultiplayerStack(
            app,
            "ReservedConcurrencyTestStack",
            env=Environment(account="123456789012", region="us-west-2"),
            game_master_arn="arn:aws:bedrock-agentcore:us-west-2:123456789012:runtime/gm-test",
            characters_memory_id="mem-test",
            campaign_session_id="once-upon-agentic-ai-shared-campaign-0001",
            lock_table_name="test-reserved-concurrency",
            reserved_concurrent_executions=5,
        )
        Template.from_stack(stack).has_resource_properties(
            "AWS::Lambda::Function",
            {"ReservedConcurrentExecutions": 5},
        )

    def test_default_stack_does_not_set_reserved_concurrency(self):
        function = self.template.find_resources("AWS::Lambda::Function")
        properties = next(iter(function.values())).get("Properties", {})
        self.assertNotIn("ReservedConcurrentExecutions", properties)

if __name__ == "__main__":
    unittest.main()
