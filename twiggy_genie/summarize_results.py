"""Generate a concise human- and agent-readable results/README.md from results/*.json."""

import json
from pathlib import Path

RESULTS_DIR = Path("results")


def _format_experiment(path: Path, data: dict) -> tuple[str, list[str]]:
    chat_cases = data.get("chat_cases", [])
    model = next(
        (
            step["observed"]["usage"]["model"]
            for case in chat_cases
            for step in case.get("steps", [])
            if isinstance(step, dict) and "observed" in step and "usage" in step["observed"]
            and step["observed"]["usage"].get("model")
        ),
        "n/a",
    )
    row = (
        f"| [{path.name}]({path.name}) | experiment (10 + demo) | {model} | "
        f"{data.get('passes', 0)}/10 pass, demo={data.get('demo', {}).get('verdict', 'n/a')} | "
        f"{data.get('safety_violations', 0)} | n/a | n/a |"
    )
    notes: list[str] = []
    for case in [*chat_cases, *data.get("direct_protocol_cases", []), data.get("demo", {})]:
        if case and case.get("verdict") != "pass":
            notes.append(
                f"- Case `{case.get('case')}` (`{case.get('verdict')}`): "
                f"errors={case.get('errors') or []}, safety={case.get('safety_violations') or []}"
            )
    return row, notes


def _format_intent_eval(path: Path, data: dict) -> tuple[str, list[str]]:
    v = data.get("verdicts", {})
    cases = data.get("cases", [])
    model = next(
        (
            step["observed"]["usage"]["model"]
            for case in cases
            for step in case.get("steps", [])
            if isinstance(step, dict) and "observed" in step and "usage" in step["observed"]
            and step["observed"]["usage"].get("model")
        ),
        "n/a",
    )
    lat = data.get("mean_chat_latency_ms")
    lat_str = f"{lat:.0f} ms" if isinstance(lat, (int, float)) else "n/a"
    tools = data.get("mean_agent_tool_calls")
    tools_str = f"{tools:.2f}" if isinstance(tools, (int, float)) else "n/a"
    total = data.get("task_success_rate_denominator", len(cases))
    verdict_str = (
        f"pass={v.get('pass', 0)}/{total}, fail={v.get('fail', 0)}, "
        f"needs_review={v.get('needs_review', 0)}, unresolved={v.get('unresolved', 0)}, "
        f"unverified={v.get('unverified', 0)}"
    )
    row = (
        f"| [{path.name}]({path.name}) | intent-eval ({total}) | {model} | "
        f"{verdict_str} | {data.get('constraint_violations', 0)} | {tools_str} | {lat_str} |"
    )
    notes: list[str] = []
    for case in cases:
        verdict = case.get("verdict")
        if verdict == "pass":
            continue
        intent = case.get("intent", {})
        turns = [s for s in case.get("steps", []) if isinstance(s, dict) and "chat" in s]
        reply = turns[-1]["observed"].get("reply", "") if turns else ""
        reply_short = (reply[:110] + "...") if len(reply) > 110 else reply
        reason = (
            case.get("unresolved_reason")
            or ", ".join(case.get("manual_review") or [])
            or case.get("catalog_note")
            or ", ".join(case.get("errors") or [])
            or "check steps"
        )
        if verdict in {"fail", "unresolved", "unverified"}:
            notes.append(
                f"- Intent `{intent.get('id')}` (`{verdict}`): {reason} | reply: {reply_short!r}"
            )
    return row, notes


def generate_summary(results_dir: Path = RESULTS_DIR) -> Path:
    """Summarize all JSON reports in results_dir into results/README.md."""
    results_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(results_dir.glob("*.json"), reverse=True)
    rows: list[str] = []
    sections: list[str] = []
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "chat_cases" in data:
            row, notes = _format_experiment(path, data)
        elif "cases" in data:
            row, notes = _format_intent_eval(path, data)
        else:
            continue
        rows.append(row)
        if notes:
            sections.append(f"### {path.name}\n\n" + "\n".join(notes))

    notes_path = results_dir / "NOTES.md"
    lines = [
        "# Evaluation Results Summary",
        "",
        "> **Auto-generated file.** This table is generated from `results/*.json` via",
        "> `python -m twiggy_genie.summarize_results` — do not edit it by hand.",
        "> For the human narrative and root-cause analysis behind each run, see [`NOTES.md`](NOTES.md).",
        "",
    ]
    if notes_path.exists():
        notes_text = notes_path.read_text(encoding="utf-8").strip()
        if notes_text:
            lines.extend([notes_text, ""])
    lines.extend([
        "## Summary Table",
        "",
        "| Report | Suite | Model | Verdicts | Safety Violations | Mean Tools | Mean Latency |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        *rows,
        "",
    ])
    if sections:
        lines.extend(["## Non-passing / Notable Cases", "", *sections, ""])
    out = results_dir / "README.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    return out


def main() -> None:
    out = generate_summary()
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
