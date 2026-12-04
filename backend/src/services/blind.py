"""成组盲测的业务编排：登记、解封、签发与后台计算。"""
from __future__ import annotations

import json
import logging

from src.database import pool
from src.domain import algorithm, blind, contract
from src.domain.contract import Parameters, RULE
from src.errors import Problem
from src.models import audit, blind as blind_model, datasets


logger = logging.getLogger(__name__)
THRESHOLD = RULE["threshold"]


def _load_dataset(conn, dataset_id):
    dataset = datasets.retrieve(conn, dataset_id)
    if dataset is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    return dataset


def create_group(data, actor_id):
    with pool.connection() as conn:
        dataset = _load_dataset(conn, data.dataset_id)
        plans = blind.batch_plan(blind.cycle_codes(dataset["rows"]))
        if not plans:
            raise Problem(422, "not_enough_strokes", "The batch does not contain enough strokes for blind holdout.")
        group = blind_model.create_group(conn, data.dataset_id, data.name, actor_id)
        first = plans[0]
        batch = blind_model.insert_batch(conn, group["id"], first["ordinal"], first["holdout_cycles"])
        audit.record(conn, actor_id, "blind_group.created", group["id"], {
            "dataset_id": str(data.dataset_id), "batch_id": str(batch["id"]),
            "holdout_cycles": first["holdout_cycles"],
        })
        return _group_view(conn, group, actor_id)


def register_window(data, actor_id):
    """加报窗长。封存期一律沿用首批；解封后必须使用未公开过的行程批。"""
    with pool.connection() as conn:
        group = blind_model.lock_group(conn, data.group_id)
        dataset = _load_dataset(conn, group["dataset_id"])
        existing = blind_model.find_registration(conn, group["id"], data.window_samples)
        if existing is not None:
            audit.record(conn, actor_id, "blind_registration.reused", existing["id"], {
                "window_samples": data.window_samples,
            })
            return _registration_view(conn, existing, group)

        if group["state"] == "sealed":
            # 同组各窗长用同一批行程：封存期所有登记挂在第 0 批上。
            batches = blind_model.list_batches(conn, group["id"])
            batch = next(item for item in batches if item["ordinal"] == 0)
        else:
            batch = _fresh_public_batch(conn, group, dataset)

        registration = blind_model.insert_registration(conn, group["id"], batch["id"], data.window_samples)
        if registration is None:
            # 并发下相同窗长先入账者胜出（入账先后）。
            existing = blind_model.find_registration(conn, group["id"], data.window_samples)
            return _registration_view(conn, existing, group)
        audit.record(conn, actor_id, "blind_registration.queued", registration["id"], {
            "group_id": str(group["id"]), "batch_id": str(batch["id"]),
            "window_samples": data.window_samples,
        })
        view = _registration_view(conn, registration, group)
    from src.cache import wake_worker
    wake_worker()
    return view


def _fresh_public_batch(conn, group, dataset):
    """解封后加报：另用未公开过的行程；换批号但行程相同仍算原批。

    行程集合一旦分配即视为已占用——重选同一集合就是同一批，
    新批号不改变其身份，因此与所有既有批次（不论是否已公开）互斥。
    """
    batches = blind_model.list_batches(conn, group["id"])
    consumed_cycles = set()
    for batch in batches:
        consumed_cycles.update(batch["holdout_cycles"])
    plans = blind.batch_plan(blind.cycle_codes(dataset["rows"]))
    available = [plan for plan in plans if not set(plan["holdout_cycles"]) & consumed_cycles]
    if not available:
        raise Problem(409, "no_unpublished_strokes", "Every stroke has already been published; add a new observation batch.")
    plan = available[0]
    identity = blind_model.find_identity_batch(conn, group["id"], plan["holdout_cycles"])
    if identity is not None:
        # 身份由行程集合决定：同集合即原批，换批号也不产生新批。
        raise Problem(409, "stroke_batch_reused", "That stroke set is already in use; a new label keeps it the same batch.")
    ordinal = max(batch["ordinal"] for batch in batches) + 1
    # 组已解封，新批的成绩随组公开，故直接标记为已公开。
    created = blind_model.insert_batch(conn, group["id"], ordinal, plan["holdout_cycles"], published=True)
    audit.record(conn, group["created_by"], "stroke_batch.added", created["id"], {
        "group_id": str(group["id"]), "ordinal": ordinal,
        "holdout_cycles": plan["holdout_cycles"],
    })
    return created


def unseal(group_id, actor_id):
    """首份成绩公开：组解封，该批行程转为已公开；已登记窗长仍沿用原批。"""
    with pool.connection() as conn:
        group = blind_model.lock_group(conn, group_id)
        if group["state"] == "unsealed":
            return _group_view(conn, group, actor_id)
        registrations = blind_model.list_registrations(conn, group["id"])
        succeeded = [item for item in registrations if item["state"] == "succeeded"]
        if not succeeded:
            raise Problem(409, "blind_group_no_result", "Unsealing requires at least one completed blind result.")
        blind_model.mark_unsealed(conn, group_id)
        batches = blind_model.list_batches(conn, group_id)
        audit.record(conn, actor_id, "blind_group.unsealed", group_id, {
            "published_batches": [batch["ordinal"] for batch in batches if batch["published"]],
        })
        group = blind_model.get_group(conn, group_id)
        return _group_view(conn, group, actor_id)


