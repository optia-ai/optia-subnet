"""Grow the AI Visibility Index: for each industry/market, ask a model for the most common buyer
questions and the brands competing for them, then append to data/index_prompts.jsonl.

  OPENROUTER_API_KEY=... python scripts/expand_index.py --industry "dental clinics" --location MX --language es --n 10

Review the output before using it: candidate brands drive scoring, so wrong brands make miners look worse.
Later step: rank questions by real Google volume (DataForSEO keywords_data) before adding them.
"""
import argparse
import json
import os
import sys

import httpx

ap = argparse.ArgumentParser()
ap.add_argument("--industry", required=True)
ap.add_argument("--location", default="US")
ap.add_argument("--language", default="en")
ap.add_argument("--n", type=int, default=10)
ap.add_argument("--model", default="anthropic/claude-haiku-5.5")
ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "data", "index_prompts.jsonl"))
a = ap.parse_args()

prompt = f"""List the {a.n} most common questions buyers type into AI assistants when choosing {a.industry}
in country {a.location}, written in language '{a.language}' exactly as a real person would type them.
Prefer common, generic phrasings ("best X for Y", "X vs Y", "alternatives to X") over narrow niche ones.
For each question give 4 to 7 real brands that actually compete for it in that market, with their main domain.
Return JSON only: {{"rows": [{{"prompt": str, "candidates": [{{"name": str, "domain": str, "aliases": [str]}}]}}]}}"""
r = httpx.post("https://openrouter.ai/api/v1/chat/completions", timeout=120,
               headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
               json={"model": a.model, "response_format": {"type": "json_object"},
                     "messages": [{"role": "user", "content": prompt}]})
r.raise_for_status()
rows = json.loads(r.json()["choices"][0]["message"]["content"])["rows"]
with open(a.out, "a") as f:
    for row in rows:
        f.write(json.dumps({"industry": a.industry, "prompt": row["prompt"], "location": a.location,
                            "language": a.language, "candidates": row["candidates"]}, ensure_ascii=False) + "\n")
print(f"added {len(rows)} rows to {a.out}", file=sys.stderr)
