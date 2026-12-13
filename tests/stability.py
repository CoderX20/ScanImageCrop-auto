"""Repeat the actual pipeline and isolate adjacent-page decisions on historical B1 frames."""

import argparse
import itertools
import json
from collections import Counter
from pathlib import Path

from scanimagecrop.config import DEFAULT, merged
from scanimagecrop.db import database, js
from scanimagecrop.imaging import decode, preview
from scanimagecrop.pipeline import Models, Task
from scanimagecrop.vlm.backend import digest
from scanimagecrop.vlm.contract import expand_changed, parse, project
from scanimagecrop.vlm.prompts import hashes, prompt


def summarize(rows):
    result = {}
    for name in ("B1", "E"):
        frames = [r[name] for r in rows if r[name] is not None]
        result[name + "_range_px"] = [max(edge) - min(edge) for edge in zip(*frames)]
    for name in ("stage2_action", "needs_review"):
        values = [r[name] for r in rows]
        result[name] = Counter(map(str, values))
        result[name + "_changes"] = sum(a != b for a, b in itertools.pairwise(values))
    return result


def fixed(model, src, box):
    v = model.cfg["vlm"]
    im = decode(src, model.cfg["geometry"]["max_decoded_pixels"])[0]
    small = preview(im.crop(box), v["max_side"])
    choice = model.vlm.infer(small, prompt(v, "stage2"))["choices"][0]
    raw = choice["message"]["content"]
    result = {
        "B1": box,
        "B": box,
        "E": box,
        "stage2_action": "FALLBACK_B1",
        "needs_review": True,
        "raw": raw,
    }
    try:
        if choice["finish_reason"] != "stop":
            raise ValueError("INCOMPLETE")
        obj, sides = parse(raw, 2)
        if obj["action"] == "KEEP":
            result.update(stage2_action="KEEP", needs_review=False)
        if obj["action"] == "CROP":
            core = project(box, obj["bbox"])
            final = expand_changed(box, core, sides, v["stage2"]["padding_percent"])
            result.update(
                stage2_action="CROP",
                B=core,
                E=final,
                needs_review=any(a != b and c == a for a, b, c in zip(box, core, final)),
            )
    except ValueError as exc:
        result["error"] = str(exc)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument(
        "baseline", type=Path, help="historical JSONL containing the reference initial frames"
    )
    parser.add_argument("--repeat", type=int, default=20)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    ref = {}
    for line in args.baseline.read_text("utf8").splitlines():
        row = json.loads(line)
        src = Path(row["input"])
        if src.parent == root / "fixtures/南江报告" and src.name in ("Z01_0029.jpg", "Z01_0079.jpg"):
            assert digest(src) == row["input_sha256"]
            ref[src] = row["render_box"]
    if len(ref) != 2:
        raise ValueError("未找到匹配的原图与历史框")
    out = args.run.resolve()
    out.mkdir(parents=True)
    db = database(out)
    models = Models(root, merged(DEFAULT, {"batch.existing_output": "overwrite"}))
    try:
        models.load()
        summary = {"model": models.identity, "prompt_hashes": hashes(models.cfg["vlm"])}
        with (out / "runs.jsonl").open("x", encoding="utf8") as f:
            for src, box in ref.items():
                group = summary[src.name] = {}
                for kind in ("fixed", "full"):
                    rows = []
                    for _ in range(args.repeat):
                        r = (
                            fixed(models, src, box)
                            if kind == "fixed"
                            else Task(
                                db, models, {"input": src, "output": out / "output" / src.name}
                            ).run()
                        )
                        if kind == "full" and (
                            not r["output_committed"] or r["cleanup_status"] != "CLEANED"
                        ):
                            raise RuntimeError(r.get("reason_detail"))
                        print(js({"file": src.name, "kind": kind, "result": r}), file=f, flush=True)
                        rows.append(r)
                    group[kind] = summarize(rows)
                    print(src.name, kind, group[kind], flush=True)
                    (out / "summary.json").write_text(js(summary), "utf8")
    finally:
        db.close()
        models.close()


if __name__ == "__main__":
    main()
