import sys, json
from graphify.extract import collect_files, extract
from pathlib import Path

d = json.loads(Path(".graphify_detect.json").read_text(encoding="utf-8-sig"))
code_files = []
for f in d.get("files", {}).get("code", []):
    p = Path(f)
    code_files.extend(collect_files(p) if p.is_dir() else [p])

if code_files:
    result = extract(code_files)
    Path(".graphify_ast.json").write_text(json.dumps(result, indent=2))
    nn = len(result["nodes"])
    ne = len(result["edges"])
    print(f"AST: {nn} nodes, {ne} edges")
else:
    Path(".graphify_ast.json").write_text(json.dumps({"nodes":[],"edges":[],"input_tokens":0,"output_tokens":0}))
    print("No code files - skipping AST extraction")
