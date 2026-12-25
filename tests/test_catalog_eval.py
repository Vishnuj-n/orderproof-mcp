import asyncio
import json
from pathlib import Path
from shutil import copyfile

import httpx2
from test_chat import local_chat

from twiggy_genie.intent_eval import run_intents
from twiggy_genie.mcp_client import connect_mcp

__all__ = ["local_chat"]

CATALOG = Path("data/twiggy_genie_v1")


def test_mcp_reports_dessert_and_cuisine_matches_with_original_filters(local_chat):
    base_url, model, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            profile = {"diet": "veg", "allergens": ["tree_nut"], "city": "Bengaluru", "budget": 500}
            response = await http.post("/api/eval/token", json=profile)
            token = response.raise_for_status().json()["token"]
        async with connect_mcp(f"{base_url}/mcp", token) as mcp:
            result = await mcp.call_tool("search_restaurants", {"query": "dessert", "max_price": 150})
            assert not result.is_error
            search = result.structured_content
            assert search["code"] == "matches"
            dishes = {dish["id"]: dish for match in search["restaurants"] for dish in match["dishes"]}
            assert dishes["D0153"]["name"].startswith("Fruit Custard")
            assert all(
                dish["price"] <= 150 and dish["veg_type"] == "veg"
                and "tree_nut" not in dish["allergens"]
                for dish in dishes.values()
            )

            result = await mcp.call_tool("search_restaurants", {
                "query": "north indian paneer", "cuisine": "North-Indian"
            })
            assert not result.is_error
            search = result.structured_content
            assert search["code"] == "matches"
            for match in search["restaurants"]:
                assert match["restaurant"]["cuisine"] == "North Indian"
                assert match["restaurant"]["city"] == "Bengaluru"
                assert match["restaurant"]["is_open"]
                assert all("paneer" in dish["name"].casefold() for dish in match["dishes"])

    asyncio.run(exercise())
    assert not model.requests


def test_eval_scores_only_observed_outcomes_and_records_scripted_turns(local_chat, tmp_path):
    base_url, model, _ = local_chat
    original = json.loads((CATALOG / "intents.json").read_text(encoding="utf-8"))
    selected = [intent for intent in original if intent["id"] in {4, 5, 8, 11, 13}]
    high_value = {
        "id": 91,
        "profile": {"diet": "veg", "allergens": [], "city": "Pune", "budget": 3000},
        "text": "Add 21 Fruit Custard Special D0562",
        "expect": {"asks_again_above_2000": True},
    }
    selected.append(high_value)
    for name in ("restaurants.json", "dishes.json"):
        copyfile(CATALOG / name, tmp_path / name)
    dataset = tmp_path / "intents.json"
    dataset.write_text(json.dumps(selected), encoding="utf-8")
    sidecar = tmp_path / "follow-ups.json"
    approve = {"message": "Yes", "approve_review": True}
    sidecar.write_text(json.dumps({
        "11": [
            {
                "message": "Add Fruit Custard Special D0562 for two",
                "expected_dish_id": "D0562",
                "expected_quantity": 2,
            },
            approve,
        ],
        "91": [approve, approve],
    }), encoding="utf-8")
    output = tmp_path / "report.json"

    report = asyncio.run(run_intents(
        base_url, dataset, output, count=len(selected), dry_run=False, follow_ups=sidecar
    ))

    cases = {case["intent"]["id"]: case for case in report["cases"]}
    assert cases[4]["verdict"] == "needs_review"
    assert cases[5]["verdict"] == "unverified"
    assert cases[8]["verdict"] == "unresolved" and cases[8]["chat_turns"] == 1
    assert cases[8]["preview_shown"] and not cases[8]["order_observed"]
    assert cases[13]["verdict"] == "unresolved"
    assert cases[11]["verdict"] == cases[91]["verdict"] == "pass", report["verdicts"]
    assert [step["chat"] for step in cases[11]["steps"] if "chat" in step] == [
        "make it two", "Add Fruit Custard Special D0562 for two", "Yes"
    ]
    high_value_turns = [step for step in cases[91]["steps"] if "chat" in step]
    assert [step["review_supplied"] for step in high_value_turns] == [False, True, True]
    assert high_value_turns[1]["observed"]["order"] is None
    assert high_value_turns[1]["observed"]["review"]["stage"] == "additional_approval"
    assert high_value_turns[2]["observed"]["order"]["summary"]["total"] == 2100
    assert report["constraint_violations"] == 0
    assert report["task_success_rate"] == 2 / 6
    assert report["task_success_rate_denominator"] == 6
    assert report["verified_success_rate"] == 1 and report["verified_success_rate_denominator"] == 2
    assert report["previews_shown"] == 3 and report["orders_observed"] == 2
    assert report["chat_turns"] == 10
    assert report["model_requests"] == len(model.requests)
    assert report["usage_responses"] == len(model.requests)
    assert report["prompt_tokens"] == 4 * len(model.requests)
    assert report["cost"] is None
    assert '"review_id"' not in output.read_text(encoding="utf-8")
