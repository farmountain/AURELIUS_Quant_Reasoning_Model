import json, pathlib

# Validate and merge all 7 semantic chunks
all_nodes = []
all_edges = []
all_hyperedges = []
seen_ids = set()
total_input = 0
total_output = 0

for i in range(1, 8):
    p = pathlib.Path(f".graphify_chunk_0{i}.json")
    if not p.exists():
        print(f"Chunk {i}: MISSING")
        continue
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        nodes = data.get("nodes", [])
        edges = data.get("edges", [])
        hyper = data.get("hyperedges", [])
        total_input += data.get("input_tokens", 0)
        total_output += data.get("output_tokens", 0)
        # Deduplicate nodes by id
        new_nodes = 0
        for n in nodes:
            if n["id"] not in seen_ids:
                seen_ids.add(n["id"])
                all_nodes.append(n)
                new_nodes += 1
        all_edges.extend(edges)
        all_hyperedges.extend(hyper)
        print(f"Chunk {i}: {new_nodes} new nodes, {len(edges)} edges, {len(hyper)} hyperedges")
    except Exception as e:
        print(f"Chunk {i}: ERROR - {e}")

semantic = {
    "nodes": all_nodes,
    "edges": all_edges,
    "hyperedges": all_hyperedges,
    "input_tokens": total_input,
    "output_tokens": total_output,
}
pathlib.Path(".graphify_semantic.json").write_text(json.dumps(semantic, indent=2), encoding="utf-8")
print(f"\nSemantic total: {len(all_nodes)} nodes, {len(all_edges)} edges, {len(all_hyperedges)} hyperedges")

# Now merge AST + semantic
ast = json.loads(pathlib.Path(".graphify_ast.json").read_text(encoding="utf-8-sig"))
ast_nodes = ast.get("nodes", [])
ast_edges = ast.get("edges", [])

ast_seen = {n["id"] for n in ast_nodes}
merged_nodes = list(ast_nodes)
for n in all_nodes:
    if n["id"] not in ast_seen:
        merged_nodes.append(n)
        ast_seen.add(n["id"])

merged = {
    "nodes": merged_nodes,
    "edges": ast_edges + all_edges,
    "hyperedges": all_hyperedges,
    "input_tokens": total_input,
    "output_tokens": total_output,
}
pathlib.Path(".graphify_extract.json").write_text(json.dumps(merged, indent=2), encoding="utf-8")
print(f"Merged extract: {len(merged_nodes)} nodes, {len(merged['edges'])} edges")
print(f"  ({len(ast_nodes)} AST nodes + {len(all_nodes)} semantic nodes)")
