# Customer Support AI Agent — Runtime Package

Runtime package and Lambda backends for the Amazon Bedrock AgentCore customer support agent.

## Contents

- `main.py`: Strands `Agent` entrypoint (`BedrockAgentCoreApp`), `MemoryHook`, Bedrock Knowledge Base retrieval tool, Code Interpreter loyalty discount calculator, `AgentCoreBrowser` integration, and MCP Gateway client.
- `setup_permissions.py`: Parses `KB_ID`, `MEMORY_ID`, and `REGION` from `main.py` and attaches the `CustomerSupportIntegrations` inline IAM policy to the deployed runtime execution role.
- `product_catalog.txt`: Product catalog, return policy, warranty, and loyalty program source document for the Bedrock Knowledge Base.
- `lambda/order_tracker.py`: Mock order and customer lookup handler for API Gateway REST proxy integration.
- `lambda/refund_processor.py` & `lambda/lambda_schema`: Refund and return-label Lambda handler and MCP tool schema.

## Quick Commands

```bash
uv sync --python 3.13
uv run agentcore deploy
uv run setup_permissions.py
```
