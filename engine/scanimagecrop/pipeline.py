import logging
import time
import uuid
from contextlib import nullcontext
from pathlib import Path

import numpy as np

from .config import merged, validate
from .db import exclusive, js, now
from .geometry import apply, translate
from .imaging import check_paths, commit, decode, preview
from .ocr.orientation import estimate
from .task_cache import TaskCache
from .vlm.backend import Server, digest
from .vlm.contract import SIDES, ContractError, Decision, expand_changed, parse, project
from .vlm.prompts import hashes, prompt


class Cancelled(Exception):
    pass


def elapsed(start):
    return round((time.monotonic() - start) * 1000)


class Models:
    def __init__(self, root, cfg):
        self.root = root
        self.cfg = validate(cfg)
        self.vlm = self.ocr = None
        self.identity = {}

    def load(self, part="all"):
        g = self.cfg["geometry"]
        need_ocr = part == "ocr" or (part == "all" and (g["enable_direction"] or g["enable_deskew"]))
        need_vlm = part == "vlm" or part == "all"
        if need_ocr and self.ocr is None:
            from .ocr.paddle_backend import Paddle

            try:
                self.ocr = Paddle(self.root, self.cfg)
            except Exception as exc:
                raise RuntimeError(f"OCR 加载失败 {exc}") from exc
            self.identity["ocr"] = self.ocr.identity
        if need_vlm and (self.vlm is None or self.vlm.proc.poll() is not None):
            try:
                self.vlm = Server(self.root, self.cfg).__enter__()
            except FileNotFoundError:
                raise
            except Exception as exc:
                raise RuntimeError(f"VLM 加载失败 {exc}") from exc
            self.identity["vlm"] = self.vlm.identity
        return self

    def close(self):
        if self.vlm:
            self.vlm.close()
        self.vlm = self.ocr = None
        self.identity = {}


