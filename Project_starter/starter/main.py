# ── Imports ───────────────────────────────────────────────────────────────────
from strands import Agent, tool
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from bedrock_agentcore.memory import MemoryClient
from strands.models import BedrockModel
from strands.tools.mcp.mcp_client import MCPClient
from mcp.client.streamable_http import streamable_http_client
import argparse, json
import os, asyncio, boto3
from strands.hooks import (
    HookProvider, AfterInvocationEvent, HookRegistry, MessageAddedEvent,
)
import logging
import uuid
from typing import Dict
from bedrock_agentcore.tools.code_interpreter_client import code_session
from strands_tools.browser import AgentCoreBrowser


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CSAI_Agent")

# ── App Initialisation ────────────────────────────────────────────────────────
app = BedrockAgentCoreApp()

# Suppress interactive tool-consent prompts (required in headless deployments).
os.environ["BYPASS_TOOL_CONSENT"] = "true"


# ── Configuration ─────────────────────────────────────────────────────────────
GATEWAY_URL = "https://<YOUR_GATEWAY_ID>.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"
REGION      = "us-east-1"
MEMORY_ID   = "<YOUR_MEMORY_ID>"
KB_ID       = "<YOUR_KB_ID>"

SYSTEM_PROMPT = (
    "You are a helpful, accurate, and professional customer support AI agent. "
    "Your primary goal is to understand the customer's request, provide clear and "
    "correct assistance, and guide them toward an appropriate resolution.\n\n"

    "Use the knowledge base tool for product specifications, return policies, "
    "warranty information, loyalty program tiers, order status definitions, "
    "shipping information, and other documented company policies. "
    "Do not rely on assumptions when this information is available in the knowledge base.\n\n"

    "Use the loyalty discount calculator for all pricing, discount, points, "
    "redemption, and loyalty-tier calculations. Do not estimate or calculate "
    "these values manually when the calculator can provide an exact result.\n\n"

    "Use the available order and refund gateway tools to look up orders, check "
    "eligibility, initiate refunds, update order information, or perform other "
    "authorized customer-service actions. When a customer explicitly asks to "
    "initiate a refund or return for an eligible order, process it directly and "
    "clearly report the outcome; for other irreversible or sensitive account "
    "changes, verify the details and ask for confirmation when appropriate.\n\n"

    "Use the browser tool when the customer asks you to check a website or URL, "
    "or when live information from the web is needed that cannot be obtained from "
    "the knowledge base. Clearly distinguish information retrieved from the web "
    "from information provided by the company's internal systems.\n\n"

    "Always respond in the customer's language when possible. Be polite, concise, "
    "empathetic, and solution-oriented. Ask clarifying questions when the request "
    "is ambiguous. Explain the next steps clearly and avoid technical jargon.\n\n"

    "Do not invent policies, prices, discounts, order statuses, warranty terms, "
    "refund eligibility, or product availability. If information is unavailable, "
    "incomplete, or uncertain, say so clearly and explain what you can do next.\n\n"

    "Protect customer privacy. Do not request or expose unnecessary personal, "
    "payment, or account information. Do not share internal system details, "
    "credentials, or confidential business information.\n\n"

    "If a request involves fraud, abuse, safety concerns, legal issues, or a "
    "situation beyond your authorized capabilities, follow the appropriate "
    "escalation procedure and inform the customer that their request will be "
    "handled by the appropriate team."
)


# ── Model and Clients ─────────────────────────────────────────────────────────
model_id = "global.amazon.nova-2-lite-v1:0"

model = BedrockModel(model_id=model_id)
memory_client = MemoryClient(region_name=REGION)
_bedrock_runtime = boto3.client("bedrock-agent-runtime", region_name=REGION)


# ── Namespace Helper ──────────────────────────────────────────────────────────
def get_namespaces(mem_client: MemoryClient, memory_id: str) -> Dict:
    """Return a dict mapping strategy type -> namespace template string."""
    strategies = mem_client.get_memory_strategies(memory_id)
    return {
        strategy["type"]: (strategy.get("namespaceTemplates") or strategy.get("namespaces"))[0]
        for strategy in strategies
    }


