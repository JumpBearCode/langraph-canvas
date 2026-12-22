"""The DAG JSON the canvas saves, and the rules it must satisfy before codegen.

    {
      "schema_version": 1,
      "id": "service-quality",
      "name": "Service quality",
      "nodes": [
        {"id": "n1", "type": "prompt", "name": "summary", "model": "gpt-4.1-mini",
         "system": "", "prompt": "Summarise:\n{input}", "temperature": 0, "x": 40, "y": 40},
        {"id": "n2", "type": "categorize", "name": "is_complaint", "model": "gpt-4.1-mini",
         "prompt": "Is the customer complaining?", "categories": ["yes", "no"]}
      ],
      "edges": [
        {"source": "n1", "target": "n2"},
        {"source": "n2", "target": "n3", "branch": "yes"}
      ]
    }

A node with no incoming edge is an entry node: its input is the transcript.
A node with no outgoing edge is a terminal node: its output is a final result.
"""

import re

SCHEMA_VERSION = 1
DAG_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
NODE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CATEGORY_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ -]{0,39}$")
RESERVED_NAMES = {"transcript", "input", "outputs", "payloads"}
MAX_NODES = 60


class DagError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def validate(dag):
    """Return a normalised copy of the DAG, or raise DagError listing every problem."""
    errors = []
    if not isinstance(dag, dict):
        raise DagError(["DAG must be a JSON object"])
    if dag.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    dag_id = dag.get("id", "")
    if not isinstance(dag_id, str) or not DAG_ID_RE.match(dag_id):
        errors.append("id must be lowercase letters, digits or '-' (max 63 chars)")
    name = dag.get("name") or dag_id
    if not isinstance(name, str) or len(name) > 80:
        errors.append("name must be a string of at most 80 characters")

    raw_nodes = dag.get("nodes") or []
    if not raw_nodes:
        errors.append("the DAG has no boxes")
    if len(raw_nodes) > MAX_NODES:
        errors.append(f"at most {MAX_NODES} boxes")

    nodes, by_id, names = [], {}, set()
    for i, raw in enumerate(raw_nodes):
        label = f"box #{i + 1}"
        if not isinstance(raw, dict):
            errors.append(f"{label}: must be an object")
            continue
        node_id, ntype, nname = raw.get("id"), raw.get("type"), raw.get("name", "")
        if isinstance(nname, str) and nname:
            label = f"box '{nname}'"
        if not isinstance(node_id, str) or not node_id or node_id in by_id:
            errors.append(f"{label}: missing or duplicate id")
            continue
        if ntype not in ("prompt", "categorize"):
            errors.append(f"{label}: type must be 'prompt' or 'categorize'")
            continue
        if not isinstance(nname, str) or not NODE_NAME_RE.match(nname) or nname in RESERVED_NAMES:
            errors.append(f"{label}: name must start with a lowercase letter and use only a-z, 0-9, _")
        elif nname in names:
            errors.append(f"{label}: name is used by more than one box")
        names.add(nname)
        model = raw.get("model", "")
        if not isinstance(model, str) or not MODEL_RE.match(model):
            errors.append(f"{label}: pick a model")
        prompt = raw.get("prompt", "")
        if not isinstance(prompt, str) or not prompt.strip():
            errors.append(f"{label}: prompt is empty")
        node = {
            "id": node_id,
            "type": ntype,
            "name": nname,
            "model": model,
            "system": raw.get("system") if isinstance(raw.get("system"), str) else "",
            "prompt": prompt if isinstance(prompt, str) else "",
            "x": raw.get("x", 0) if isinstance(raw.get("x", 0), (int, float)) else 0,
            "y": raw.get("y", 0) if isinstance(raw.get("y", 0), (int, float)) else 0,
        }
        temperature = raw.get("temperature", 0)
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            errors.append(f"{label}: temperature must be between 0 and 2")
            temperature = 0
        node["temperature"] = temperature
        if ntype == "categorize":
            cats = raw.get("categories") or []
            if (
                not isinstance(cats, list)
                or len(cats) < 2
                or len(set(cats)) != len(cats)
                or not all(isinstance(c, str) and CATEGORY_RE.match(c) for c in cats)
            ):
                errors.append(f"{label}: needs at least two distinct categories (letters, digits, space, - or _)")
                cats = []
            node["categories"] = list(cats)
        by_id[node_id] = node
        nodes.append(node)

    edges, seen = [], set()
    for raw in dag.get("edges") or []:
        if not isinstance(raw, dict):
            errors.append("an edge is not an object")
            continue
        source, target, branch = raw.get("source"), raw.get("target"), raw.get("branch")
        if source not in by_id or target not in by_id:
            errors.append("an edge points at a box that does not exist")
            continue
        if source == target:
            errors.append(f"box '{by_id[source]['name']}' is connected to itself")
            continue
        if by_id[source]["type"] == "categorize":
            if branch not in by_id[source].get("categories", []):
                errors.append(
                    f"edge from '{by_id[source]['name']}' must leave from one of its categories"
                )
                continue
        else:
            branch = None
        key = (source, target, branch)
        if key in seen:
            continue
        seen.add(key)
        edges.append({"source": source, "target": target, "branch": branch})

    # Kahn's algorithm: anything left over sits on a cycle.
    indegree = {n["id"]: 0 for n in nodes}
    for e in edges:
        indegree[e["target"]] += 1
    queue = [nid for nid, d in indegree.items() if d == 0]
    visited = 0
    while queue:
        nid = queue.pop()
        visited += 1
        for e in edges:
            if e["source"] == nid:
                indegree[e["target"]] -= 1
                if indegree[e["target"]] == 0:
                    queue.append(e["target"])
    if nodes and visited != len(nodes):
        errors.append("the boxes form a loop; a DAG cannot contain a cycle")

    if errors:
        raise DagError(errors)
    return {"schema_version": SCHEMA_VERSION, "id": dag_id, "name": name, "nodes": nodes, "edges": edges}