class Task:
    def __init__(self, db, models, req, emit=lambda *a: None, cancel=lambda: False):
        self.db, self.models, self.req, self.emit, self.cancel = db, models, req, emit, cancel
        self.src, self.dst = [Path(req[k]).absolute() for k in ("input", "output")]
        self.manual = req.get("action") in ("manual_save", "copy_original")
        self.cfg = merged(models.cfg, {"batch.existing_output": "overwrite"} if self.manual else {})
        self.g = self.cfg["geometry"]
        self.id = req.get("task_id") or uuid.uuid4().hex
        self.result = {
            "task_id": self.id,
            "B1": None,
            "B": None,
            "E": None,
            "stage2_action": "SKIPPED",
            "stages": {},
            "needs_review": False,
            "review_reasons": [],
            "cleanup_status": "SKIPPED",
            "status": "processing",
            "reason_code": None,
            "output_action": None,
            "output_committed": False,
            "box_px": None,
            "bbox_2d": None,
            "rotation_clockwise": None,
            "deskew_cw": None,
            "counts": None,
            "direction_ratio": None,
            "review_pending": False,
            "config": self.cfg,
            "output": str(self.dst),
            "input": str(self.src),
            "batch_id": req.get("batch_id"),
            "ocr_executed": False,
        }
        self.rendered = self.swaps = None
        self.started = time.monotonic()

    def write(self, sql, *params):
        with self.db:
            self.db.execute(sql, params)

    def check(self):
        if self.cancel():
            raise Cancelled()
        if not self.manual and elapsed(self.started) > self.cfg["batch"]["timeout_sec"] * 3000:
            raise TimeoutError("TASK_TIMEOUT")

    def stage(self, name, **data):
        if name != "cleanup":
            self.check()
        self.result["stage"] = name
        info = {
            "stage": name,
            "task_id": self.id,
            "file": self.src.name,
            "level": "INFO",
            "elapsed_ms": elapsed(self.started),
            "data": data,
        }
        self.emit(
            "progress" if name in ("overall", "adjacent", "ocr", "render", "cleanup") else "log", info
        )
        self.write(
            "INSERT INTO task_event(task_id,time_utc,level,stage,message,data_json) VALUES(?,?,?,?,?,?)",
            self.id,
            now(),
            "INFO",
            name,
            self.src.name,
            js(data),
        )

    def record(self, name, raw, normalized):
        self.write(
            "INSERT INTO ocr_result(task_id,stage,raw_json,normalized_json,created_at) VALUES(?,?,?,?,?)",
            self.id,
            name,
            js(raw),
            js(normalized),
            now(),
        )

    def review(self, reason):
        self.result["needs_review"] = True
        if reason not in self.result["review_reasons"]:
            self.result["review_reasons"].append(reason)

    def locate(self, n, source, parent):
        r = self.result
        key = f"stage{n}"
        v = self.cfg["vlm"]
        with self.cache.read(source) as im:
            small = preview(im, v["max_side"])
        self.stage("overall" if n == 1 else "adjacent", size=small.size)
        start = time.monotonic()
        info = {"state": "FAILED", "effective_action": "STOP", "input_size": small.size}
        r["stages"][key] = info
        self.write(
            """UPDATE crop_stage_v21 SET state='RUNNING',effective_action='STOP',
                   input_width=?,input_height=?,reason_code=NULL WHERE task_id=? AND stage=?""",
            *small.size,
            self.id,
            n,
        )
        try:
            try:
                response = self.models.vlm.infer(small, prompt(v, key))
            except (RuntimeError, TimeoutError, ConnectionError) as exc:
                self.check()
                server = self.models.vlm
                if isinstance(server, Server):
                    if server.proc.poll() is not None:
                        raise RuntimeError("VLM 进程已退出") from exc
                    try:
                        server.request("/health")
                    except Exception as health:
                        server.close()
                        raise RuntimeError("VLM 服务不可恢复") from health
                code = "TIMEOUT" if isinstance(exc, TimeoutError) else "INFERENCE_FAILED"
                raise ContractError(code, str(exc) or code) from exc
            try:
                choice = response["choices"][0]
                raw = choice["message"]["content"]
                if not isinstance(raw, str):
                    raise TypeError("content")
            except (TypeError, KeyError, IndexError) as exc:
                raise ContractError("INVALID_RESPONSE", "缺少模型响应文本") from exc
            self.write(
                "UPDATE crop_stage_v21 SET raw_response=? WHERE task_id=? AND stage=?", raw, self.id, n
            )
            self.check()
            if choice.get("finish_reason") != "stop":
                raise ContractError("INCOMPLETE", "生成未正常结束")
            obj, sides = parse(raw, n)
            action = obj["action"]
            info.update(model_action=action, adjacent_side=obj.get("adjacent_side"), bbox=obj["bbox"])
            if action == "REVIEW":
                raise ContractError("REVIEW", "模型请求人工复核")
            box = project(parent, obj["bbox"]) if action == "CROP" else parent
            info.update(state="OK", effective_action=action, original_bbox=box)
            return box, sides
        except ContractError as exc:
            self.check()
            reason = f"S{n}_{exc.code}"
            self.review(reason)
            info.update(
                reason_code=reason,
                detail=str(exc),
                effective_action="FALLBACK_B1" if n == 2 else "COPY_ORIGINAL",
            )
            r["reason_detail"] = str(exc)
            if n == 1:
                r["reason_code"] = reason
                return None, ()
            return parent, ()
        except Cancelled:
            info.update(state="CANCELLED", reason_code="CANCELLED")
            raise
        except Exception as exc:
            info.update(reason_code=f"S{n}_FATAL", detail=str(exc))
            raise
        finally:
            ms = elapsed(start)
            info["elapsed_ms"] = ms
            r[key + "_ms"] = ms
            r["vlm_ms"] = r.get("vlm_ms", 0) + ms
            if n == 2:
                r["stage2_action"] = info["effective_action"]
                r["adjacent_side"] = info.get("adjacent_side")
            self.write(
                """UPDATE crop_stage_v21 SET state=?,model_action=?,effective_action=?,adjacent_side=?,
                       normalized_bbox_json=?,original_bbox_json=?,reason_code=?,detail=?,elapsed_ms=?
                       WHERE task_id=? AND stage=?""",
                info["state"],
                info.get("model_action"),
                info["effective_action"],
                info.get("adjacent_side"),
                js(info.get("bbox")),
                js(info.get("original_bbox")),
                info.get("reason_code"),
                info.get("detail"),
                ms,
                self.id,
                n,
            )

    def save_plan(self, plan, transform):
        self.write(
            """INSERT OR REPLACE INTO crop_result(task_id,metrics_json,polygon_json,transform_json,accepted)
                      VALUES(?,?,?,?,?)""",
            self.id,
            js(plan["metrics"]),
            js(plan.get("polygon")),
            js(transform),
            not plan["reason_code"],
        )

    def automatic(self):
        r, cfg = self.result, self.cfg
        rgb = cfg["render"]["fill_rgb"]
        v = cfg["vlm"]
        self.cache.save("stage1_input.png", preview(self.image, v["max_side"]))
        initial, _ = self.locate(1, "stage1_input.png", (0, 0, *self.image.size))
        if initial is None:
            reason = r["reason_code"]
            return ("error" if reason in ("S1_TIMEOUT", "S1_INFERENCE_FAILED") else "rejected"), reason
        self.check()
        r.update(B1=initial, B=initial, E=initial)
        source = "stage1_crop.png"
        self.cache.save(source, self.image.crop(initial).convert("RGB"))
        box = final = initial
        if v["stage2"]["enabled"]:
            box, sides = self.locate(2, source, initial)
            final = expand_changed(initial, box, sides, v["stage2"]["padding_percent"])
            lost = [side for i, side in enumerate(SIDES) if side in sides and final[i] == initial[i]]
            if lost:
                self.review("S2_PADDING_CANCELLED")
                detail = "外扩或像素取整抵消裁剪 " + ", ".join(lost)
                r["reason_detail"] = detail
                r["stages"]["stage2"].update(reason_code="S2_PADDING_CANCELLED", detail=detail)
                self.write(
                    "UPDATE crop_stage_v21 SET reason_code=?,detail=? WHERE task_id=? AND stage=2",
                    "S2_PADDING_CANCELLED",
                    detail,
                    self.id,
                )
            if box != initial:
                source = "stage2_crop.png"
                self.cache.save(source, self.image.crop(box).convert("RGB"))
        r.update(
            B=box,
            E=final,
            box_px=box,
            render_box=final,
            bbox_2d=r["stages"]["stage1"]["bbox"],
            deskew_cw=0,
        )
        plan = {"metrics": {"stages": r["stages"]}, "ops": [{"crop": final}], "reason_code": None}
        inv = translate(*box[:2])
        transform = {
            "B1": initial,
            "B": box,
            "E": final,
            "fill": rgb,
            "deskew_cw": 0,
            "ocr_to_original": inv,
        }
        self.save_plan(plan, transform)
        self.stage(
            "crop", B1=initial, B=box, E=final, action=r["stage2_action"], reasons=r["review_reasons"]
        )
        if not self.editable:
            return "rejected", "UNSUPPORTED_PIXEL_FORMAT"
        limit = self.g["max_decoded_pixels"]
        if self.g["enable_direction"] or self.g["enable_deskew"]:
            self.stage("ocr", box=box)
            r["ocr_executed"] = True
            start = time.monotonic()
            with self.cache.read(source) as page:
                evidence = estimate(self.models.ocr, page, cfg, inv, self.record, self.stage)
            r["ocr_ms"] = elapsed(start)
            r.update(evidence)
            if self.g["enable_direction"]:
                self.write(
                    """INSERT INTO rotation_result(task_id,counts_json,valid_count,eligible_count,dominant_deg,
                           ratio,threshold,correction_cw,accepted) VALUES(?,?,?,?,?,?,?,?,?)""",
                    self.id,
                    js(r["counts"]),
                    r["valid_count"],
                    r["eligible_count"],
                    r["dominant_deg"],
                    r["direction_ratio"],
                    cfg["ocr"]["direction_ratio"],
                    r["rotation_clockwise"],
                    r["rotation_clockwise"] is not None,
                )
            transform["deskew_cw"] = r["deskew_cw"]
            plan["metrics"]["skew"] = r.get("skew")
            self.save_plan(plan, transform)
            if evidence["reason_code"]:
                return "rejected", evidence["reason_code"]
        angle = r["rotation_clockwise"] or 0
        if not angle and not r["deskew_cw"] and r["render_box"] == (0, 0, *self.image.size):
            transform.update(matrix=np.eye(3), operations=[])
            self.save_plan(plan, transform)
            return "unchanged", None
        ops = plan["ops"] + [{"rotate": r["deskew_cw"]}] + [{"rotate": angle}]
        self.stage("render", operations=ops)
        start = time.monotonic()
        self.rendered, m, self.swaps = apply(self.image, ops, rgb, limit)
        r["render_ms"] = elapsed(start)
        transform.update(matrix=m, operations=ops)
        r["output_size"] = self.rendered.size
        self.save_plan(plan, transform)
        return "edited", None

    def edit(self):
        req = self.req
        ops = req.get("operations", [])
        if req["action"] == "copy_original":
            status = "manual_original"
        else:
            if req.get("base") == "output":
                self.image, self.editable, _ = decode(self.dst, self.g["max_decoded_pixels"])
            if not self.editable or not ops:
                raise ValueError("格式不支持无损保留通道或没有编辑操作")
            self.rendered, _, self.swaps = apply(
                self.image, ops, self.cfg["render"]["fill_rgb"], self.g["max_decoded_pixels"]
            )
            status = "manual_edited"
        self.write(
            "INSERT INTO manual_edit(task_id,action,operations_json,created_at) VALUES(?,?,?,?)",
            self.id,
            status,
            js({"base": req.get("base", "input"), "operations": ops}),
            now(),
        )
        return status, None

    def reserved(self, tmp):
        # Persist the Windows file identity before encoding, for a hard stop during a write.
        stat = tmp.stat()
        snapshot = dict(self.result, reserved_file=[stat.st_dev, stat.st_ino, stat.st_ctime_ns])
        self.write(
            "UPDATE image_task SET temp_path=?,result_json=? WHERE id=?", str(tmp), js(snapshot), self.id
        )

    def prepared(self, tmp, expected):
        r = self.result
        self.write(
            """UPDATE image_task SET temp_path=?,expected_sha256=?,status='prepared',
                   planned_status=?,reason_code=?,output_action=?,result_json=? WHERE id=?""",
            str(tmp),
            expected,
            r["status"],
            r["reason_code"],
            r["output_action"],
            js(r),
            self.id,
        )

    def output(self):
        r = self.result
        r["output_action"] = "render" if r["status"] in ("edited", "manual_edited") else "copy_original"
        start = time.monotonic()

        def check():
            self.check()
            if (
                self.manual
                and "output_sha256" in self.req
                and self.req["output_sha256"] != (digest(self.dst) if self.dst.exists() else None)
            ):
                raise ValueError("结果文件已变化")

        r["output_sha256"] = commit(
            self.src,
            self.dst,
            r["input_sha256"],
            self.image,
            Decision(r["status"]),
            self.cfg,
            self.prepared,
            self.rendered,
            self.swaps,
            check,
            self.reserved,
        )
        r.update(
            output_committed=True,
            encode_ms=elapsed(start),
            review_pending=r["status"] in ("edited", "unchanged"),
        )

    def run(self):
        with exclusive(self.models.root):
            return self.locked()

    def locked(self):
        r = self.result
        check_paths(self.src, self.dst)
        r["input_sha256"] = digest(self.src)
        if self.manual and self.req.get("parent_task_id"):
            parent = self.db.execute(
                "SELECT * FROM image_task WHERE id=?", (self.req["parent_task_id"],)
            ).fetchone()
            if (
                not parent
                or Path(parent["input_path"]) != self.src
                or Path(parent["output_path"]) != self.dst
            ):
                raise ValueError("历史记录与当前文件不一致")
            r["batch_id"] = parent["batch_id"]
        self.write(
            """INSERT INTO image_task(id,batch_id,parent_task_id,input_path,output_path,input_sha256,
                   config_json,model_identity_json,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            self.id,
            r["batch_id"],
            self.req.get("parent_task_id"),
            str(self.src),
            str(self.dst),
            r["input_sha256"],
            js(self.cfg),
            js({} if self.manual else self.models.identity),
            "processing",
            now(),
        )
        self.cache = TaskCache(self.models.root)
        if not self.manual:
            prompt_hashes = hashes(self.cfg["vlm"])
            for n in (1, 2):
                key = f"stage{n}"
                self.write(
                    """INSERT INTO crop_stage_v21(task_id,stage,state,effective_action,prompt_id,prompt_hash,elapsed_ms)
                           VALUES(?,?,'SKIPPED','SKIPPED',?,?,0)""",
                    self.id,
                    n,
                    self.cfg["vlm"][key]["prompt_id"],
                    prompt_hashes[key],
                )
        try:
            if self.dst.exists() and self.cfg["batch"]["existing_output"] == "skip":
                r.update(status="skipped", reason_code="OUTPUT_EXISTS")
            else:
                self.check()
                if not self.manual:
                    self.models.load()
                    self.write(
                        "UPDATE image_task SET model_identity_json=? WHERE id=?",
                        js(self.models.identity),
                        self.id,
                    )
                with nullcontext() if self.manual else self.cache:
                    self.stage("decode")
                    if (
                        self.manual
                        and self.req.get("input_sha256", r["input_sha256"]) != r["input_sha256"]
                    ):
                        raise ValueError("原图已变化")
                    self.image, self.editable, r["sizes"] = decode(
                        self.src, self.g["max_decoded_pixels"]
                    )
                    r["status"], r["reason_code"] = self.edit() if self.manual else self.automatic()
                    if r["status"] == "rejected":
                        self.review(r["reason_code"])
                    self.stage("commit", status=r["status"], reason=r["reason_code"])
                    self.output()
        except Cancelled:
            r.update(status="cancelled", reason_code="CANCELLED")
        except Exception as e:
            logging.getLogger(__name__).exception("task %s", self.id)
            failed = next(
                (
                    stage["reason_code"]
                    for stage in r["stages"].values()
                    if stage.get("effective_action") == "STOP" and stage.get("reason_code")
                ),
                None,
            )
            code = failed or ("OUTPUT_FAILED" if r.get("stage") == "commit" else "PROCESS_FAILED")
            r.update(status="error", reason_code=code, reason_detail=str(e))
            self.review(code)
        if not self.manual:
            for n in (1, 2):
                key = f"stage{n}"
                if key not in r["stages"]:
                    reason = (
                        "DISABLED"
                        if n == 2 and not self.cfg["vlm"]["stage2"]["enabled"]
                        else r["reason_code"] or "NOT_RUN"
                    )
                    r["stages"][key] = {
                        "state": "SKIPPED",
                        "effective_action": "SKIPPED",
                        "reason_code": reason,
                        "elapsed_ms": 0,
                    }
                    self.write(
                        "UPDATE crop_stage_v21 SET reason_code=? WHERE task_id=? AND stage=?",
                        reason,
                        self.id,
                        n,
                    )
            r["cleanup_status"] = self.cache.status
            r["cleanup_ms"] = self.cache.cleanup_ms
            if self.cache.status == "CACHE_CLEANUP_PENDING":
                r["cache_id"] = self.cache.path.name
            self.stage("cleanup", status=self.cache.status, elapsed_ms=r.get("cleanup_ms", 0))
        r["elapsed_ms"] = elapsed(self.started)
        if r["status"] in ("error", "rejected", "cancelled"):
            self.emit(
                "log",
                {
                    "task_id": self.id,
                    "file": self.src.name,
                    "stage": "finish",
                    "level": "ERROR" if r["status"] == "error" else "WARN",
                    "data": {"reason": r["reason_code"], "detail": r.get("reason_detail")},
                    "elapsed_ms": r["elapsed_ms"],
                },
            )
        self.write(
            """UPDATE image_task SET status=?,reason_code=?,reason_detail=?,output_action=?,output_committed=?,
                   output_sha256=?,ended_at=?,elapsed_ms=?,result_json=? WHERE id=?""",
            r["status"],
            r["reason_code"],
            r.get("reason_detail"),
            r["output_action"],
            r["output_committed"],
            r.get("output_sha256"),
            now(),
            r["elapsed_ms"],
            js(r),
            self.id,
        )
        return r