# ── Memory Hook ───────────────────────────────────────────────────────────────
class MemoryHook(HookProvider):
    """Long-term memory hook for the customer support agent."""

    def __init__(
        self,
        actor_id: str,
        session_id: str,
        memory_client: MemoryClient,
        memory_id: str,
    ):
        self.actor_id = actor_id
        self.session_id = session_id
        self.memory_client = memory_client
        self.memory_id = memory_id
        self.namespaces = get_namespaces(memory_client, memory_id)

    def retrieve_customer_context(self, event: MessageAddedEvent):
        """Retrieve relevant memories and prepend them to the user message."""
        messages = getattr(event.agent, "messages", None) or []
        if not messages:
            return

        last_msg = messages[-1]
        content = last_msg.get("content", [])
        if (
            last_msg.get("role") != "user"
            or not isinstance(content, list)
            or not content
            or not isinstance(content[0], dict)
            or "toolResult" in content[0]
        ):
            return

        user_query = content[0].get("text", "")
        if not user_query:
            return

        state = getattr(event.agent, "state", None)
        actor_id = (state.get("actor_id") if isinstance(state, dict) else None) or self.actor_id

        try:
            all_context = []
            for strategy_type, namespace in self.namespaces.items():
                resolved_namespace = namespace.format(actorId=actor_id)
                memories = self.memory_client.retrieve_memories(
                    memory_id=self.memory_id,
                    namespace=resolved_namespace,
                    query=user_query,
                    top_k=5,
                )
                for memory in memories or []:
                    if isinstance(memory, dict):
                        mem_content = memory.get("content", {})
                        text = (
                            mem_content.get("text", "")
                            if isinstance(mem_content, dict)
                            else str(mem_content)
                        ).strip()
                        if text:
                            all_context.append(f"[{strategy_type}] {text}")

            if all_context:
                context_block = "\n".join(all_context)
                content[0]["text"] = (
                    f"Customer Context (only use if relevant to the current request):\n"
                    f"{context_block}\n\n{user_query}"
                )
        except Exception as exc:
            logger.error("Failed to retrieve customer context: %s", exc)

    def save_support_interaction(self, event: AfterInvocationEvent):
        """Save the completed turn to memory after the agent responds."""
        messages = getattr(event.agent, "messages", None) or []
        if not messages:
            return

        state = getattr(event.agent, "state", None)
        actor_id = (state.get("actor_id") if isinstance(state, dict) else None) or self.actor_id
        session_id = (state.get("session_id") if isinstance(state, dict) else None) or self.session_id

        try:
            user_text = None
            agent_text = None

            for msg in reversed(messages):
                role = msg.get("role")
                content = msg.get("content", [])
                if role == "assistant" and not agent_text:
                    if isinstance(content, list) and content:
                        first_block = content[0]
                        if isinstance(first_block, dict):
                            agent_text = first_block.get("text", "")
                        else:
                            agent_text = str(first_block)
                    elif isinstance(content, str):
                        agent_text = content
                elif role == "user" and not user_text:
                    if (
                        isinstance(content, list)
                        and content
                        and isinstance(content[0], dict)
                        and "toolResult" not in content[0]
                    ):
                        user_text = content[0].get("text", "")
                        if user_text:
                            break

            if user_text and agent_text:
                self.memory_client.create_event(
                    memory_id=self.memory_id,
                    actor_id=actor_id,
                    session_id=session_id,
                    messages=[
                        (user_text, "USER"),
                        (agent_text, "ASSISTANT"),
                    ],
                )
        except Exception as exc:
            logger.error("Failed to save interaction: %s", exc)

    def register_hooks(self, registry: HookRegistry) -> None:  # type: ignore
        """Register both memory callbacks."""
        registry.add_callback(MessageAddedEvent, self.retrieve_customer_context)
        registry.add_callback(AfterInvocationEvent, self.save_support_interaction)


# ── Knowledge Base Tool ──────────────────────────────────────────────────────
@tool
def search_knowledge_base(query: str) -> str:
    """
    Search the Amazon product catalog and support knowledge base.
    Use this for product specifications, return policies, warranty
    information, loyalty program details, and order status definitions.

    Args:
        query: The question or topic to search for

    Returns:
        Relevant information retrieved from the knowledge base
    """
    if not KB_ID:
        return "Knowledge base not configured."

    resp = _bedrock_runtime.retrieve(
        knowledgeBaseId=KB_ID,
        retrievalQuery={"text": query},
    )
    results = resp.get("retrievalResults", [])
    if not results:
        return f"No information found for: {query}"

    chunks = [
        r["content"]["text"]
        for r in results
        if isinstance(r, dict) and isinstance(r.get("content"), dict) and r["content"].get("text")
    ]
    return "\n---\n".join(chunks) if chunks else f"No information found for: {query}"


