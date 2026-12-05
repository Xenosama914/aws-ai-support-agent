# Customer Support AI Agent — Amazon Bedrock AgentCore

I designed and built this end-to-end customer support AI agent using **Amazon Bedrock AgentCore**, the **Strands Agents SDK**, and **Amazon Nova 2 Lite** (`global.amazon.nova-2-lite-v1:0`). The agent handles order tracking, refund processing, product/policy Q&A via RAG, cross-session customer memory, sandboxed loyalty discount calculations, and live web browsing.

---

## Architecture

```mermaid
flowchart LR
    U[Customer Request] --> R[AgentCore Runtime<br/>BedrockAgentCoreApp]
    R --> A[Strands Agent<br/>Amazon Nova 2 Lite]

    A --> KB[search_knowledge_base<br/>Bedrock Knowledge Base]
    A --> CI[calculate_loyalty_discount<br/>AgentCore Code Interpreter]
    A --> BR[AgentCoreBrowser<br/>Live Web Access]
    A <--> MEM[MemoryHook<br/>AgentCore Memory]
    A --> MCP[MCPClient<br/>AgentCore Gateway]

    MCP --> APIGW[API Gateway REST Proxy]
    APIGW --> L1[order_tracker.py<br/>Lambda]
    MCP --> L2[refund_processor.py<br/>Lambda]
```

### Core Components Built

- **Agent Runtime & Entrypoint (`Project_starter/starter/main.py`)**:
  - Hosts the Strands `Agent` inside `BedrockAgentCoreApp` (`@app.entrypoint async def invoke`) with `BYPASS_TOOL_CONSENT=true` for headless cloud execution.
- **External Tooling via MCP (`AgentCore Gateway`)**:
  - Connects to the AgentCore Gateway over Streamable HTTP (`MCPClient`) to decouple backend business logic from the agent runtime:
    - **`order_tracker.py`** (exposed via API Gateway REST proxy): `GET /orders/{order_id}`, `GET /customers/{customer_id}/orders`, `GET /customers/{customer_id}`.
    - **`refund_processor.py`** (direct Lambda target using `lambda_schema`): `initiate_refund`, `check_refund_status`, `get_return_label`.
- **Retrieval-Augmented Generation (`search_knowledge_base`)**:
  - Queries a managed Amazon Bedrock Knowledge Base populated with `product_catalog.txt` for product specifications, warranty terms, return windows, and loyalty tier rules.
- **Cross-Session Memory (`MemoryHook`)**:
  - Implements a custom Strands `HookProvider` that automatically resolves strategy namespaces (`get_namespaces`), injects relevant customer facts and preferences on `MessageAddedEvent`, and persists conversation turns on `AfterInvocationEvent`.
- **Sandboxed Arithmetic (`calculate_loyalty_discount`)**:
  - Executes Python discount and points-redemption logic inside the **AgentCore Code Interpreter** (`code_session`), with a deterministic tier-discount fallback (`Silver` 0%, `Gold` 10%, `Platinum` 15%) if the sandbox is unavailable.
- **Live Web Navigation (`AgentCoreBrowser`)**:
  - Integrates the managed browser tool with guaranteed session cleanup in a `finally` block.
- **IAM Provisioning Helper (`setup_permissions.py`)**:
  - Parses `KB_ID`, `MEMORY_ID`, and `REGION` directly from `main.py` via Python AST validation and applies an inline IAM policy (`CustomerSupportIntegrations`) to the runtime execution role.

---

## Engineering Decisions & Lessons Learned

- **Decoupling Tools via MCP Gateway**: Keeping `order_tracker.py` and `refund_processor.py` behind the AgentCore Gateway allows backend API routes and Lambda handlers to evolve independently without redeploying the agent runtime.
- **Resilient Code Interpreter Integration**: Initial testing surfaced `AccessDeniedException` on `bedrock-agentcore:StartCodeInterpreterSession` and environment inconsistencies outside `uv`. Updating the execution role permissions, standardizing commands under `uv run`, and adding a deterministic tier-discount fallback ensured reliable pricing calculations.
- **Production Hardening Roadmap**: In a production rollout, the Gateway's `NONE` authorizer should be replaced with OAuth/JWT or IAM authentication, IAM policies scoped strictly to least privilege, human-in-the-loop approval added for high-value refunds, and CloudWatch alarms configured for latency, error rates, and token consumption.

