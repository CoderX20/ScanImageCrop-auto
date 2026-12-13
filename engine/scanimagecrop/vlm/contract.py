import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Decision:
    status: str
    reason_code: str | None = None
    bbox_2d: list | None = None
    box_px: tuple | None = None
    rotation_clockwise: int | None = None


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key")
    return obj


def original_box(box, w, h):
    if type(box) is not list or len(box) != 4 or any(type(x) is not int for x in box):
        raise ValueError("INVALID_BOX")
    l, t, r, b = box
    if not (0 <= l < r <= 1000 and 0 <= t < b <= 1000):
        raise ValueError("INVALID_BOX")
    return l * w // 1000, t * h // 1000, (r * w + 999) // 1000, (b * h + 999) // 1000


SIDES = ("left", "top", "right", "bottom")


def project(parent, box):
    x, y, r, b = parent
    l, t, u, v = original_box(list(box), r - x, b - y)
    return x + l, y + t, x + u, y + v


def expand_changed(parent, core, sides, pct=1):
    x, y, r, b = parent
    l, t, u, v = core
    dx, dy = ((u - l) * pct + 99) // 100, ((v - t) * pct + 99) // 100
    return (
        max(x, l - dx) if "left" in sides else l,
        max(y, t - dy) if "top" in sides else t,
        min(r, u + dx) if "right" in sides else u,
        min(b, v + dy) if "bottom" in sides else v,
    )


class ContractError(ValueError):
    def __init__(self, code, detail):
        self.code = code
        super().__init__(detail)


def parse(raw, stage):
    try:
        obj = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError) as exc:
        raise ContractError("INVALID_JSON", str(exc)) from exc
    fields = {"action", "bbox"}
    if stage == 2:
        fields.add("adjacent_side")
    if type(obj) is not dict or set(obj) != fields:
        raise ContractError("INVALID_FIELDS", "应仅包含 " + ", ".join(sorted(fields)))
    action, box, side = obj["action"], obj["bbox"], obj.get("adjacent_side")
    if action == "REVIEW" or (stage == 2 and action == "KEEP"):
        expected = None if stage == 1 else ("none" if action == "KEEP" else "unknown")
        if box is not None or side != expected:
            raise ContractError("INVALID_RESPONSE", f"{action} 要求空框，方向 {expected}")
        return obj, ()
    if action != "CROP":
        raise ContractError("INVALID_ACTION", "此阶段不支持该动作")
    try:
        original_box(box, 1000, 1000)
    except ValueError as exc:
        raise ContractError("INVALID_BBOX", "需要四个 0 至 1000 的整数，左小于右、上小于下") from exc
    sides = tuple(k for k, a, b in zip(SIDES, box, (0, 0, 1000, 1000)) if a != b)
    if stage == 2 and (not sides or side != (sides[0] if len(sides) == 1 else "multiple")):
        raise ContractError(
            "SIDE_MISMATCH", f"声明 {str(side)[:40]}，实际改变 {', '.join(sides) or '无'}"
        )
    return obj, sides