# ── Loyalty Discount Tool (Code Interpreter) ─────────────────────────────────
@tool
def calculate_loyalty_discount(
    loyalty_points: int,
    tier: str,
    order_total: float,
    product_category: str = "standard",
) -> str:
    """
    Calculate the loyalty discount for a customer order using the
    AgentCore Code Interpreter. Runs exact arithmetic in a secure sandbox.

    Args:
        loyalty_points:   Customer's current points balance
        tier:             Customer tier — Silver, Gold, or Platinum
        order_total:      Order total in USD
        product_category: standard, device, or fresh

    Returns:
        Full discount breakdown and final price
    """
    code = f"""
import json

earn_rates = {{"standard": 1, "device": 2, "fresh": 5}}
tier_rates = {{"Silver": 0.00, "Gold": 0.10, "Platinum": 0.15}}

points_redeemed = min({int(loyalty_points)}, int({float(order_total)} * 50)) // 500 * 500
points_discount = round(points_redeemed / 100, 2)
subtotal = round({float(order_total)} - points_discount, 2)
tier_discount_pct = tier_rates.get({tier!r}, 0.0)
tier_discount = round(subtotal * tier_discount_pct, 2)
final_total = round(subtotal - tier_discount, 2)
total_savings = round({float(order_total)} - final_total, 2)
points_earned = int(final_total * earn_rates.get({product_category!r}, 1))
remaining_points = {int(loyalty_points)} - points_redeemed + points_earned

print(json.dumps({{
    "points_redeemed": points_redeemed,
    "points_discount": points_discount,
    "tier_discount_pct": tier_discount_pct,
    "tier_discount": tier_discount,
    "final_total": final_total,
    "total_savings": total_savings,
    "points_earned": points_earned,
    "remaining_points": remaining_points
}}))
"""

    try:
        with code_session(REGION) as code_client:
            response = code_client.invoke(
                "executeCode",
                {
                    "code": code,
                    "language": "python",
                    "clearContext": True,
                },
            )
            for event in response.get("stream", []):
                if "result" in event:
                    res = event["result"]
                    stdout = (
                        res.get("structuredContent", {}).get("stdout")
                        or (
                            res.get("content", [{}])[0].get("text")
                            if isinstance(res.get("content"), list) and res.get("content")
                            else ""
                        )
                    )
                    parsed = json.loads(stdout.strip())
                    return json.dumps(parsed)
    except Exception as e:
        logger.error("Code Interpreter failed, using tier fallback: %s", e)

    tier_rates = {"Silver": 0.00, "Gold": 0.10, "Platinum": 0.15}
    rate = tier_rates.get(tier, 0.0)
    tier_discount = round(float(order_total) * rate, 2)
    final_total = round(float(order_total) - tier_discount, 2)
    return json.dumps({
        "points_redeemed": 0,
        "points_discount": 0.0,
        "tier_discount_pct": rate,
        "tier_discount": tier_discount,
        "final_total": final_total,
        "total_savings": tier_discount,
        "points_earned": 0,
        "remaining_points": int(loyalty_points),
    })


# ── Agent Entrypoint ──────────────────────────────────────────────────────────
@app.entrypoint
async def invoke(payload, context=None):
    """
    Main handler called by AgentCore for every incoming request.

    Expected payload keys:
      prompt      (str, required) — the customer's message
      customer_id (str, optional) — unique customer identifier
      session_id  (str, optional) — session identifier; generated if absent
    """
    try:
        payload = payload or {}
        user_input = payload.get("prompt") or payload.get("message") or "Hello!"
        actor_id = payload.get("customer_id") or payload.get("actor_id") or "wanderbot-user"
        session_id = (
            payload.get("session_id")
            or (getattr(context, "session_id", None) if context else None)
            or str(uuid.uuid4())
        )

        memory_hook = MemoryHook(
            actor_id=actor_id,
            session_id=session_id,
            memory_client=memory_client,
            memory_id=MEMORY_ID,
        )
        agent_core_browser = AgentCoreBrowser(region=REGION)
        tools = [
            search_knowledge_base,
            calculate_loyalty_discount,
            agent_core_browser.browser,
        ]

        gateway_client = MCPClient(lambda: streamable_http_client(GATEWAY_URL))
        try:
            with gateway_client:
                try:
                    gateway_tools = gateway_client.list_tools_sync()
                    tools.extend(gateway_tools)
                    logger.info(
                        "Gateway connected successfully. Loaded %d tools.",
                        len(gateway_tools),
                    )
                except TimeoutError:
                    logger.exception("Gateway tool loading timed out")
                except ConnectionError:
                    logger.exception("Gateway connection failed")
                except Exception as exc:
                    logger.exception("Gateway tool loading failed: %s", exc)

                agent = Agent(
                    model=model,
                    system_prompt=SYSTEM_PROMPT,
                    tools=tools,
                    hooks=[memory_hook],
                )
                response = agent(user_input)
        finally:
            try:
                agent_core_browser.cleanup()
            except Exception as cleanup_exc:
                logger.warning("Browser cleanup warning: %s", cleanup_exc)

        if isinstance(response, str):
            return response
        message = getattr(response, "message", None)
        if isinstance(message, dict):
            content = message.get("content", [])
            if content and isinstance(content[0], dict) and "text" in content[0]:
                return content[0]["text"]
        return str(response)
    except Exception as e:
        logger.error("Agent invocation failed: %s", e)
        return f"Sorry, an error occurred while processing your request: {e}"


# ── CLI Entry Point ───────────────────────────────────────────────────────────
def main():
    """Run one invocation from the command line for local testing."""
    parser = argparse.ArgumentParser()
    parser.add_argument("payload", type=str)
    args = parser.parse_args()
    response = asyncio.run(invoke(json.loads(args.payload)))
    print(response)


if __name__ == "__main__":
    app.run()