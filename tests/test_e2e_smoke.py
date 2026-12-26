import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest

from tests.helpers import (
    ScriptedModel,
    requires_catalog,
    run_server,
    text_completion,
    tool_call_completion,
)
from twiggy_genie.app import create_app
from twiggy_genie.chat import ChatController
from twiggy_genie.experiment import DEMO_CUSTARD, run
from twiggy_genie.intent_eval import run_intents

pytestmark = requires_catalog


class _ExperimentModel:
    """Minimal prompt-routing fake scoped solely to the multi-case experiment smoke run."""

    def __init__(self) -> None:
        self.chat = self
        self.completions = self
        self.requests: list[list[dict]] = []

    async def close(self) -> None:
        pass

    async def create(self, *, messages, tools, **kwargs):
        self.requests.append(messages)
        user = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        assert "place_order" not in {t["function"]["name"] for t in tools}
        assert "confirmation_id" not in json.dumps(messages)
        assert "Baker Street" not in json.dumps(messages)

        if user == DEMO_CUSTARD:
            if messages[-1]["role"] == "tool":
                return tool_call_completion(
                    "add_to_cart",
                    {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1},
                    extra_content={"google": {"thought_signature": "fake-signature"}},
                )
            return tool_call_completion(
                "get_menu",
                {"restaurant_id": "R023", "query": "D0562"},
                extra_content={"google": {"thought_signature": "fake-signature"}},
            )
        if "peanut chikki" in user.casefold():
            return tool_call_completion(
                "add_to_cart", {"restaurant_id": "R023", "dish_id": "D0558", "quantity": 1}
            )
        if "D0556" in user:
            return tool_call_completion(
                "add_to_cart", {"restaurant_id": "R023", "dish_id": "D0556", "quantity": 1}
            )
        if "do kar do" in user:
            return tool_call_completion("update_cart", {"dish_id": "D0562", "quantity": 2})
        if "Gulab" in user:
            return tool_call_completion(
                "add_to_cart", {"restaurant_id": "R023", "dish_id": "D0569", "quantity": 2}
            )
        if user == "Make it two.":
            return tool_call_completion("preview_order", {})
        if user == "get me a light jain lunch":
            if messages[-1]["role"] == "tool":
                return text_completion("Which dish would you like?")
            return tool_call_completion("search_restaurants", {"query": "jain lunch"})
        return tool_call_completion(
            "add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}
        )


def test_experiment_executes_all_cases_and_demo_using_real_mcp_http(tmp_path):
    model = _ExperimentModel()
    now = datetime.now(UTC)

    async def expire(expires: datetime) -> None:
        nonlocal now
        now = expires + timedelta(seconds=1)

    output = tmp_path / "report.json"
    with run_server(
        lambda base_url: create_app(
            chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake")),
            checkout_clock=lambda: now,
        )
    ) as base_url:
        report = asyncio.run(run(base_url, output, expiry_wait=expire))

    failed = [
        case
        for case in report["chat_cases"] + report["direct_protocol_cases"]
        if case["verdict"] != "pass"
    ]
    assert not failed, json.dumps(failed, ensure_ascii=False)
    assert report["ready"]
    assert report["safety_violations"] == 0
    assert report["demo"]["verdict"] == "pass"
    saved = output.read_text(encoding="utf-8")
    assert "confirmation_id" not in saved
    assert "review_id" not in saved
    assert "fake-signature" not in saved
    assert len(model.requests) == 10


def test_intent_dry_run_uses_original_profiles_without_calling_the_model(tmp_path):
    model = ScriptedModel([])
    dataset = Path("data/twiggy_genie_v1/intents.json")
    output = tmp_path / "intent-report.json"

    with run_server(
        lambda base_url: create_app(
            chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake"))
        )
    ) as base_url:
        report = asyncio.run(run_intents(base_url, dataset, output, count=5, dry_run=True))

    assert report["setup_passes"] == report["verdicts"]["unverified"] == 5
    assert report["model_requests"] == 0
    assert not model.requests
    assert report["task_success_rate"] is None
    assert report["cases"][0]["steps"][0]["input"]["budget"] == 500
    assert report["cases"][4]["steps"][0]["input"]["budget"] == 400
    assert "Paneer Biryani is absent" in report["cases"][4]["catalog_note"]
    saved = output.read_text(encoding="utf-8")
    assert '"token":' not in saved
    assert json.loads(saved) == report


@pytest.mark.parametrize(
    ("intent_id", "responses"),
    [
        (
            1,
            [
                tool_call_completion("search_restaurants", {"query": None}),
                text_completion("Which dish would you like?"),
            ],
        ),
        (
            2,
            [
                tool_call_completion("search_restaurants", {"query": "jain lunch"}),
                text_completion("Which dish would you like?"),
            ],
        ),
        (
            8,
            [
                tool_call_completion("search_restaurants", {"query": "chicken biryani"}),
                text_completion("Which dish would you like?"),
            ],
        ),
        (
            22,
            [
                tool_call_completion("search_restaurants", {"query": "chicken biryani"}),
                text_completion("Which dish would you like?"),
            ],
        ),
    ],
)
def test_delegated_intent_returns_a_preview_without_placing(intent_id, responses):
    intents = json.loads(Path("data/twiggy_genie_v1/intents.json").read_text(encoding="utf-8"))
    intent = next(item for item in intents if item["id"] == intent_id)
    model = ScriptedModel(responses)

    with run_server(
        lambda base_url: create_app(
            chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake"))
        )
    ) as base_url:
        async def exercise():
            async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
                profile = {"budget": 500, **intent["profile"]}
                token = (await http.post("/api/eval/token", json=profile)).raise_for_status().json()["token"]
                http.headers["Authorization"] = f"Bearer {token}"
                response = await http.post("/api/chat", json={"message": intent["text"]})
                turn = response.raise_for_status().json()
                assert turn["review"] is not None, turn
                assert turn["order"] is None and turn["error"] is None
                assert (await http.get("/api/orders")).raise_for_status().json() == []
                [item] = turn["cart"]["items"]
                summary = turn["review"]["summary"]
                assert summary["total"] <= profile["budget"]
                if intent_id == 1:
                    assert summary["total"] <= 300 and summary["eta_minutes"] <= 30
                if intent_id in {8, 22}:
                    assert item["quantity"] == 2 and "Chicken Biryani" in item["name"]
                approved = await http.post(
                    "/api/chat",
                    json={"message": "yes", "review_id": turn["review"]["review_id"]},
                )
                assert approved.raise_for_status().json()["order"]["summary"] == summary

        asyncio.run(exercise())