---

## Repository Structure

```text
.
├── .gitignore
├── README.md
└── Project_starter/
    ├── LICENSE.txt
    ├── reflection.txt
    ├── screenshots/                     # Execution logs & end-to-end test outputs
    └── starter/
        ├── main.py                      # Agent runtime, hooks, RAG, Code Interpreter, Browser & MCP
        ├── setup_permissions.py         # IAM inline policy provisioning script
        ├── pyproject.toml               # Python 3.13+ dependencies (uv)
        ├── uv.lock
        ├── product_catalog.txt          # Knowledge Base source document
        ├── .bedrock_agentcore.yaml      # AgentCore deployment config (anonymized)
        └── lambda/
            ├── order_tracker.py         # Order & customer lookup Lambda (API Gateway proxy)
            ├── refund_processor.py      # Refund & return label Lambda (MCP target)
            └── lambda_schema            # Tool input schema for refund_processor
```

---

## Setup & Deployment

### Prerequisites

- Python 3.13+ and [`uv`](https://docs.astral.sh/uv/)
- AWS CLI configured in `us-east-1` with access to Amazon Bedrock (`global.amazon.nova-2-lite-v1:0`), Bedrock AgentCore, Lambda, API Gateway, and S3
- `bedrock-agentcore-starter-toolkit` (`agentcore` CLI)

### 1. Install Dependencies

```bash
cd Project_starter/starter
uv sync --python 3.13
```

### 2. Deploy AWS Backends & Configure IDs

1. Deploy `lambda/order_tracker.py` behind an API Gateway REST API (`GET /orders/{order_id}`, `GET /customers/{customer_id}/orders`, `GET /customers/{customer_id}`) and `lambda/refund_processor.py` using `lambda/lambda_schema`.
2. Create an AgentCore Gateway exposing both targets and note the `/mcp` URL.
3. Upload `product_catalog.txt` to S3, create and sync a Bedrock Knowledge Base, and create an AgentCore Memory resource.
4. Set `GATEWAY_URL`, `REGION`, `MEMORY_ID`, and `KB_ID` in `Project_starter/starter/main.py`.

### 3. Deploy to AgentCore & Apply IAM Permissions

```bash
uv run agentcore configure --entrypoint main.py --name customer_support_agent --deployment-type direct_code_deploy --runtime PYTHON_3_13 --disable-memory
uv run agentcore deploy
uv run setup_permissions.py
```

---

## Example Invocations & Verification

```bash
# Order tracking (API Gateway + Lambda via MCP)
uv run agentcore invoke '{"prompt": "Can you track order ORD-001?", "customer_id": "CUST-123", "session_id": "t1"}'

# Refund initiation (Lambda target via MCP)
uv run agentcore invoke '{"prompt": "I want to return my Kindle Paperwhite (ORD-002). Please initiate a refund.", "customer_id": "CUST-123", "session_id": "t2"}'

# Knowledge Base RAG
uv run agentcore invoke '{"prompt": "What are the benefits of the Platinum loyalty tier?", "customer_id": "CUST-123", "session_id": "t3"}'

# Loyalty discount calculation (Code Interpreter)
uv run agentcore invoke '{"prompt": "I am a Gold member with 4250 points. Calculate my discount on a $150 standard order.", "customer_id": "CUST-123", "session_id": "t5"}'

# Live web access (AgentCore Browser)
uv run agentcore invoke '{"prompt": "Go to https://www.udacity.com and tell me the page title.", "customer_id": "CUST-123", "session_id": "t6"}'
```

Verification screenshots and CloudWatch/Gateway execution logs are archived in `Project_starter/screenshots/`.
