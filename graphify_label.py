import json, pathlib
from graphify.build import build_from_json
from graphify.cluster import score_all
from graphify.analyze import god_nodes, surprising_connections, suggest_questions
from graphify.report import generate

extraction = json.loads(pathlib.Path(".graphify_extract.json").read_text(encoding="utf-8"))
detection  = json.loads(pathlib.Path(".graphify_detect.json").read_text(encoding="utf-8-sig"))
analysis   = json.loads(pathlib.Path(".graphify_analysis.json").read_text(encoding="utf-8"))

G = build_from_json(extraction)
communities = {int(k): v for k, v in analysis["communities"].items()}
cohesion = {int(k): v for k, v in analysis["cohesion"].items()}
tokens = {"input": extraction.get("input_tokens", 0), "output": extraction.get("output_tokens", 0)}

# Human-readable community labels (top 20 hand-labelled, rest auto-named)
labels = {
    0:  "Risk & Portfolio Analytics",
    1:  "Core Python Modules",
    2:  "Gate Verification Primitives",
    3:  "Benchmark & Validation Engine",
    4:  "API Auth & User Management",
    5:  "Infrastructure & Configuration",
    6:  "Demo & Strategy Generation",
    7:  "Backtest Engine & Parity Tests",
    8:  "Market Data Adapter Specs",
    9:  "API Server & Strategy Layer",
    10: "Project Overview & Orchestration",
    11: "Rust Backtest Engine Core",
    12: "Reflexion Loop Tests",
    13: "CRV Verification Suite",
    14: "Walk-Forward Validation",
    15: "Release Quality Evidence",
    16: "Policy Primitive Tests",
    17: "API Key & Rate Limiting",
    18: "Evidence Primitive Tests",
    19: "Readiness Scoring Tests",
}
# Fill remaining with auto names
for i in range(20, 116):
    labels[i] = f"Module Group {i}"

questions = suggest_questions(G, communities, labels)
report = generate(G, communities, cohesion, labels, analysis["gods"], analysis["surprises"],
                  detection, tokens, ".", suggested_questions=questions)
pathlib.Path("graphify-out/GRAPH_REPORT.md").write_text(report, encoding="utf-8")
pathlib.Path(".graphify_labels.json").write_text(json.dumps({str(k): v for k, v in labels.items()}), encoding="utf-8")
print("Report updated with community labels")
