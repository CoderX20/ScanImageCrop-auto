import json
import math
import os
import tempfile
from copy import deepcopy
from pathlib import Path

from .vlm.contract import unique

DEFAULT = json.loads(Path(__file__).with_name("defaults.json").read_text("utf8"))


def merged(data, overrides=None):
    cfg = deepcopy(DEFAULT)

    def update(target, values, prefix=""):
        for key, value in values.items():
            if key not in target:
                raise ValueError(
                    f"{prefix}{key} 已废弃或未知，请使用 vlm.stage2.enabled / vlm.stage2.padding_percent 或 render.fill_rgb"
                )
            if isinstance(target[key], dict):
                if not isinstance(value, dict):
                    raise TypeError(prefix + key)
                update(target[key], value, prefix + key + ".")
            else:
                target[key] = value

    update(cfg, data)
    for path, value in (overrides or {}).items():
        for name in reversed(path.split(".")):
            value = {name: value}
        update(cfg, value)
    return cfg


def validate(c):
    def require(ok, name):
        if not ok:
            raise ValueError("配置无效 " + name)

    require(type(c["schema_version"]) is int and c["schema_version"] == 4, "schema_version")
    for k, group in DEFAULT.items():
        if not isinstance(group, dict):
            continue
        for field, default in group.items():
            value = c[k][field]
            if default is None:
                require(value is None or isinstance(value, str), field)
            elif type(default) in (int, float):
                integer = type(default) is int
                require(
                    type(value) in ((int,) if integer else (int, float)) and math.isfinite(value), field
                )
                require(
                    value >= 0
                    if field == "min_deskew_deg" or field.startswith("min_") and not integer
                    else value > 0,
                    field,
                )
            else:
                require(type(value) is type(default), field)
    v, o, g = c["vlm"], c["ocr"], c["geometry"]
    require(v["do_sample"] is False, "do_sample")
    for key in ("stage1", "stage2"):
        stage = v[key]
        require(stage["prompt_id"] == DEFAULT["vlm"][key]["prompt_id"], key)
        custom = stage["custom_prompt"]
        require(custom is None or isinstance(custom, str) and custom.strip(), key + ".custom_prompt")
    require(type(v["stage2"]["enabled"]) is bool, "stage2.enabled")
    pct = v["stage2"]["padding_percent"]
    require(type(pct) is int and 0 <= pct <= 5, "stage2.padding_percent")
    require(0.5 < o["direction_ratio"] <= 1, "direction_ratio")
    for key, value in o.items():
        if key.endswith(("score", "fraction", "ratio")) and key != "min_aspect_ratio":
            require(0 <= value <= 1, key)
    require(o["min_aspect_ratio"] >= 1, "min_aspect_ratio")
    require(0 <= g["min_deskew_deg"] < g["max_deskew_deg"] <= o["max_axis_deviation_deg"] < 45, "deskew")
    rgb = c["render"]["fill_rgb"]
    require(len(rgb) == 3 and all(type(i) is int and 0 <= i <= 255 for i in rgb), "fill_rgb")
    require(g["jpeg_quality"] <= 100, "jpeg_quality")
    require(c["history"]["max_steps"] == 10, "history")
    require(c["batch"]["existing_output"] in ("skip", "overwrite"), "existing_output")
    return c


def save(path, cfg):
    validate(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        with tmp.open("wb") as f:
            f.write(json.dumps(cfg, ensure_ascii=False, indent=2, allow_nan=False).encode())
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def migrate(path, persist=True, notify=None):
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    version = data.get("schema_version", 1)
    if type(version) is not int or version not in (1, 2, 3, 4):
        raise ValueError("不支持的配置版本")
    if version == 4:
        return validate(merged(data))
    old = data.pop("mode", "classic" if version == 1 else "hybrid")
    bg = data.pop("background", {})
    if "rgb" in bg:
        data["render"] = {"fill_rgb": bg["rgb"]}
    g = data.get("geometry", {})
    dropped = {k: v for k, v in g.items() if "padding" in k}
    for group in ("vlm", "geometry"):
        data[group] = {
            k: v
            for k, v in data.get(group, {}).items()
            if k in DEFAULT[group] and k not in ("stage1", "stage2")
        }
    data["schema_version"] = 4
    result = validate(merged(data))
    if persist:
        backup = path.with_suffix(f".v{version}.bak")
        if not backup.exists():
            with backup.open("xb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
        if backup.read_bytes() != raw or path.read_bytes() != raw:
            raise ValueError("备份冲突")
        save(path, result)
    if notify:
        notify(
            f"已从 v{version} {old} 切换至本地 VLM，默认启用二裁。旧外扩已废弃 {dropped}。请验证模型设置。"
        )
    return result


def settings(args):
    path = args.config or args.app_root / "config/settings.json"
    cfg = (
        migrate(path, not args.config, args.notices.append)
        if args.config or path.exists()
        else deepcopy(DEFAULT)
    )
    overrides = {}
    for item in args.set:
        key, value = item.split("=", 1)
        if key.split(".")[0] in ("mode", "background") or key in (
            "vlm.prompt_id",
            "geometry.padding_px",
            "geometry.hybrid_padding_px",
        ):
            raise ValueError(
                f"{key} 已废弃，请改用 --no-stage2、--stage2-padding-percent 或 render.fill_rgb"
            )
        overrides[key] = json.loads(value, object_pairs_hook=unique)
    for k, target in {
        "stage2_padding_percent": "vlm.stage2.padding_percent",
        "model_dir": "vlm.model_dir",
        "vlm_device": "vlm.device",
        "device": "ocr.device",
        "direction_threshold": "ocr.direction_ratio",
        "existing_output": "batch.existing_output",
        "det_model_dir": "ocr.det_model_dir",
        "line_ori_model_dir": "ocr.line_ori_model_dir",
        "doc_ori_model_dir": "ocr.doc_ori_model_dir",
    }.items():
        if getattr(args, k) is not None:
            overrides[target] = getattr(args, k)
    if args.no_stage2:
        overrides["vlm.stage2.enabled"] = False
    for flag in ("direction", "deskew"):
        if getattr(args, "no_" + flag):
            overrides["geometry.enable_" + flag] = False
    return validate(merged(cfg, overrides))
