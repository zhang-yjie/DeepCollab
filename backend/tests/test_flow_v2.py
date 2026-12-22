"""workflow.v2 单文件流程声明回归：解析 → 机器/事件/停靠声明（inline fixture）。"""

from __future__ import annotations

from backend.skill_engine.definition import parse_prompt_sections, parse_workflow_v2


_WF = {
    "schema_version": "workflow.v2",
    "instance_machine": "run",
    "machines": {
        "run": {
            "initial": "A",
            "states": {
                "A": {
                    "prompt": "expert.plan",
                    "role": "expert",
                    "allowed_transitions": [{"event": "GO", "to": "B"}],
                },
                "B": {
                    "wait_user": {
                        "resume": "affirm",
                        "message": "继续？",
                        "options": ["继续"],
                        "affirmative": ["继续"],
                        "affirmative_command": "approve",
                        "otherwise": "stay",
                    },
                    "final": True,
                },
            },
        }
    },
    "events": {"go": {"command": "go", "label": "前进"}},
    "driving": {"max_actions_per_turn": 0, "stop_at": ["B"]},
}


def test_v2_parse_declares_flow():
    errors: list[str] = []
    wf = parse_workflow_v2(_WF, parse_prompt_sections("## prompt:expert.plan\n计划"),
                           errors)
    assert wf is not None and errors == [], errors
    assert set(wf.machines) == {"run"}
    assert wf.instance_machine == "run"
    assert wf.root.states["A"].transitions[0].event == "GO"
    assert wf.root.states["B"].wait_user.affirmative_command == "approve"
    assert wf.root.states["B"].wait_user.otherwise == "stay"
    assert wf.events["go"] == "go"
    assert wf.labels["go"] == "前进"
    assert wf.driving.max_actions_per_turn == 0
    assert list(wf.driving.stop_at) == ["B"]
    assert "expert.plan" in wf.prompts
