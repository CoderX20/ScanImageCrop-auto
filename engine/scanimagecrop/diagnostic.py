import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .config import merged
from .imaging import preview
from .ocr.orientation import estimate
from .pipeline import Task
from .task_cache import TaskCache
from .vlm.contract import parse, project
from .vlm.prompts import prompt


def sample():
    page = Image.new("RGB", (1000, 1400), (223, 232, 237))
    draw = ImageDraw.Draw(page)
    draw.rectangle((100, 140, 899, 1259), fill="#ffda94")
    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 35)
    draw.text((160, 220), "Annual Report", fill="black", font=font)
    for y in range(350, 1080, 60):
        draw.text((160, y), "This is a printed document for review.", fill="black", font=font)
    draw.text((460, 1160), "Page 1", fill="black", font=font)
    return page


def diagnose(models, db, part, emit):
    if part not in ("vlm", "ocr", "all"):
        raise ValueError(part)
    db.execute("SELECT task_id FROM crop_stage_v21 LIMIT 1")
    image = sample()
    report = {"models": models.identity, "part": part, "checks": {}}
    checks = report["checks"]
    cfg = merged(
        models.cfg,
        {"vlm.stage2.enabled": True, "geometry.enable_direction": True, "geometry.enable_deskew": True},
    )
    if part == "all":
        from .pipeline import Models

        target = models if cfg == models.cfg else Models(models.root, cfg)
        if target is not models:
            models.close()
        try:
            target.load()
            with tempfile.TemporaryDirectory(dir=models.root / "cache") as folder:
                src = Path(folder) / "test.png"
                image.save(src)
                r = Task(db, target, {"input": src, "output": src.parent / "out" / src.name}, emit).run()
                checks["combined"] = r
                report["models"] = target.identity
                if (
                    not r["output_committed"]
                    or r["needs_review"]
                    or r["cleanup_status"] != "CLEANED"
                    or r["stage2_action"] != "KEEP"
                    or r["rotation_clockwise"] != 0
                ):
                    raise RuntimeError(
                        f"串联自检失败 {r['stage2_action']} {r['review_reasons']} {r.get('reason_detail')} {r['cleanup_status']}"
                    )
        finally:
            if target is not models:
                target.close()
        return report

    models.load(part)

    def stage(name, **data):
        emit("log", {"stage": name, "data": data})

    with TaskCache(models.root) as cache:
        cache.save("stage1_input.png", image)
        if part == "ocr":
            votes = estimate(
                models.ocr, image.crop((100, 140, 900, 1260)), cfg, np.eye(3), lambda *a: None, stage
            )
            checks["ocr"] = votes
            if votes["reason_code"] or votes["rotation_clockwise"] != 0:
                raise RuntimeError("OCR 自检失败 " + str(votes["reason_code"]))
        else:
            box = (0, 0, *image.size)
            for n, name in enumerate(("overall", "adjacent"), 1):
                stage(name, check="doctor")
                try:
                    small = preview(image.crop(box), cfg["vlm"]["max_side"])
                    answer = models.vlm.infer(small, prompt(cfg["vlm"], f"stage{n}"))["choices"][0]
                    obj, _ = parse(answer["message"]["content"], n)
                    if answer["finish_reason"] != "stop" or obj["action"] != (
                        "CROP" if n == 1 else "KEEP"
                    ):
                        raise ValueError(obj["action"])
                    if n == 1:
                        box = project(box, obj["bbox"])
                    checks[name] = {"action": obj["action"], "box": box}
                except Exception as e:
                    raise RuntimeError(f"{name} 自检失败 {e}") from e
    if cache.status != "CLEANED":
        raise RuntimeError(cache.status)
    return report
