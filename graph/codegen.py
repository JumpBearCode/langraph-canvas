"""DAG JSON -> LangGraph source code (one self-contained graph.py per DAG)."""

import hashlib
import importlib.util
import json
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .dagspec import validate

CODEGEN_VERSION = "2"

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)
# The only way a canvas value reaches the generated file: as a Python literal.
_env.filters["py"] = repr


def dag_sha256(dag):
    canonical = json.dumps(dag, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def generate(dag):
    """Validate the DAG and return (source_code, normalised_dag)."""
    dag = validate(dag)
    name_of = {n["id"]: n["name"] for n in dag["nodes"]}
    type_of = {n["name"]: n["type"] for n in dag["nodes"]}
    upstream = {n["name"]: [] for n in dag["nodes"]}
    downstream = {n["name"]: [] for n in dag["nodes"]}
    for e in dag["edges"]:
        source, target = name_of[e["source"]], name_of[e["target"]]
        if source not in upstream[target]:
            upstream[target].append(source)
        downstream[source].append((target, e["branch"]))

    def behind_a_branch(name, seen=None):
        """True when some categorize box sits upstream, i.e. the box may be skipped."""
        seen = seen or set()
        for parent in upstream[name]:
            if parent in seen:
                continue
            seen.add(parent)
            if type_of[parent] == "categorize" or behind_a_branch(parent, seen):
                return True
        return False

    # A box with several upstream boxes waits for all of them, unless one of
    # them may be skipped by a branch; then it runs when whichever arrives.
    waits_for_all = {
        name for name, parents in upstream.items() if len(parents) > 1 and not behind_a_branch(name)
    }

    nodes, plain_edges, terminal_prompts = [], [], []
    for n in dag["nodes"]:
        name = n["name"]
        view = dict(n, upstream=upstream[name])
        targets = downstream[name]
        if n["type"] == "categorize":
            view["branches"] = {
                cat: [t for t, branch in targets if branch == cat] for cat in n["categories"]
            }
            view["destinations"] = sorted({t for t, _ in targets}) + [END_NAME]
        else:
            for target, _ in targets:
                if target not in waits_for_all:
                    plain_edges.append((name, target))
            if not targets:
                terminal_prompts.append(name)
        nodes.append(view)

    code = _env.get_template("graph.py.j2").render(
        codegen_version=CODEGEN_VERSION,
        dag=dag,
        dag_sha256=dag_sha256(dag),
        nodes=nodes,
        entries=[name for name, parents in upstream.items() if not parents],
        plain_edges=plain_edges,
        join_edges=[(upstream[name], name) for name in upstream if name in waits_for_all],
        terminal_prompts=terminal_prompts,
        terminals=[name for name, targets in downstream.items() if not targets],
    )
    compile(code, f"<graph:{dag['id']}>", "exec")  # a template bug should fail here, not at deploy
    return code, dag


# LangGraph's END sentinel, as it must appear in a conditional edge's destination list.
END_NAME = "__end__"


def load_module(code, name):
    """Execute generated source and return it as a module (exposes GRAPH and run)."""
    spec = importlib.util.spec_from_loader(f"lgc_graph_{name.replace('-', '_')}", loader=None)
    module = importlib.util.module_from_spec(spec)
    exec(compile(code, f"<graph:{name}>", "exec"), module.__dict__)
    return module
