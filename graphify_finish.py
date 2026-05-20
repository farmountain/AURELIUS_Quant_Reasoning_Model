import json, pathlib
from datetime import datetime, timezone
from graphify.detect import save_manifest

extract = json.loads(pathlib.Path(".graphify_extract.json").read_text(encoding="utf-8"))
detect  = json.loads(pathlib.Path(".graphify_detect.json").read_text(encoding="utf-8-sig"))
input_tok  = extract.get("input_tokens", 0)
output_tok = extract.get("output_tokens", 0)

# Save manifest for --update support
try:
    save_manifest(detect["files"])
    print("Manifest saved")
except Exception as e:
    print(f"Manifest: {e}")

# Update cumulative cost tracker
cost_path = pathlib.Path("graphify-out/cost.json")
if cost_path.exists():
    cost = json.loads(cost_path.read_text(encoding="utf-8"))
else:
    cost = {"runs": [], "total_input_tokens": 0, "total_output_tokens": 0}

cost["runs"].append({
    "date": datetime.now(timezone.utc).isoformat(),
    "input_tokens": input_tok,
    "output_tokens": output_tok,
    "files": detect.get("total_files", 0),
})
cost["total_input_tokens"]  += input_tok
cost["total_output_tokens"] += output_tok
cost_path.write_text(json.dumps(cost, indent=2), encoding="utf-8")

ti = cost["total_input_tokens"]
to_ = cost["total_output_tokens"]
runs = len(cost["runs"])
print(f"This run  : {input_tok:,} input, {output_tok:,} output tokens")
print(f"All time  : {ti:,} input, {to_:,} output ({runs} runs)")
