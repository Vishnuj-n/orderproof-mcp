from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal, cast

from openai import APIError, APIStatusError, RateLimitError
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionMessageToolCallParam
from pydantic import BaseModel, ConfigDict, ValidationError

from twiggy_genie.catalog import RestaurantId, RestaurantSearch
from twiggy_genie.commerce import CartAddition, CartEdit
from twiggy_genie.llm import create_model_client

MAX_MODEL_ROUNDS = 4


class ModelUsage(BaseModel):
    model: str | None = None
    response_model: str | None = None
    requests: int = 0
    usage_responses: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error_status: int | None = None


class MenuQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    restaurant_id: RestaurantId
    query: str | None = None


class ChatAddition(CartAddition):
    restaurant_id: RestaurantId


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


TOOL_MODELS = {
    "search_restaurants": RestaurantSearch,
    "get_menu": MenuQuery,
    "add_to_cart": ChatAddition,
    "update_cart": CartEdit,
    "preview_order": NoArguments,
}
TOOL_DESCRIPTIONS = {
    "search_restaurants": "Search the customer's city for eligible dishes and alternatives.",
    "get_menu": "Find exact dish IDs, names, variant prices and listed allergens.",
    "add_to_cart": "Add the requested dish by its original menu ID and restaurant ID.",
    "update_cart": "Set an existing cart line to an absolute quantity or propose an atomic replacement.",
    "preview_order": "Present the current server-owned cart for customer review.",
}


@dataclass(frozen=True)
class ModelStep:
    kind: Literal["reply", "tool", "repair", "error"]
    content: str = ""
    assistant_content: str | None = None
    call_id: str = ""
    call_param: ChatCompletionMessageToolCallParam | None = None
    tool: str = ""
    args: BaseModel | None = None
    error: str = ""
    repair_messages: tuple[ChatCompletionMessageParam, ...] = ()


class ModelRunner:
    """Owns model client lifecycle, request budget, validation, and bounded repair."""

    def __init__(self, request_limit: int | None = None, model_factory=create_model_client) -> None:
        self._remaining = request_limit
        self._factory = model_factory
        self._model = None

    def rounds(self) -> range:
        """Return the round indices permitted for a single turn."""
        return range(MAX_MODEL_ROUNDS)

    def allows_read_tool(self, round_index: int) -> bool:
        """Return whether read-only catalog tools may still execute in this round."""
        return round_index < MAX_MODEL_ROUNDS - 1

    async def close(self) -> None:
        if self._model is not None:
            await self._model[0].close()

    async def step(
        self,
        messages: list[ChatCompletionMessageParam],
        usage: ModelUsage,
        *,
        round_index: int,
        can_repair: bool,
    ) -> ModelStep:
        if self._remaining is not None and self._remaining <= 0:
            return ModelStep(kind="error", error="model_request_limit")
        try:
            if self._model is None:
                self._model = self._factory()
            client, name = self._model
            usage.model = name
            if self._remaining is not None:
                self._remaining -= 1
            usage.requests += 1
            response = await client.chat.completions.create(
                model=name,
                messages=messages,
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "description": TOOL_DESCRIPTIONS[tool_name],
                            "parameters": schema.model_json_schema(),
                        },
                    }
                    for tool_name, schema in TOOL_MODELS.items()
                    if round_index < MAX_MODEL_ROUNDS - 1
                    or tool_name not in {"search_restaurants", "get_menu"}
                ],
                parallel_tool_calls=False,
                max_completion_tokens=350,
            )
        except APIStatusError as error:
            usage.error_status = error.status_code
            return ModelStep(
                kind="error",
                error="model_quota" if isinstance(error, RateLimitError) else "model_unavailable",
            )
        except (APIError, ValueError):
            return ModelStep(kind="error", error="model_unavailable")
        usage.response_model = response.model
        if response.usage is not None:
            usage.usage_responses += 1
            usage.prompt_tokens += response.usage.prompt_tokens
            usage.completion_tokens += response.usage.completion_tokens
        if not response.choices:
            return ModelStep(kind="error", error="model_empty_response")
        reply = response.choices[0].message
        calls = reply.tool_calls or []
        if not calls:
            return ModelStep(kind="reply", content=(reply.content or "").strip())
        if len(calls) != 1:
            if can_repair and round_index < MAX_MODEL_ROUNDS - 1 and (self._remaining is None or self._remaining > 0):
                tool_calls = [
                    cast(ChatCompletionMessageToolCallParam, item.model_dump(exclude_none=True))
                    for item in calls
                ]
                repair: list[ChatCompletionMessageParam] = [
                    {
                        "role": "assistant",
                        "content": reply.content,
                        "tool_calls": tool_calls,
                    }
                ]
                for item in calls:
                    repair.append(
                        {
                            "role": "tool",
                            "tool_call_id": item.id,
                            "content": json.dumps(
                                {
                                    "code": "multiple_tool_calls",
                                    "error": "Return exactly one tool call per turn.",
                                    "instruction": (
                                        "Retry with only one tool call; do not call multiple tools in parallel."
                                    ),
                                }
                            ),
                        }
                    )
                return ModelStep(kind="repair", repair_messages=tuple(repair))
            return ModelStep(kind="error", error="model_multiple_tool_calls")
        if calls[0].type != "function":
            return ModelStep(kind="error", error="model_unexpected_tool_type")
        call = calls[0]
        tool = call.function.name
        if tool not in TOOL_MODELS:
            return ModelStep(kind="error", error="model_unknown_tool")
        try:
            args = TOOL_MODELS[tool].model_validate_json(call.function.arguments)
        except ValidationError as exc:
            if can_repair and round_index < MAX_MODEL_ROUNDS - 1 and (self._remaining is None or self._remaining > 0):
                tool_call = cast(
                    ChatCompletionMessageToolCallParam, call.model_dump(exclude_none=True)
                )
                error_summary = "; ".join(
                    f"{'.'.join(str(part) for part in err['loc']) or 'arguments'}: {err['msg']}"
                    for err in exc.errors()[:5]
                )
                return ModelStep(
                    kind="repair",
                    repair_messages=(
                        {
                            "role": "assistant",
                            "content": reply.content,
                            "tool_calls": [tool_call],
                        },
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": json.dumps(
                                {
                                    "code": "invalid_arguments",
                                    "tool": tool,
                                    "error": error_summary,
                                    "instruction": "Fix the arguments to match the tool schema and retry.",
                                }
                            ),
                        },
                    ),
                )
            return ModelStep(kind="error", error="model_invalid_tool_args")
        return ModelStep(
            kind="tool",
            assistant_content=reply.content,
            call_id=call.id,
            call_param=cast(ChatCompletionMessageToolCallParam, call.model_dump(exclude_none=True)),
            tool=tool,
            args=args,
        )
