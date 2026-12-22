import json
from pathlib import Path

import pytest

from graph import codegen
from graph.dagspec import DagError, validate

SAMPLE = json.loads(Path("samples/service-quality.dag.json").read_text())


async def run(dag, transcript):
    code, _ = codegen.generate(dag)
    return await codegen.load_module(code, dag["id"]).run(transcript)


async def test_branch_yes_runs_only_the_yes_side():
    result = await run(SAMPLE, "late order pick:yes")
    assert result["outputs"]["is_complaint"] == "yes"
    assert set(result["final"]) == {"escalation_note"}
    assert "satisfaction" not in result["outputs"]


async def test_branch_no_runs_only_the_no_side():
    result = await run(SAMPLE, "all good pick:no")
    assert set(result["final"]) == {"satisfaction"}


async def test_fan_in_waits_for_every_parallel_box():
    # is_complaint has two upstream boxes; it must see both of their outputs.
    code, _ = codegen.generate(SAMPLE)
    assert "g.add_edge(['sentiment', 'agent_politeness'], 'is_complaint')" in code
    result = await run(SAMPLE, "x pick:yes")
    assert "### sentiment" in result["outputs"]["escalation_note"]
    assert "### agent_politeness" in result["outputs"]["escalation_note"]


async def test_ten_parallel_boxes_all_become_final_results():
    nodes = [{"id": "a", "type": "prompt", "name": "first", "model": "m", "prompt": "p"}]
    edges = []
    for i in range(10):
        nodes.append({"id": f"b{i}", "type": "prompt", "name": f"feature_{i}", "model": "m", "prompt": "p"})
        edges.append({"source": "a", "target": f"b{i}"})
    result = await run({"id": "wide", "nodes": nodes, "edges": edges}, "hello")
    assert set(result["final"]) == {f"feature_{i}" for i in range(10)}


async def test_category_without_a_next_box_ends_the_run():
    dag = {
        "id": "gate",
        "nodes": [
            {"id": "c", "type": "categorize", "name": "relevant", "model": "m", "prompt": "p", "categories": ["yes", "no"]},
            {"id": "p", "type": "prompt", "name": "detail", "model": "m", "prompt": "p"},
        ],
        "edges": [{"source": "c", "target": "p", "branch": "yes"}],
    }
    result = await run(dag, "pick:no")
    assert result["outputs"] == {"relevant": "no"}
    result = await run(dag, "pick:yes")
    assert set(result["outputs"]) == {"relevant", "detail"}


def test_user_text_cannot_escape_into_code():
    hostile = '"""\nimport os\nos.system("touch /tmp/pwned")\n"""' + "{input} ' \\"
    dag = {"id": "x", "nodes": [{"id": "a", "type": "prompt", "name": "a", "model": "m", "prompt": hostile}], "edges": []}
    code, _ = codegen.generate(dag)
    module = codegen.load_module(code, "x")
    assert not hasattr(module, "os")


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d["edges"].append({"source": "n5", "target": "n1"}), "loop"),
        (lambda d: d["nodes"][0].update(name="Bad Name"), "name must start"),
        (lambda d: d["nodes"][1].update(name="summary"), "more than one box"),
        (lambda d: d["edges"][4].update(branch="maybe"), "one of its categories"),
        (lambda d: d["nodes"][3].update(categories=["yes"]), "at least two"),
        (lambda d: d["nodes"][0].update(prompt="  "), "prompt is empty"),
    ],
)
def test_validation_rejects(mutate, message):
    dag = json.loads(json.dumps(SAMPLE))
    mutate(dag)
    with pytest.raises(DagError) as err:
        validate(dag)
    assert message in str(err.value)


async def test_run_reports_token_usage_fields():
    result = await run(SAMPLE, "x pick:yes")
    # The fake model reports no usage; the fields must still be there for the callers that sum them.
    assert result["tokens_in"] == 0 and result["tokens_out"] == 0