def group_detail(group_id, actor_id):
    with pool.connection() as conn:
        group = blind_model.get_group(conn, group_id)
        return _group_view(conn, group, actor_id)


def list_groups(dataset_id, limit, offset, actor_id):
    with pool.connection() as conn:
        groups = blind_model.list_groups(conn, dataset_id, limit, offset)
        return [_group_view(conn, group, actor_id) for group in groups]


def registration_detail(registration_id, actor_id):
    with pool.connection() as conn:
        registration = blind_model.get_registration(conn, registration_id)
        group = blind_model.get_group(conn, registration["group_id"])
        return _registration_view(conn, registration, group)


def _visible_report(registration, group):
    """封存期成绩不公开：只暴露状态，不暴露报告与盲测原始角度衍生量。"""
    if group["state"] == "sealed":
        return None
    return registration["report"]


def _registration_view(conn, registration, group):
    batch = blind_model.get_batch(conn, registration["batch_id"])
    report = _visible_report(registration, group)
    outcome = blind.registration_outcome(registration, THRESHOLD)
    return {
        "id": registration["id"],
        "group_id": group["id"],
        "window_samples": registration["window_samples"],
        "state": registration["state"],
        "attempts": registration["attempts"],
        "failure": registration["failure"],
        "created_at": registration["created_at"],
        "finished_at": registration["finished_at"],
        "stroke_batch": {
            "id": batch["id"], "ordinal": batch["ordinal"],
            "holdout_cycles": batch["holdout_cycles"],
            "published": batch["published"],
        },
        "outcome": outcome,
        "report": report,
    }


def _group_view(conn, group, actor_id):
    registrations = blind_model.list_registrations(conn, group["id"])
    batches = blind_model.list_batches(conn, group["id"])
    clearance = blind.group_clearance(registrations, THRESHOLD)
    return {
        "id": group["id"],
        "dataset_id": group["dataset_id"],
        "name": group["name"],
        "state": group["state"],
        "created_at": group["created_at"],
        "unsealed_at": group["unsealed_at"],
        "stroke_batches": [
            {
                "id": batch["id"], "ordinal": batch["ordinal"],
                "holdout_cycles": batch["holdout_cycles"],
                "published": batch["published"],
            }
            for batch in batches
        ],
        "registrations": [
            _registration_view(conn, item, group) for item in registrations
        ],
        "clearance": clearance,
    }


def release(group_id, actor_id):
    """组级签发：同组成绩齐全且达原门槛才放行。"""
    with pool.connection() as conn:
        group = blind_model.lock_group(conn, group_id)
        if group["state"] != "unsealed":
            raise Problem(409, "blind_group_sealed", "Publication requires the first result to be unsealed.")
        registrations = blind_model.list_registrations(conn, group["id"])
        clearance = blind.group_clearance(registrations, THRESHOLD)
        if not clearance["complete"]:
            raise Problem(409, "blind_group_incomplete", "Every registered window length must have a result.")
        if not clearance["eligible"]:
            raise Problem(409, "gate_not_met", "At least one window length missed the original threshold.")
        dataset = _load_dataset(conn, group["dataset_id"])
        releases = []
        for registration in registrations:
            report = registration["report"]
            releases.append({
                "registration_id": str(registration["id"]),
                "window_samples": registration["window_samples"],
                "stroke_batch_id": str(registration["batch_id"]),
                "metrics": report["metrics"],
                "diagnostics": report["diagnostics"],
                "handoff": report["handoff"],
            })
        audit.record(conn, actor_id, "blind_group.released", group_id, {
            "window_samples": [item["window_samples"] for item in registrations],
        })
        return {
            "release_id": str(group_id),
            "resource": contract.RESOURCE,
            "dataset_id": str(group["dataset_id"]),
            "dataset_sha256": dataset["checksum"],
            "threshold": THRESHOLD,
            "releases": releases,
        }


def process_one():
    """后台作业：按登记时冻结的窗长与行程批计算，重试不改变输入。"""
    with pool.connection() as conn:
        job = blind_model.claim(conn)
        if job is None:
            return False
        group = blind_model.get_group(conn, job["group_id"])
        batch = blind_model.get_batch(conn, job["batch_id"])
        dataset = _load_dataset(conn, group["dataset_id"])
    report, failure = None, None
    try:
        params = Parameters(window_samples=job["window_samples"])
        result = algorithm.evaluate(dataset["rows"], params, holdout_cycles=batch["holdout_cycles"])
        records = result["records"]
        if not records or any(set(record) != set(records[0]) for record in records):
            raise ValueError("Calculation returned inconsistent output rows.")
        report = {
            "dataset_sha256": dataset["checksum"],
            "observations": dataset["row_count"],
            "metrics": result["metrics"],
            "diagnostics": result["diagnostics"],
            "handoff": contract.handoff(result),
            "artifact": {"columns": list(records[0]), "records": records},
            "stroke_batch_id": str(batch["id"]),
        }
        json.dumps(report, allow_nan=False)
    except ValueError as error:
        failure = str(error)[:300]
        report = None
    except Exception:
        logger.exception("Blind registration %s failed", job["id"])
        failure = "Calculation failed. Review the runtime log and wait for the retry."
        report = None
    with pool.connection() as conn:
        saved = blind_model.finish(conn, job["id"], job["claim_token"], report, failure)
        if saved:
            audit.record(conn, group["created_by"],
                         "blind_registration.failed" if failure else "blind_registration.succeeded",
                         job["id"], {"attempt": job["attempts"]})
    return True
