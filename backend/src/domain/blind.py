"""成组盲测的领域规则：行程批、封存脱敏与组级签发门槛。

隐喻对照：
- 盲测组 = 同一观测批次上、若干窗长共用同一批行程的成组盲测；
- 行程批 = 一组确定抽样的盲测留出（holdout）行程，批号只是标签，
  身份由留出行程的集合决定，换批号但行程相同仍算原批；
- 封存 = 首份成绩公开前，盲测行程的原始角度不对外、也不参与拟合；
- 解封 = 首份成绩公开，该批行程转为已公开，已登记窗长仍沿用原批补齐成绩。
"""
from __future__ import annotations

import numpy as np

from src.domain.algorithm import SEED


BATCH_LIMIT = 8
REDACTED = None


def cycle_codes(rows):
    """保持稳定顺序的批内全部行程编号。"""
    return sorted({row["cycle_code"] for row in rows})


def batch_plan(cycles, *, seed=SEED, limit=BATCH_LIMIT):
    """把行程确定性地切成若干互不重叠的盲测批。

    与算法沿用同一随机种子的置换，第 0 批严格等于历史 holdout 抽样
    ``permuted[::5]``；后续批沿同一置换的跨步序列滚动
    （``permuted[1::5]``、``permuted[2::5]`` …），因此任意两批的
    留出行程互不相交，加报窗长总能拿到“未公开过的行程”。
    """
    ordered = list(cycles)
    permutation = list(np.random.default_rng(seed).permutation(ordered))
    stride = 5
    batches = []
    for offset in range(min(stride, limit)):
        holdout = permutation[offset::stride]
        if not holdout:
            break
        # 拟合侧至少要保留两条独立行程，否则这批无法成盲测。
        if len(permutation) - len(holdout) < 2:
            continue
        batches.append({"ordinal": offset, "holdout_cycles": sorted(str(item) for item in holdout)})
    return batches


def redact_rows(rows, holdout_cycles):
    """封存期对外视图：盲测行程的原始角度一律不提供，仅保留帧结构。"""
    hidden = set(holdout_cycles)
    return [
        {**row, "angle_deg": REDACTED} if row["cycle_code"] in hidden else {**row}
        for row in rows
    ]


def registration_outcome(registration, threshold):
    """单个窗长的成绩状态：未完成 / 失败 / 达标 / 未达标。"""
    if registration["state"] in ("queued", "running"):
        return "pending"
    if registration["state"] == "failed":
        return "failed"
    value = registration["report"]["metrics"]["holdout_p90_profile_distance"]
    return "eligible" if value <= threshold else "below_threshold"


def group_clearance(registrations, threshold):
    """同组成绩齐全且达原门槛的窗长才可签发。"""
    outcomes = [registration_outcome(item, threshold) for item in registrations]
    complete = bool(outcomes) and all(outcome in ("eligible", "below_threshold") for outcome in outcomes)
    eligible = complete and all(outcome == "eligible" for outcome in outcomes)
    return {
        "complete": complete,
        "eligible": eligible,
        "outcomes": outcomes,
        "threshold": threshold,
    }
