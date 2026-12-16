#!/usr/bin/env python3
"""
Market Sizing Skill — Deterministic Calculation, Gap Attribution, Diff & Artifact Compiler.

CLI Contract (PDD v1.0 Section 6.2):
  1. Audit mode (S3/S4 Gate 3):
     py -3 scripts/calc.py --model <path/model.yaml> --mode audit [--json]
  2. Publish mode (S5 delivery):
     py -3 scripts/calc.py --model <path/model.yaml> --mode publish [--prev-version <path/versions/v{N-1}.yaml>] [--export-json <path/result.json>]
  3. P1 read-only JSON export contract:
     py -3 scripts/calc.py --model <path/model.yaml> --export-json <path/result.json>

Zero third-party dependencies: reuses pure-stdlib YAML & AST DSL from validate_model.py.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from validate_model import (  # noqa: E402
    FormulaError,
    dump_yaml,
    eval_dsl_ast,
    extract_dsl_vars,
    get_path_output_node_id,
    infer_path_measurement,
    infer_path_role,
    load_yaml_file,
    normalize_year_tier_plan,
    parse_dsl_ast,
    validate_model,
)


# ==============================================================================
# Plain-Chinese Label Mappers (Zero Jargon, Decoupled Source vs Formula Layers)
# ==============================================================================

DERIVATION_LABELS = {
    "direct": "直接取数",
    "proxy": "代理推算",
    "analogy": "类比折算",
    "placeholder": "待补研",
}

FORMULA_MODE_LABELS = {
    "direct": "直接计算",
    "proxy": "代理推算子公式",
    "analogy": "类比折算子公式",
}

SOURCE_TIER_LABELS = {
    "BYOD": "本地投喂",
    "A": "A级源",
    "B": "B级源",
}

METHOD_TYPE_LABELS = {
    "demand_top_down": "需求侧 · 自上而下（大盘切分法）",
    "demand_bottom_up": "需求侧 · 自下而上（分群/场景累加法）",
    "supply_top_down": "供给侧 · 自上而下（产销守恒/履约产能法）",
    "supply_bottom_up": "供给侧 · 自下而上（企业/网点聚合倒推法）",
    "value_theory": "价值理论法（颠覆新品类）",
}

LIGHT_EMOJI = {
    "green": "🟢 绿灯",
    "yellow": "🟡 黄灯",
    "red": "🔴 红灯",
}

FRAMEWORK_CHECKUP_ITEMS = [
    {
        "key": "omission",
        "title": "1. 漏项（Omission / MECE 不穷尽）",
        "question": "是否漏算了某重要销售渠道、配套收费模式（如 B2B 私有化实施费、增值服务）或线下长尾供给？",
    },
    {
        "key": "double_counting",
        "title": "2. 重复计算（Double Counting / MECE 不互斥）",
        "question": "分群/分品类/分渠道累加时，是否存在跨群用户、跨渠道订单或产业链上下游营收重复计入？",
    },
    {
        "key": "aggregation_bias",
        "title": "3. 聚合偏误（Aggregation Bias / 均值失真）",
        "question": "二八分化显著的行业是否拿粗粒度『总体均值 × 总量』硬乘，应拆细价格带或客群分层加权？",
    },
    {
        "key": "specification_error",
        "title": "4. 函数形态设定错（Specification Error）",
        "question": "（尤其未来预测年）逼近饱和天花板的品类是否错用线性匀速外推，或忽略人口/产能物理上限？",
    },
]


def fmt_num(v: Optional[float], digits: int = 2) -> str:
    if v is None or not math.isfinite(v):
        return "N/A"
    av = abs(v)
    if av == 0:
        return "0"
    if av >= 1000:
        if abs(v - round(v)) < 1e-6:
            return f"{round(v):,}"
        return f"{v:,.1f}" if digits >= 1 else f"{v:,.0f}"
    if av >= 10:
        return f"{v:,.{digits}f}".rstrip("0").rstrip(".") if "." in f"{v:,.{digits}f}" else f"{v:,.{digits}f}"
    if av >= 0.1:
        # At most 2 decimals to prevent 3-decimal numbers like 3.808 being misread as 3,808
        return f"{v:.2f}".rstrip("0").rstrip(".")
    if av >= 0.001:
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return f"{v:.4g}"


def is_percent_unit(unit: str) -> bool:
    u = str(unit or "").strip().lower()
    if not u:
        return False
    return u in ("比例", "%", "pct", "percent", "百分比") or u.endswith(("率", "占比", "份额"))


def fmt_val_unit(v: Optional[float], unit: str) -> str:
    if v is None or not math.isfinite(v):
        return "N/A"
    if is_percent_unit(unit):
        return fmt_pct(v, 1)
    u = str(unit or "").strip()
    return f"{fmt_num(v)} {u}".strip() if u else fmt_num(v)


def tier_display_label(tier: str, year: int, horizon_map: Dict[int, str]) -> str:
    t = str(tier or "").upper()
    ht = horizon_map.get(int(year), "")
    if t == "ACTUAL":
        return "实际总盘"
    if t == "ACTUAL_SEGMENT":
        return "细分实际盘"
    if t == "TAM" and ht == "historical":
        return "实际总盘"
    if t == "SAM" and ht == "historical":
        return "细分实际盘"
    return t


def fmt_pct(v: Optional[float], digits: int = 1) -> str:
    if v is None or not math.isfinite(v):
        return "N/A"
    return f"{v * 100:.{digits}f}%"


def _assumption_plain_badge(asmp: Dict[str, Any], evidences: Dict[str, Any]) -> str:
    dtype = str(asmp.get("derivation_type") or "direct").lower()
    dlabel = DERIVATION_LABELS.get(dtype, dtype)
    if dtype == "placeholder" or asmp.get("needs_research") is True:
        return "[待补研]"
    tiers: List[str] = []
    for eid in (asmp.get("evidence_ids") or []):
        ev = evidences.get(str(eid))
        if ev:
            t = str(ev.get("source_tier") or "").upper()
            if t and t not in tiers:
                tiers.append(t)
    # Priority order: BYOD > A > B
    if "BYOD" in tiers:
        tlabel = SOURCE_TIER_LABELS["BYOD"]
    elif "A" in tiers:
        tlabel = SOURCE_TIER_LABELS["A"]
    elif "B" in tiers:
        tlabel = SOURCE_TIER_LABELS["B"]
    else:
        tlabel = ""
    return f"{dlabel} · {tlabel}" if tlabel else dlabel


def _assumption_softness_score(asmp: Dict[str, Any], evidences: Dict[str, Any]) -> float:
    """Higher score = softer assumption (more plausible suspect for divergence)."""
    dtype = str(asmp.get("derivation_type") or "direct").lower()
    base = {"placeholder": 4.0, "analogy": 3.0, "proxy": 2.0, "direct": 1.0}.get(dtype, 1.5)
    if asmp.get("needs_research") is True:
        base += 1.0
    tiers = [str((evidences.get(str(eid)) or {}).get("source_tier") or "").upper() for eid in (asmp.get("evidence_ids") or [])]
    if not tiers:
        base += 0.5
    elif "BYOD" in tiers:
        base -= 0.3
    elif "A" in tiers and "B" not in tiers:
        base -= 0.2
    elif "B" in tiers:
        base += 0.4
    if asmp.get("range") is not None:
        base += 0.2
    return base


# ==============================================================================
# Part 1: DAG Compilation & Deterministic Evaluator
# ==============================================================================

class CompiledModel:
    """Pre-parsed DAG of nodes and assumptions for fast deterministic evaluation."""

    def __init__(self, model: Dict[str, Any]) -> None:
        self.model = model
        self.assumptions: Dict[str, Dict[str, Any]] = {
            str(k): v for k, v in (model.get("assumptions") or {}).items()
        }
        self.evidences: Dict[str, Dict[str, Any]] = {
            str(k): v for k, v in (model.get("evidences") or {}).items()
        }
        self.paths: Dict[str, Dict[str, Any]] = {
            str(k): v for k, v in (model.get("paths") or {}).items()
        }
        self.scope_measurement = str((model.get("market_scope") or {}).get("measurement_type") or "value").lower()

        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.node_owner: Dict[str, str] = {}
        self.node_ast: Dict[str, Any] = {}
        self.node_deps: Dict[str, List[str]] = {}

        for pid, pobj in self.paths.items():
            for n in (pobj.get("nodes") or []):
                nid = str(n["id"])
                expr = str(n["expr"])
                self.nodes[nid] = n
                self.node_owner[nid] = pid
                self.node_ast[nid] = parse_dsl_ast(expr)
                self.node_deps[nid] = extract_dsl_vars(expr)

        self.topo_order: List[str] = self._build_topo_order()
        self.base_asmp_values: Dict[str, float] = {
            aid: float(a["value"]) for aid, a in self.assumptions.items()
        }

    def _build_topo_order(self) -> List[str]:
        visited: Set[str] = set()
        order: List[str] = []

        def _visit(nid: str) -> None:
            if nid in visited:
                return
            visited.add(nid)
            for dep in self.node_deps.get(nid, []):
                if dep in self.nodes:
                    _visit(dep)
            order.append(nid)

        for nid in self.nodes:
            _visit(nid)
        return order

    def eval_all(self, overrides: Optional[Dict[str, float]] = None) -> Dict[str, float]:
        env: Dict[str, float] = dict(self.base_asmp_values)
        if overrides:
            env.update(overrides)
        for nid in self.topo_order:
            env[nid] = eval_dsl_ast(self.node_ast[nid], env)
        return env

    def reachable_leaves(self, node_id: str) -> List[str]:
        """Ordered unique assumption IDs reachable from node_id."""
        seen_nodes: Set[str] = set()
        leaves: List[str] = []

        def _walk(nid: str) -> None:
            if nid in seen_nodes:
                return
            seen_nodes.add(nid)
            for dep in self.node_deps.get(nid, []):
                if dep in self.assumptions:
                    if dep not in leaves:
                        leaves.append(dep)
                elif dep in self.nodes:
                    _walk(dep)

        _walk(node_id)
        return leaves

    def reachable_nodes(self, node_id: str) -> List[str]:
        """Ordered unique formula node IDs reachable from node_id (including itself)."""
        seen: List[str] = []

        def _walk(nid: str) -> None:
            if nid in seen:
                return
            for dep in self.node_deps.get(nid, []):
                if dep in self.nodes:
                    _walk(dep)
            seen.append(nid)

        _walk(node_id)
        return seen


# ==============================================================================
# Part 2: Directional Interval Derivation, Sensitivity, Gap Attribution & Inversion
# ==============================================================================

def _derive_directional_interval(
    cm: CompiledModel, output_node_id: str, leaves: List[str], base_val: float
) -> Dict[str, Any]:
    """
    Automatically derive [lower, upper] for output_node_id respecting positive AND
    inverse/denominator factors (e.g. CRn, replacement cycle, export subtraction).
    """
    ranged_leaves = [aid for aid in leaves if cm.assumptions[aid].get("range") is not None]
    factor_directions: Dict[str, str] = {}
    dir_lower_overrides: Dict[str, float] = {}
    dir_upper_overrides: Dict[str, float] = {}

    for aid in ranged_leaves:
        rmin, rmax = float(cm.assumptions[aid]["range"][0]), float(cm.assumptions[aid]["range"][1])
        try:
            v_at_min = cm.eval_all({aid: rmin})[output_node_id]
        except FormulaError:
            v_at_min = base_val
        try:
            v_at_max = cm.eval_all({aid: rmax})[output_node_id]
        except FormulaError:
            v_at_max = base_val

        if v_at_max > v_at_min + 1e-12:
            factor_directions[aid] = "positive"
            dir_lower_overrides[aid] = rmin
            dir_upper_overrides[aid] = rmax
        elif v_at_max < v_at_min - 1e-12:
            factor_directions[aid] = "negative"
            dir_lower_overrides[aid] = rmax
            dir_upper_overrides[aid] = rmin
        else:
            # Fallback to local derivative near baseline
            x0 = cm.base_asmp_values[aid]
            eps = max(abs(x0) * 1e-4, 1e-6)
            hi = min(rmax, x0 + eps)
            lo = max(rmin, x0 - eps)
            try:
                v_hi = cm.eval_all({aid: hi})[output_node_id]
                v_lo = cm.eval_all({aid: lo})[output_node_id]
            except FormulaError:
                v_hi = v_lo = base_val
            if v_hi > v_lo + 1e-12:
                factor_directions[aid] = "positive"
                dir_lower_overrides[aid] = rmin
                dir_upper_overrides[aid] = rmax
            elif v_hi < v_lo - 1e-12:
                factor_directions[aid] = "negative"
                dir_lower_overrides[aid] = rmax
                dir_upper_overrides[aid] = rmin
            else:
                factor_directions[aid] = "neutral"
                dir_lower_overrides[aid] = cm.base_asmp_values[aid]
                dir_upper_overrides[aid] = cm.base_asmp_values[aid]

    best_low_ov = dict(dir_lower_overrides)
    best_high_ov = dict(dir_upper_overrides)
    try:
        best_low = cm.eval_all(best_low_ov)[output_node_id]
    except FormulaError:
        best_low = base_val
        best_low_ov = {}
    try:
        best_high = cm.eval_all(best_high_ov)[output_node_id]
    except FormulaError:
        best_high = base_val
        best_high_ov = {}

    # Exact global corner verification for non-monotonic or coupled expressions
    k = len(ranged_leaves)
    if 1 <= k <= 10:
        bounds_list = [
            (float(cm.assumptions[aid]["range"][0]), float(cm.assumptions[aid]["range"][1]))
            for aid in ranged_leaves
        ]
        for mask in range(1 << k):
            ov = {
                ranged_leaves[i]: (bounds_list[i][1] if (mask & (1 << i)) else bounds_list[i][0])
                for i in range(k)
            }
            try:
                val = cm.eval_all(ov)[output_node_id]
            except FormulaError:
                continue
            if val < best_low - 1e-12:
                best_low = val
                best_low_ov = ov
            if val > best_high + 1e-12:
                best_high = val
                best_high_ov = ov
    elif k > 10:
        # Coordinate descent / ascent refinement
        for _ in range(2):
            for aid in ranged_leaves:
                rmin, rmax = float(cm.assumptions[aid]["range"][0]), float(cm.assumptions[aid]["range"][1])
                cands = [rmin, cm.base_asmp_values[aid], rmax]
                for c in cands:
                    test_lo = dict(best_low_ov)
                    test_lo[aid] = c
                    try:
                        val = cm.eval_all(test_lo)[output_node_id]
                        if val < best_low - 1e-12:
                            best_low = val
                            best_low_ov = test_lo
                    except FormulaError:
                        pass
                    test_hi = dict(best_high_ov)
                    test_hi[aid] = c
                    try:
                        val = cm.eval_all(test_hi)[output_node_id]
                        if val > best_high + 1e-12:
                            best_high = val
                            best_high_ov = test_hi
                    except FormulaError:
                        pass

    # Ensure lower <= base <= upper in case base itself is an interior extremum
    if base_val < best_low:
        best_low = base_val
        best_low_ov = {}
    if base_val > best_high:
        best_high = base_val
        best_high_ov = {}

    low_env = cm.eval_all(best_low_ov)
    high_env = cm.eval_all(best_high_ov)

    return {
        "lower": best_low,
        "upper": best_high,
        "factor_directions": factor_directions,
        "lower_overrides": best_low_ov,
        "upper_overrides": best_high_ov,
        "lower_node_values": {nid: low_env[nid] for nid in cm.reachable_nodes(output_node_id)},
        "upper_node_values": {nid: high_env[nid] for nid in cm.reachable_nodes(output_node_id)},
    }


def _compute_path_sensitivity(
    cm: CompiledModel, output_node_id: str, leaves: List[str], base_val: float
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for aid in leaves:
        a = cm.assumptions[aid]
        x0 = cm.base_asmp_values[aid]
        val_m10: Optional[float] = None
        val_p10: Optional[float] = None
        pct_m10: Optional[float] = None
        pct_p10: Optional[float] = None
        if abs(x0) > 1e-15:
            try:
                val_m10 = cm.eval_all({aid: x0 * 0.9})[output_node_id]
                val_p10 = cm.eval_all({aid: x0 * 1.1})[output_node_id]
                if abs(base_val) > 1e-15:
                    pct_m10 = (val_m10 - base_val) / abs(base_val)
                    pct_p10 = (val_p10 - base_val) / abs(base_val)
            except FormulaError:
                pass

        rng = a.get("range")
        swing_low: Optional[float] = None
        swing_high: Optional[float] = None
        swing_abs = 0.0
        if rng is not None:
            try:
                v1 = cm.eval_all({aid: float(rng[0])})[output_node_id]
                v2 = cm.eval_all({aid: float(rng[1])})[output_node_id]
                swing_low = min(v1, v2)
                swing_high = max(v1, v2)
                swing_abs = swing_high - swing_low
            except FormulaError:
                pass

        elasticity_abs = max(abs(pct_p10 or 0.0), abs(pct_m10 or 0.0))
        rows.append(
            {
                "assumption_id": aid,
                "label": str(a.get("label") or aid),
                "unit": str(a.get("unit") or ""),
                "value": x0,
                "range": [float(rng[0]), float(rng[1])] if rng is not None else None,
                "badge": _assumption_plain_badge(a, cm.evidences),
                "derivation_type": str(a.get("derivation_type") or "direct").lower(),
                "minus_10_output": val_m10,
                "plus_10_output": val_p10,
                "minus_10_pct": pct_m10,
                "plus_10_pct": pct_p10,
                "elasticity_10pct": elasticity_abs,
                "range_swing_low": swing_low,
                "range_swing_high": swing_high,
                "range_swing_abs": swing_abs,
            }
        )
    rows.sort(key=lambda r: (r["range_swing_abs"], r["elasticity_10pct"]), reverse=True)
    return rows


def _divergence_rate(va: float, vb: float) -> float:
    denom = min(va, vb)
    if denom <= 1e-12:
        if abs(va - vb) <= 1e-12:
            return 0.0
        return float("inf")
    return abs(va - vb) / denom


def _solve_convergence_target(
    cm: CompiledModel,
    aid: str,
    out_a: str,
    out_b: str,
    t_green: float,
) -> Optional[float]:
    """
    Numerically find the value x* closest to current x0 such that divergence(x*) <= t_green.
    Returns None if no finite economic value converges.
    """
    a = cm.assumptions[aid]
    x0 = cm.base_asmp_values[aid]
    rng = a.get("range")
    sb = a.get("slider_bounds")

    def _div_at(x: float) -> Optional[float]:
        try:
            env = cm.eval_all({aid: x})
            va, vb = env[out_a], env[out_b]
            if va <= 0 or vb <= 0:
                return None
            return _divergence_rate(va, vb)
        except FormulaError:
            return None

    d0 = _div_at(x0)
    if d0 is None or d0 <= t_green:
        return x0

    # Build a dense multi-scale search grid around x0 in both directions
    scale = max(abs(x0), 1.0)
    if rng is not None:
        scale = max(scale, abs(float(rng[1]) - float(rng[0])), abs(float(rng[1])))
    if sb is not None:
        scale = max(scale, abs(float(sb[1]) - float(sb[0])), abs(float(sb[1])))

    allow_negative = (x0 < 0) or (rng is not None and float(rng[0]) < 0) or (sb is not None and float(sb[0]) < 0)
    min_bound = -100.0 * scale if allow_negative else 1e-9

    # Candidate points sorted upward from x0 and downward from x0
    up_points: List[float] = [x0]
    down_points: List[float] = [x0]

    # Multiplicative & additive steps
    fracs = [0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.35, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 25.0, 50.0, 100.0]
    for f in fracs:
        up_points.append(x0 + f * scale)
        if x0 > 0:
            up_points.append(x0 * (1.0 + f))
            cand_dn = x0 / (1.0 + f)
            if cand_dn >= min_bound:
                down_points.append(cand_dn)
        cand_sub = x0 - f * scale
        if cand_sub >= min_bound:
            down_points.append(cand_sub)

    if rng is not None:
        for b in (float(rng[0]), float(rng[1])):
            if b > x0:
                up_points.append(b)
            elif b < x0:
                down_points.append(b)
    if not allow_negative and x0 > min_bound:
        down_points.append(min_bound)

    up_sorted = sorted(set(up_points))
    down_sorted = sorted(set(down_points), reverse=True)

    candidates: List[float] = []

    def _search_direction(pts: List[float]) -> None:
        prev_x = pts[0]
        prev_d = _div_at(prev_x)
        for cur_x in pts[1:]:
            cur_d = _div_at(cur_x)
            if cur_d is None:
                prev_x, prev_d = cur_x, None
                continue
            if prev_d is not None and prev_d > t_green and cur_d <= t_green:
                # Bisect between prev_x (> t_green) and cur_x (<= t_green)
                lo_x, hi_x = prev_x, cur_x
                for _ in range(64):
                    mid = 0.5 * (lo_x + hi_x)
                    md = _div_at(mid)
                    if md is not None and md <= t_green:
                        hi_x = mid
                    else:
                        lo_x = mid
                # hi_x is the closest point to x0 that achieves div <= t_green
                candidates.append(hi_x)
                return
            prev_x, prev_d = cur_x, cur_d

    _search_direction(up_sorted)
    _search_direction(down_sorted)

    if not candidates:
        return None
    candidates.sort(key=lambda c: abs(c - x0))
    return candidates[0]


def _compute_gap_attribution(
    cm: CompiledModel,
    pid_a: str,
    pid_b: str,
    out_a: str,
    out_b: str,
    leaves_a: List[str],
    leaves_b: List[str],
    va_base: float,
    vb_base: float,
    t_green: float,
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Deterministic Gap Closure Power & Convergence Inversion for Yellow/Red lights.
    Returns (attribution_rows, trigger_framework_checkup).
    """
    abs_gap_0 = abs(va_base - vb_base)
    div_0 = _divergence_rate(va_base, vb_base)

    all_leaves: List[Tuple[str, str]] = []
    seen: Set[str] = set()
    for aid in leaves_a:
        if aid not in seen:
            seen.add(aid)
            owner = "双路径共用" if aid in leaves_b else "路径 A"
            all_leaves.append((aid, owner))
    for aid in leaves_b:
        if aid not in seen:
            seen.add(aid)
            all_leaves.append((aid, "路径 B"))

    rows: List[Dict[str, Any]] = []
    for aid, path_side in all_leaves:
        a = cm.assumptions[aid]
        x0 = cm.base_asmp_values[aid]
        rng = a.get("range")
        badge = _assumption_plain_badge(a, cm.evidences)
        softness = _assumption_softness_score(a, cm.evidences)

        gap_closure_amt = 0.0
        gap_closure_pct = 0.0
        best_x_in_range = x0
        best_div_in_range = div_0

        if rng is not None and abs_gap_0 > 1e-12:
            rmin, rmax = float(rng[0]), float(rng[1])
            samples = [rmin + (rmax - rmin) * i / 40.0 for i in range(41)]
            samples.append(x0)
            best_g = abs_gap_0
            best_x = x0
            for sx in samples:
                try:
                    env = cm.eval_all({aid: sx})
                    g = abs(env[out_a] - env[out_b])
                    if g < best_g:
                        best_g = g
                        best_x = sx
                except FormulaError:
                    continue

            # Local golden-section refinement around best_x
            step = (rmax - rmin) / 20.0
            lo = max(rmin, best_x - step)
            hi = min(rmax, best_x + step)
            phi = (math.sqrt(5.0) - 1.0) / 2.0
            for _ in range(30):
                c1 = hi - phi * (hi - lo)
                c2 = lo + phi * (hi - lo)
                try:
                    e1 = cm.eval_all({aid: c1})
                    g1 = abs(e1[out_a] - e1[out_b])
                except FormulaError:
                    g1 = float("inf")
                try:
                    e2 = cm.eval_all({aid: c2})
                    g2 = abs(e2[out_a] - e2[out_b])
                except FormulaError:
                    g2 = float("inf")
                if g1 < g2:
                    hi = c2
                    if g1 < best_g:
                        best_g = g1
                        best_x = c1
                else:
                    lo = c1
                    if g2 < best_g:
                        best_g = g2
                        best_x = c2

            gap_closure_amt = max(0.0, abs_gap_0 - best_g)
            gap_closure_pct = min(1.0, gap_closure_amt / abs_gap_0)
            best_x_in_range = best_x
            try:
                eb = cm.eval_all({aid: best_x})
                best_div_in_range = _divergence_rate(eb[out_a], eb[out_b])
            except FormulaError:
                best_div_in_range = div_0

        conv_target: Optional[float] = None
        within_range = False
        verdict = ""
        if div_0 > t_green:
            conv_target = _solve_convergence_target(cm, aid, out_a, out_b, t_green)
            if conv_target is None:
                within_range = False
                verdict = "❌ 单调此因子无法收敛进绿灯"
            elif rng is None:
                within_range = False
                verdict = "❌ 历史确数无浮动区间，基本排除"
            else:
                rmin, rmax = float(rng[0]), float(rng[1])
                if rmin - 1e-9 <= conv_target <= rmax + 1e-9:
                    within_range = True
                    verdict = "✅ 仍在合理区间内（优先核验）"
                else:
                    within_range = False
                    direction_hint = "跌破下限" if conv_target < rmin else "突破上限"
                    verdict = f"❌ {direction_hint}（超出合理边界）"
        else:
            verdict = "✅ 当前已在绿灯范围内"

        rel_change = abs(conv_target - x0) / max(abs(x0), 1e-9) if conv_target is not None else float("inf")
        rows.append(
            {
                "assumption_id": aid,
                "path_side": path_side,
                "label": str(a.get("label") or aid),
                "unit": str(a.get("unit") or ""),
                "current_value": x0,
                "range": [float(rng[0]), float(rng[1])] if rng is not None else None,
                "badge": badge,
                "derivation_type": str(a.get("derivation_type") or "direct").lower(),
                "softness_score": round(softness, 2),
                "gap_closure_amount": gap_closure_amt,
                "gap_closure_pct": gap_closure_pct,
                "best_x_in_range": best_x_in_range,
                "best_div_in_range": best_div_in_range,
                "convergence_target": conv_target,
                "within_range": within_range,
                "verdict": verdict,
                "rel_change_needed": rel_change if math.isfinite(rel_change) else None,
            }
        )

    rows.sort(
        key=lambda r: (
            1 if r["within_range"] else 0,
            round(r["gap_closure_pct"], 4),
            r["softness_score"],
            -(r["rel_change_needed"] if r["rel_change_needed"] is not None else 1e9),
        ),
        reverse=True,
    )

    trigger_framework = (div_0 > t_green) and (not any(r["within_range"] for r in rows))
    return rows, trigger_framework


# ==============================================================================
# Part 3: Full Model Computation Orchestrator
# ==============================================================================

def compute_model(model: Dict[str, Any]) -> Dict[str, Any]:
    cm = CompiledModel(model)
    base_env = cm.eval_all()

    tri = model.get("triangulation") or {}
    thresh = tri.get("divergence_thresholds") or [0.20, 0.50]
    t_green, t_red = float(thresh[0]), float(thresh[1])
    ad = tri.get("adoption_decision") or {}
    per_scope_ad = ad.get("per_scope") or {}

    computed_paths: Dict[str, Dict[str, Any]] = {}
    scope_groups: Dict[Tuple[int, str, str], List[str]] = {}

    for pid, pobj in cm.paths.items():
        out_nid = get_path_output_node_id(pobj)
        assert out_nid is not None
        leaves = cm.reachable_leaves(out_nid)
        reach_nodes = cm.reachable_nodes(out_nid)
        base_out = base_env[out_nid]
        out_unit = str(cm.nodes[out_nid].get("unit") or "")

        interval_info = _derive_directional_interval(cm, out_nid, leaves, base_out)
        sensitivity = _compute_path_sensitivity(cm, out_nid, leaves, base_out)

        # Hard data ratio (direct + A/BYOD)
        hard_cnt = 0
        for aid in leaves:
            a = cm.assumptions[aid]
            if str(a.get("derivation_type") or "").lower() == "direct":
                tiers = {str((cm.evidences.get(str(e)) or {}).get("source_tier") or "").upper() for e in (a.get("evidence_ids") or [])}
                if tiers & {"A", "BYOD"}:
                    hard_cnt += 1
        hard_ratio = (hard_cnt / len(leaves)) if leaves else 0.0

        tyr = int(pobj["target_year"])
        ttier = str(pobj["target_tier"]).upper()
        pmeas = infer_path_measurement(pobj, cm.scope_measurement)
        scope_groups.setdefault((tyr, ttier, pmeas), []).append(pid)

        node_results: List[Dict[str, Any]] = []
        for n in (pobj.get("nodes") or []):
            nid = str(n["id"])
            node_results.append(
                {
                    "id": nid,
                    "label": str(n.get("label") or nid),
                    "expr": str(n.get("expr") or ""),
                    "unit": str(n.get("unit") or ""),
                    "formula_mode": str(n.get("formula_mode") or "direct").lower(),
                    "is_output": nid == out_nid,
                    "deps": cm.node_deps[nid],
                    "base_value": base_env[nid],
                    "lower_value": interval_info["lower_node_values"].get(nid, base_env[nid]),
                    "upper_value": interval_info["upper_node_values"].get(nid, base_env[nid]),
                }
            )

        computed_paths[pid] = {
            "id": pid,
            "name": str(pobj.get("name") or pid),
            "role": infer_path_role(pid, pobj, len(scope_groups[(tyr, ttier, pmeas)]) - 1),
            "method_type": str(pobj.get("method_type") or ""),
            "method_label": METHOD_TYPE_LABELS.get(str(pobj.get("method_type") or ""), str(pobj.get("method_type") or "")),
            "selection_rationale": str(pobj.get("selection_rationale") or ""),
            "why_not_alternative": str(pobj.get("why_not_alternative") or ""),
            "target_year": tyr,
            "target_tier": ttier,
            "measurement": pmeas,
            "output_node_id": out_nid,
            "unit": out_unit,
            "base_value": base_out,
            "lower_value": interval_info["lower"],
            "upper_value": interval_info["upper"],
            "factor_directions": interval_info["factor_directions"],
            "lower_overrides": interval_info["lower_overrides"],
            "upper_overrides": interval_info["upper_overrides"],
            "reachable_leaves": leaves,
            "reachable_nodes": reach_nodes,
            "hard_data_ratio": round(hard_ratio, 3),
            "nodes": node_results,
            "sensitivity": sensitivity,
        }

    # Build horizon type map
    horizon_map: Dict[int, str] = {}
    for hitem in ((model.get("market_scope") or {}).get("time_horizon") or []):
        if isinstance(hitem, dict) and isinstance(hitem.get("year"), int):
            horizon_map[int(hitem["year"])] = str(hitem.get("type") or "")

    # Triangulate each (year, tier, measurement) group
    comparisons: List[Dict[str, Any]] = []
    any_red = False
    _tier_rank = {"ACTUAL": 0, "ACTUAL_SEGMENT": 1, "TAM": 0, "SAM": 1, "SOM": 2}
    for (yr, tier, meas) in sorted(scope_groups.keys(), key=lambda t: (t[0], _tier_rank.get(t[1], 9), t[2])):
        pids = scope_groups[(yr, tier, meas)]
        # Order path_a first, path_b second
        pids_sorted = sorted(pids, key=lambda p: 0 if computed_paths[p]["role"] == "path_a" else 1)
        scope_key = f"{yr}:{tier}" if meas == "value" else f"{yr}:{tier}:{meas}"
        t_label = tier_display_label(tier, yr, horizon_map)
        for pid_i in pids_sorted:
            computed_paths[pid_i]["tier_label"] = t_label

        if len(pids_sorted) >= 2:
            pid_a, pid_b = pids_sorted[0], pids_sorted[1]
            pa, pb = computed_paths[pid_a], computed_paths[pid_b]
            va, vb = pa["base_value"], pb["base_value"]
            abs_gap = abs(va - vb)
            div = _divergence_rate(va, vb)
            if div <= t_green:
                light = "green"
            elif div <= t_red:
                light = "yellow"
            else:
                light = "red"
                any_red = True

            gap_rows, trigger_fw = _compute_gap_attribution(
                cm,
                pid_a,
                pid_b,
                pa["output_node_id"],
                pb["output_node_id"],
                pa["reachable_leaves"],
                pb["reachable_leaves"],
                va,
                vb,
                t_green,
            )

            # Resolve adoption decision for this scope
            sc_ad = per_scope_ad.get(scope_key) or per_scope_ad.get(f"{yr}:{tier}") or {}
            amode = str(sc_ad.get("adoption_mode") or ad.get("adoption_mode") or "interval").lower()
            primary_pid = str(sc_ad.get("primary_path") or ad.get("primary_path") or "")
            if primary_pid not in (pid_a, pid_b):
                # Respect explicit role=path_a (Gate 2 approved primary path, matching JS engine) to prevent a
                # flat multi-variable Path B from hijacking Table 1; tie-break by (hard_data_ratio, node_count, leaves) only when roles tie.
                if pa["role"] == "path_a" and pb["role"] != "path_a":
                    primary_pid = pid_a
                elif pb["role"] == "path_a" and pa["role"] != "path_a":
                    primary_pid = pid_b
                else:
                    primary_pid = (
                        pid_a
                        if (pa["hard_data_ratio"], len(pa["nodes"]), len(pa["reachable_leaves"]))
                        >= (pb["hard_data_ratio"], len(pb["nodes"]), len(pb["reachable_leaves"]))
                        else pid_b
                    )
            primary_p = computed_paths[primary_pid]

            if amode == "single_anchor":
                adopted = {
                    "mode": "single_anchor",
                    "primary_path": primary_pid,
                    "base_value": primary_p["base_value"],
                    "lower_value": primary_p["lower_value"],
                    "upper_value": primary_p["upper_value"],
                    "unit": primary_p["unit"],
                    "summary_text": f"以{primary_p['name']}为主锚：基准 {fmt_num(primary_p['base_value'])} {primary_p['unit']}（合理区间 {fmt_num(primary_p['lower_value'])} ~ {fmt_num(primary_p['upper_value'])} {primary_p['unit']}）",
                }
            elif amode == "dual_caliber":
                adopted = {
                    "mode": "dual_caliber",
                    "primary_path": primary_pid,
                    "base_value": None,
                    "lower_value": min(pa["lower_value"], pb["lower_value"]),
                    "upper_value": max(pa["upper_value"], pb["upper_value"]),
                    "unit": pa["unit"],
                    "summary_text": f"双口径并列留痕（严禁取均值）：路径 A {fmt_num(va)} {pa['unit']} vs 路径 B {fmt_num(vb)} {pb['unit']}",
                }
            else:
                # interval
                lo_all = min(pa["lower_value"], pb["lower_value"])
                hi_all = max(pa["upper_value"], pb["upper_value"])
                adopted = {
                    "mode": "interval",
                    "primary_path": primary_pid,
                    "base_value": primary_p["base_value"],
                    "base_span": [min(va, vb), max(va, vb)],
                    "lower_value": lo_all,
                    "upper_value": hi_all,
                    "unit": pa["unit"],
                    "summary_text": f"双路径基准 {fmt_num(min(va, vb))} ~ {fmt_num(max(va, vb))} {pa['unit']}（综合合理区间 {fmt_num(lo_all)} ~ {fmt_num(hi_all)} {pa['unit']}）",
                }

            comparisons.append(
                {
                    "scope_key": scope_key,
                    "year": yr,
                    "tier": tier,
                    "tier_label": t_label,
                    "year_type": horizon_map.get(yr, ""),
                    "measurement": meas,
                    "unit": pa["unit"],
                    "path_a_id": pid_a,
                    "path_b_id": pid_b,
                    "path_a_value": va,
                    "path_b_value": vb,
                    "path_a_range": [pa["lower_value"], pa["upper_value"]],
                    "path_b_range": [pb["lower_value"], pb["upper_value"]],
                    "abs_gap": abs_gap,
                    "divergence": div if math.isfinite(div) else None,
                    "light": light,
                    "thresholds": [t_green, t_red],
                    "gap_attribution": gap_rows,
                    "trigger_framework_checkup": trigger_fw,
                    "framework_checkup_items": FRAMEWORK_CHECKUP_ITEMS if trigger_fw else [],
                    "adopted": adopted,
                }
            )
        else:
            pid_only = pids_sorted[0]
            p0 = computed_paths[pid_only]
            comparisons.append(
                {
                    "scope_key": scope_key,
                    "year": yr,
                    "tier": tier,
                    "tier_label": t_label,
                    "year_type": horizon_map.get(yr, ""),
                    "measurement": meas,
                    "unit": p0["unit"],
                    "path_a_id": pid_only,
                    "path_b_id": None,
                    "path_a_value": p0["base_value"],
                    "path_b_value": None,
                    "path_a_range": [p0["lower_value"], p0["upper_value"]],
                    "path_b_range": None,
                    "abs_gap": None,
                    "divergence": None,
                    "light": "single",
                    "thresholds": [t_green, t_red],
                    "gap_attribution": [],
                    "trigger_framework_checkup": False,
                    "framework_checkup_items": [],
                    "adopted": {
                        "mode": "single_anchor",
                        "primary_path": pid_only,
                        "base_value": p0["base_value"],
                        "lower_value": p0["lower_value"],
                        "upper_value": p0["upper_value"],
                        "unit": p0["unit"],
                        "summary_text": f"单路径基准 {fmt_num(p0['base_value'])} {p0['unit']}（合理区间 {fmt_num(p0['lower_value'])} ~ {fmt_num(p0['upper_value'])} {p0['unit']}）",
                    },
                }
            )

    # Research needed list ([待补研]) with full-range max impact evaluation
    research_needed: List[Dict[str, Any]] = []
    for aid, a in cm.assumptions.items():
        if a.get("needs_research") is True or str(a.get("derivation_type") or "").lower() == "placeholder":
            rng = a.get("range")
            max_imp_pct = 0.0
            impacted_scope = ""
            if rng is not None:
                for pid, pinfo in computed_paths.items():
                    if aid in pinfo["reachable_leaves"]:
                        for sitem in pinfo.get("sensitivity") or []:
                            if sitem["assumption_id"] == aid:
                                rpct = float(sitem.get("range_impact_pct") or 0.0)
                                if rpct > max_imp_pct:
                                    max_imp_pct = rpct
                                    impacted_scope = f"{pinfo['target_year']}年{pinfo.get('tier_label', pinfo['target_tier'])}"
            if max_imp_pct < 0.01:
                imp_lvl = "低敏感占位（<1%，暂不阻塞决策）"
            elif max_imp_pct < 0.05:
                imp_lvl = "中敏感占位（1%~5%，建议复核）"
            else:
                imp_lvl = "★ 高敏感占位（>5%，优先调研）"
            research_needed.append(
                {
                    "assumption_id": aid,
                    "label": str(a.get("label") or aid),
                    "unit": str(a.get("unit") or ""),
                    "value": float(a["value"]),
                    "range": [float(rng[0]), float(rng[1])] if rng is not None else None,
                    "max_impact_pct": max_imp_pct,
                    "impact_level": imp_lvl,
                    "impacted_scope": impacted_scope,
                    "rationale": str(a.get("rationale") or ""),
                    "research_hint": str(a.get("research_hint") or "建议补充龙头招股书/行业协会数据或通过专家访谈校准一手值，放入 inputs/ 后执行 REVISE 修订。"),
                }
            )

    # Build Continuous Multi-Year Series (Historical Reference + Anchor + Forecast Trajectory)
    continuous_series = _build_continuous_series(model, comparisons, horizon_map)

    # Build Pre-order Multi-Year Driver Matrix (L0 -> L1 -> L2 + L3+ collapsible + Peer Verification)
    driver_matrix = _build_driver_matrix(model, cm, base_env, computed_paths, comparisons, horizon_map)

    # Build Multi-Scenario Citation Hints (PDD 4.5)
    multi_scenario_hints = _build_multi_scenario_hints(model, computed_paths, comparisons)

    # Global node values for Parity Check
    baseline_check = {
        "nodes": {nid: base_env[nid] for nid in cm.topo_order},
        "paths": {
            pid: {
                "base": p["base_value"],
                "lower": p["lower_value"],
                "upper": p["upper_value"],
            }
            for pid, p in computed_paths.items()
        },
    }

    return {
        "schema_version": str(model.get("schema_version") or "1.0"),
        "meta": {
            "project_id": model.get("project_id"),
            "title": model.get("title") or model.get("project_id"),
            "version": model.get("version"),
            "status": model.get("status"),
            "updated_at": model.get("updated_at"),
            "computed_at": datetime.now().isoformat(timespec="seconds"),
        },
        "market_scope": model.get("market_scope") or {},
        "evidences": cm.evidences,
        "assumptions": {
            aid: {
                **a,
                "badge": _assumption_plain_badge(a, cm.evidences),
            }
            for aid, a in cm.assumptions.items()
        },
        "paths": computed_paths,
        "comparisons": comparisons,
        "any_red_flag": any_red or bool(ad.get("red_flag_override")),
        "red_flag_override": bool(ad.get("red_flag_override")),
        "override_reason": str(ad.get("override_reason") or ""),
        "four_rulers_audit": tri.get("four_rulers_audit") or {},
        "adoption_decision": ad,
        "formula_revisions": model.get("formula_revisions") or [],
        "research_needed": research_needed,
        "continuous_series": continuous_series,
        "driver_matrix": driver_matrix,
        "multi_scenario_hints": multi_scenario_hints,
        "baseline_check": baseline_check,
        "changelog": model.get("changelog") or [],
    }


def _build_continuous_series(
    model: Dict[str, Any],
    comparisons: List[Dict[str, Any]],
    horizon_map: Dict[int, str],
) -> Dict[str, Dict[str, Any]]:
    """
    Build consulting-style continuous multi-year series per measurement (value / volume):
      - Optional prior historical reference points from `historical_series`
      - Modeled anchor years (historical baseline + forecast target)
      - Deterministic intermediate forecast years via compound growth interpolation
      - Historical CAGR vs Forecast CAGR comparison
    """
    raw_hist = model.get("historical_series") or {}
    out: Dict[str, Dict[str, Any]] = {}

    # Group primary-tier comparisons by measurement (prefer ACTUAL / TAM over SAM/SOM for top-line continuity)
    meas_list: List[str] = []
    for c in comparisons:
        m = str(c.get("measurement") or "value")
        if m not in meas_list:
            meas_list.append(m)

    for meas in meas_list:
        m_comps = [c for c in comparisons if str(c.get("measurement") or "value") == meas]
        # Pick top-level tier per year (ACTUAL or TAM preferred, else first)
        anchor_by_year: Dict[int, Dict[str, Any]] = {}
        for c in m_comps:
            yr = int(c["year"])
            if yr not in anchor_by_year or c["tier"] in ("ACTUAL", "TAM"):
                anchor_by_year[yr] = c

        if not anchor_by_year:
            continue

        unit = next(iter(anchor_by_year.values()))["unit"]
        h_block = raw_hist.get(meas) if isinstance(raw_hist, dict) else None
        h_source_note = ""
        h_ev_ids: List[str] = []
        points_map: Dict[int, Dict[str, Any]] = {}

        if isinstance(h_block, dict):
            h_source_note = str(h_block.get("source_note") or "")
            h_ev_ids = [str(x) for x in (h_block.get("evidence_ids") or [])]
            for pt in (h_block.get("points") or []):
                if isinstance(pt, dict) and isinstance(pt.get("year"), int) and pt.get("value") is not None:
                    yr = int(pt["year"])
                    if yr in anchor_by_year:
                        continue
                    v = float(pt["value"])
                    points_map[yr] = {
                        "year": yr,
                        "label": f"{yr}A",
                        "point_type": "historical_ref",
                        "value": v,
                        "lower": v,
                        "upper": v,
                        "path_a": v,
                        "path_b": None,
                        "note": str(pt.get("note") or "历史同源A级实绩参考"),
                    }
        elif isinstance(raw_hist, dict) and isinstance(raw_hist.get("metrics"), dict):
            # Support new compact historical_series.metrics schema seamlessly
            h_source_note = str(raw_hist.get("source_note") or "")
            h_ev_ids = [str(x) for x in (raw_hist.get("evidence_ids") or [])]
            metrics_map = raw_hist.get("metrics") or {}
            first_anchor = anchor_by_year[min(anchor_by_year.keys())]
            anchor_pid = (first_anchor.get("adopted") or {}).get("primary_path") or first_anchor["path_a_id"]
            anchor_out = get_path_output_node_id((model.get("paths") or {}).get(anchor_pid) or {})
            yr_vals = metrics_map.get(anchor_out) if anchor_out else None
            if isinstance(yr_vals, dict):
                for raw_y, raw_v in yr_vals.items():
                    try:
                        yr = int(raw_y)
                        v = float(raw_v)
                    except (TypeError, ValueError):
                        continue
                    if yr in anchor_by_year:
                        continue
                    points_map[yr] = {
                        "year": yr,
                        "label": f"{yr}A",
                        "point_type": "historical_ref",
                        "value": v,
                        "lower": v,
                        "upper": v,
                        "path_a": v,
                        "path_b": None,
                        "note": "历史同源A级实绩",
                    }

        anchor_years = sorted(anchor_by_year.keys())
        for yr in anchor_years:
            c = anchor_by_year[yr]
            ad = c["adopted"]
            ht = horizon_map.get(yr, "forecast")
            # For interval mode, anchor midpoint for trajectory is primary_path base or avg of path A/B base_span
            if ad.get("mode") == "interval" and ad.get("base_span"):
                v_base = 0.5 * (float(ad["base_span"][0]) + float(ad["base_span"][1]))
            elif ad.get("base_value") is not None:
                v_base = float(ad["base_value"])
            else:
                v_base = float(c["path_a_value"])
            lo = float(ad.get("lower_value") if ad.get("lower_value") is not None else v_base)
            hi = float(ad.get("upper_value") if ad.get("upper_value") is not None else v_base)
            is_hist = ht == "historical"
            points_map[yr] = {
                "year": yr,
                "label": f"{yr}A" if is_hist else f"{yr}E",
                "point_type": "historical_anchor" if is_hist else "forecast_anchor",
                "scope_key": c["scope_key"],
                "tier_label": c.get("tier_label") or c["tier"],
                "value": v_base,
                "lower": lo,
                "upper": hi,
                "path_a": float(c["path_a_value"]),
                "path_b": float(c["path_b_value"]) if c.get("path_b_value") is not None else None,
                "light": c["light"],
                "note": "双路径精算历史基线" if is_hist else "双路径精算预测锚点",
            }

        # Deterministically interpolate intermediate forecast years between consecutive anchors
        for i in range(len(anchor_years) - 1):
            y0, y1 = anchor_years[i], anchor_years[i + 1]
            span = y1 - y0
            if span < 2 or horizon_map.get(y1, "forecast") == "historical":
                continue
            p0, p1 = points_map[y0], points_map[y1]

            def _interp_val(a: Optional[float], b: Optional[float], frac: float) -> Optional[float]:
                if a is None or b is None:
                    return None
                if a > 0 and b > 0:
                    return a * math.pow(b / a, frac)
                return a + (b - a) * frac

            for y in range(y0 + 1, y1):
                if y in points_map:
                    continue
                frac = (y - y0) / float(span)
                points_map[y] = {
                    "year": y,
                    "label": f"{y}E",
                    "point_type": "forecast_interp",
                    "value": _interp_val(p0["value"], p1["value"], frac),
                    "lower": _interp_val(p0["lower"], p1["lower"], frac),
                    "upper": _interp_val(p0["upper"], p1["upper"], frac),
                    "path_a": _interp_val(p0["path_a"], p1["path_a"], frac),
                    "path_b": _interp_val(p0["path_b"], p1["path_b"], frac),
                    "note": f"基于 {y0}→{y1} 双路径复合轨迹确定性展开",
                }

        ordered_pts = [points_map[y] for y in sorted(points_map.keys())]
        # Compute Historical CAGR & Forecast CAGR
        hist_pts = [p for p in ordered_pts if p["point_type"] in ("historical_ref", "historical_anchor")]
        hist_anchor = next((p for p in reversed(ordered_pts) if p["point_type"] == "historical_anchor"), None)
        fcst_anchor = next((p for p in reversed(ordered_pts) if p["point_type"] == "forecast_anchor"), None)

        hist_cagr = None
        hist_cagr_span = ""
        if len(hist_pts) >= 2 and hist_pts[0]["value"] > 0 and hist_pts[-1]["value"] > 0:
            dy = hist_pts[-1]["year"] - hist_pts[0]["year"]
            if dy > 0:
                hist_cagr = math.pow(hist_pts[-1]["value"] / hist_pts[0]["value"], 1.0 / dy) - 1.0
                hist_cagr_span = f"{hist_pts[0]['year']}–{hist_pts[-1]['year']}A"

        fcst_cagr = None
        fcst_cagr_span = ""
        if hist_anchor and fcst_anchor and hist_anchor["value"] > 0 and fcst_anchor["value"] > 0:
            dy = fcst_anchor["year"] - hist_anchor["year"]
            if dy > 0:
                fcst_cagr = math.pow(fcst_anchor["value"] / hist_anchor["value"], 1.0 / dy) - 1.0
                fcst_cagr_span = f"{hist_anchor['year']}A–{fcst_anchor['year']}E"

        out[meas] = {
            "measurement": meas,
            "measurement_label": "市场金额" if meas == "value" else "物理销量/规模",
            "unit": unit,
            "historical_source_note": h_source_note,
            "historical_evidence_ids": h_ev_ids,
            "historical_cagr": hist_cagr,
            "historical_cagr_span": hist_cagr_span,
            "forecast_cagr": fcst_cagr,
            "forecast_cagr_span": fcst_cagr_span,
            "points": ordered_pts,
        }
    return out


def _clean_table_label(label: str) -> str:
    """Produce concise sell-side research row labels without year prefixes or machine suffixes."""
    s = str(label or "").strip()
    # Keep 年初/年末 while stripping the 4-digit year before them
    s = re.sub(r"^\d{4}(?=年[初末])", "", s)
    # Strip leading single-year or year-range prefixes like 2025年 / 2025–2030年 / 2025-2030年
    s = re.sub(r"^\d{4}(?:[–\-~]\d{4})?年(?![初末])", "", s)
    # Strip verbose methodology / path parentheticals while preserving meaningful short tags like (BEV)
    noise_tags = [
        r"（路径[AB]）",
        r"（复合增速外推）",
        r"（国际类比折算）",
        r"（挪威类比折算）",
        r"（趋势推演）",
        r"（代理推算）",
        r"（海外终局标杆）",
        r"（同源驱动存量与当年净增）",
        r"（车龄队列口径）",
        r"（BEV\s*\+\s*PHEV/REEV）",
        r"（\d{4}年[末初]）",
    ]
    for pat in noise_tags:
        s = re.sub(pat, "", s)
    return s.strip() or str(label or "")


def _clean_method_subtitle(path_name: str) -> str:
    s = str(path_name or "").strip()
    s = re.sub(r"^路径\s*[AB]\s*[：:]\s*", "", s)
    return s.strip() or str(path_name or "")


def _infer_row_decimals(kind: str, unit: str, values: Dict[str, Optional[float]]) -> int:
    if kind == "yoy" or is_percent_unit(unit):
        return 1
    u = str(unit or "").strip()
    if any(k in u for k in ("万元", "元/", "倍", "系数")):
        return 2
    nums = [abs(v) for v in values.values() if v is not None and math.isfinite(v)]
    if nums and max(nums) < 100 and any(abs(v - round(v, 1)) > 1e-6 for v in nums):
        return 2
    return 1


def fmt_table_num(v: Optional[float], kind: str, unit: str, decimals: int) -> str:
    if v is None or not math.isfinite(v):
        return "—"
    if kind == "yoy":
        sgn = "+" if v > 0 else ""
        return f"{sgn}{v * 100:.{decimals}f}%"
    if is_percent_unit(unit):
        return f"{v * 100:.{decimals}f}%"
    return f"{v:,.{decimals}f}"


def _parse_cagr_call(expr: str) -> Optional[Tuple[ast.AST, ast.AST, ast.AST]]:
    try:
        t_ast = parse_dsl_ast(str(expr or ""))
        body = t_ast.body if isinstance(t_ast, ast.Expression) else t_ast
        if isinstance(body, ast.Call) and isinstance(body.func, ast.Name) and body.func.id == "cagr_project" and len(body.args) == 3:
            return body.args[0], body.args[1], body.args[2]
    except FormulaError:
        pass
    return None


def _has_any_cagr_call(tree: ast.AST) -> bool:
    for sub in ast.walk(tree):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "cagr_project" and len(sub.args) == 3:
            return True
    return False


def _eval_dsl_ast_shifted(tree: ast.AST, env: Dict[str, float], cagr_shift: float = 0.0) -> float:
    """Evaluate a validated DSL AST while shifting every cagr_project(b, r, n) exponent to max(0, n - cagr_shift)."""
    if cagr_shift <= 0.0:
        return eval_dsl_ast(tree, env)

    def _ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise FormulaError(f"未定义变量 `{node.id}`")
            return float(env[node.id])
        if isinstance(node, ast.UnaryOp):
            v = _ev(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +v
            if isinstance(node.op, ast.USub):
                return -v
            raise FormulaError("不支持的一元运算符")
        if isinstance(node, ast.BinOp):
            l = _ev(node.left)
            r = _ev(node.right)
            if isinstance(node.op, ast.Add):
                res = l + r
            elif isinstance(node.op, ast.Sub):
                res = l - r
            elif isinstance(node.op, ast.Mult):
                res = l * r
            elif isinstance(node.op, ast.Div):
                if abs(r) < 1e-15:
                    raise FormulaError("除零错误")
                res = l / r
            else:
                raise FormulaError("不支持的二元运算符")
            if not math.isfinite(res):
                raise FormulaError("计算结果非有限数值")
            return float(res)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            args = [_ev(a) for a in node.args]
            if fn == "cagr_project":
                step_exp = max(0.0, args[2] - float(cagr_shift))
                res = args[0] * math.pow(1.0 + args[1], step_exp)
            elif fn == "pow":
                res = math.pow(args[0], args[1])
            elif fn == "sum":
                res = sum(args)
            elif fn == "min":
                res = min(args)
            elif fn == "max":
                res = max(args)
            else:
                raise FormulaError(f"禁止调用函数 `{fn}`")
            if not math.isfinite(res):
                raise FormulaError(f"函数 `{fn}` 结果非有限数值")
            return float(res)
        raise FormulaError(f"非法 AST 节点: {type(node).__name__}")

    return _ev(tree)


def _eval_path_forecast_years(
    cm: CompiledModel,
    base_env: Dict[str, float],
    pid: str,
    hist_yr: int,
    fcst_yr: int,
    hist_out_id: Optional[str] = None,
) -> Tuple[Dict[int, Dict[str, float]], Dict[str, Optional[str]]]:
    """
    Deterministically evaluate every assumption & reachable node in `pid` for each forecast
    year y in [hist_yr+1 .. fcst_yr], guaranteeing exact column closure (`0.00e+00`),
    supporting upstream cross-path node chains (e.g. volume->value or TAM->SAM),
    node/assumption `baseline_ref`/`baseline_value`, and both top-level & nested `cagr_project`.
    """
    p_nodes_raw = cm.paths[pid].get("nodes") or []
    p_out = get_path_output_node_id(cm.paths[pid])

    # Collect all reachable nodes in topological order (parity with JS evalPathForecastYearsJS)
    p_nodes: List[Dict[str, Any]] = []
    eval_node_set: set = set()
    visited_topo: set = set()

    def _collect_topo(nid: Optional[str]) -> None:
        if not nid or nid in visited_topo or nid not in cm.nodes:
            return
        visited_topo.add(nid)
        for dep in cm.node_deps.get(nid, []):
            if dep in cm.nodes:
                _collect_topo(dep)
        p_nodes.append(cm.nodes[nid])
        eval_node_set.add(nid)

    if p_out:
        _collect_topo(p_out)
    for n in p_nodes_raw:
        nid = str(n["id"])
        if nid not in eval_node_set:
            _collect_topo(nid)

    baseline_ref_map: Dict[str, Optional[str]] = {}
    for n in p_nodes:
        nid = str(n["id"])
        bref = str(n.get("baseline_ref") or "").strip() or None
        if not bref:
            if nid == p_out and hist_out_id and fcst_yr != hist_yr:
                bref = hist_out_id
            else:
                cargs = _parse_cagr_call(str(n.get("expr") or ""))
                if cargs and isinstance(cargs[0], ast.Name):
                    bref = cargs[0].id
        baseline_ref_map[nid] = bref

    span = max(fcst_yr - hist_yr, 1)
    year_envs: Dict[int, Dict[str, float]] = {}
    if fcst_yr <= hist_yr:
        return year_envs, baseline_ref_map

    for y in range(hist_yr + 1, fcst_yr + 1):
        t = y - hist_yr
        frac = t / float(span)
        cagr_shift = float(span - t)
        env_y: Dict[str, float] = dict(base_env)

        # Step 1: Smoothly evolve assumptions that declare baseline_ref or baseline_value
        if y < fcst_yr:
            for aid, a in cm.assumptions.items():
                abref = str(a.get("baseline_ref") or "").strip() or None
                abval = a.get("baseline_value")
                v0: Optional[float] = None
                if abref and abref in base_env:
                    v0 = float(base_env[abref])
                elif isinstance(abval, (int, float)) and not isinstance(abval, bool):
                    v0 = float(abval)
                if v0 is not None:
                    v1 = float(base_env[aid])
                    if is_percent_unit(str(a.get("unit") or "")) or v0 <= 0 or v1 <= 0:
                        env_y[aid] = v0 + (v1 - v0) * frac
                    else:
                        env_y[aid] = v0 * math.pow(v1 / v0, frac)

        # Step 2: Evaluate reachable nodes in topological order
        for n in p_nodes:
            nid = str(n["id"])
            if y == fcst_yr:
                env_y[nid] = base_env[nid]
                continue
            expr = str(n.get("expr") or "")
            deps = cm.node_deps.get(nid, [])
            has_p_child = any(d in eval_node_set for d in deps)
            has_varied_dep = any(abs(env_y.get(d, 0.0) - base_env.get(d, 0.0)) > 1e-12 for d in deps)
            bref = baseline_ref_map.get(nid)

            cargs = _parse_cagr_call(expr)
            if cargs is not None:
                v_base = eval_dsl_ast(ast.Expression(body=cargs[0]), env_y)
                v_rate = eval_dsl_ast(ast.Expression(body=cargs[1]), env_y)
                v_n = eval_dsl_ast(ast.Expression(body=cargs[2]), env_y)
                step_exp = max(0.0, v_n - cagr_shift)
                env_y[nid] = v_base * math.pow(1.0 + v_rate, step_exp)
            elif _has_any_cagr_call(cm.node_ast[nid]):
                env_y[nid] = _eval_dsl_ast_shifted(cm.node_ast[nid], env_y, cagr_shift)
            elif has_p_child or has_varied_dep:
                env_y[nid] = eval_dsl_ast(cm.node_ast[nid], env_y)
            elif bref and bref in base_env:
                v0 = float(base_env[bref])
                v1 = float(base_env[nid])
                if is_percent_unit(str(n.get("unit") or "")) or v0 <= 0 or v1 <= 0:
                    env_y[nid] = v0 + (v1 - v0) * frac
                else:
                    env_y[nid] = v0 * math.pow(v1 / v0, frac)
            else:
                env_y[nid] = eval_dsl_ast(cm.node_ast[nid], env_y)

        year_envs[y] = env_y

    return year_envs, baseline_ref_map


def _build_driver_matrix(
    model: Dict[str, Any],
    cm: CompiledModel,
    base_env: Dict[str, float],
    computed_paths: Dict[str, Dict[str, Any]],
    comparisons: List[Dict[str, Any]],
    horizon_map: Dict[int, str],
) -> Optional[Dict[str, Any]]:
    """
    Build the Sell-Side Equity Research Twin-Table Driver Matrix (Scheme A2):
      - Table 1 (Main Path): Full multi-year timeline (historical actuals + forecast years),
        strict pre-order L0 -> L1 -> L2 default expanded, L2 -> L3 inline collapsible,
        plus bottom 2-row cross-verification summary across baseline & forecast years.
      - Table 2 (Verification Path, Scheme A2): Forecast-years-only (e.g. 2026E–2030E),
        ZERO historical blank columns, strict pre-order L0 -> L1 -> L2 default expanded,
        L2 -> L3 inline collapsible, exact per-year formula closure + primary comparison footer.
    """
    pref_comps = [c for c in comparisons if c.get("measurement") == "value"] or comparisons
    if not pref_comps:
        return None

    by_year: Dict[int, Dict[str, Any]] = {}
    for c in pref_comps:
        yr = int(c["year"])
        if yr not in by_year or c["tier"] in ("ACTUAL", "TAM"):
            by_year[yr] = c

    anchor_years = sorted(by_year.keys())
    hist_yr = next((y for y in reversed(anchor_years) if horizon_map.get(y) == "historical"), anchor_years[0])
    fcst_yr = next((y for y in reversed(anchor_years) if horizon_map.get(y) == "forecast"), anchor_years[-1])

    hist_comp = by_year[hist_yr]
    fcst_comp = by_year[fcst_yr]

    fcst_pid = (fcst_comp.get("adopted") or {}).get("primary_path") or fcst_comp["path_a_id"]
    if fcst_pid not in cm.paths:
        fcst_pid = fcst_comp["path_a_id"]
    hist_pid = (hist_comp.get("adopted") or {}).get("primary_path") or hist_comp["path_a_id"]
    if hist_pid not in cm.paths:
        hist_pid = hist_comp["path_a_id"]

    fcst_out = get_path_output_node_id(cm.paths[fcst_pid])
    hist_out = get_path_output_node_id(cm.paths[hist_pid])
    if not fcst_out:
        return None

    # Resolve verification (peer) path IDs for forecast & historical anchors
    peer_fcst_pid: Optional[str] = None
    if fcst_comp.get("path_b_id"):
        peer_fcst_pid = fcst_comp["path_b_id"] if fcst_pid == fcst_comp["path_a_id"] else fcst_comp["path_a_id"]
    peer_hist_pid: Optional[str] = None
    if hist_comp.get("path_b_id"):
        peer_hist_pid = hist_comp["path_b_id"] if hist_pid == hist_comp["path_a_id"] else hist_comp["path_a_id"]
    peer_hist_out = get_path_output_node_id(cm.paths[peer_hist_pid]) if peer_hist_pid else None

    # Read historical_series.metrics
    raw_hist = model.get("historical_series") or {}
    hist_metrics: Dict[str, Dict[int, float]] = {}
    hist_years: List[int] = []
    hist_source_note = str(raw_hist.get("source_note") or "")
    if isinstance(raw_hist, dict):
        if isinstance(raw_hist.get("years"), list):
            hist_years = [int(y) for y in raw_hist["years"] if isinstance(y, int) and int(y) < hist_yr]
        if isinstance(raw_hist.get("metrics"), dict):
            for mid, ymap in raw_hist["metrics"].items():
                if isinstance(ymap, dict):
                    clean_m: Dict[int, float] = {}
                    for ky, kv in ymap.items():
                        try:
                            yi = int(ky)
                            clean_m[yi] = float(kv)
                            if yi < hist_yr and yi not in hist_years:
                                hist_years.append(yi)
                        except (TypeError, ValueError):
                            continue
                    hist_metrics[str(mid)] = clean_m
    hist_years = sorted(set(hist_years))

    columns: List[Dict[str, Any]] = []
    for y in hist_years:
        columns.append({"year": y, "label": f"{y}A", "col_type": "historical_ref"})
    columns.append({"year": hist_yr, "label": f"{hist_yr}A★", "col_type": "historical_anchor"})
    fcst_columns: List[Dict[str, Any]] = []
    if fcst_yr > hist_yr:
        for y in range(hist_yr + 1, fcst_yr):
            col_obj = {"year": y, "label": f"{y}E", "col_type": "forecast_interp"}
            columns.append(col_obj)
            fcst_columns.append(col_obj)
        anc_col = {"year": fcst_yr, "label": f"{fcst_yr}E★", "col_type": "forecast_anchor"}
        columns.append(anc_col)
        fcst_columns.append(anc_col)

    # Evaluate per-year environments for Main Path & Verification Path
    main_envs, main_bref_map = _eval_path_forecast_years(cm, base_env, fcst_pid, hist_yr, fcst_yr, hist_out)
    peer_envs: Dict[int, Dict[str, float]] = {}
    peer_bref_map: Dict[str, Optional[str]] = {}
    if peer_fcst_pid and fcst_yr > hist_yr:
        peer_envs, peer_bref_map = _eval_path_forecast_years(cm, base_env, peer_fcst_pid, hist_yr, fcst_yr, peer_hist_out)

    def _linked_meta(var_id: str, bref: Optional[str]) -> Tuple[List[str], List[str]]:
        asmps: List[str] = []
        evs: List[str] = []
        ids_to_scan = [var_id] + ([bref] if bref and bref != var_id else [])
        for target_id in ids_to_scan:
            if target_id in cm.nodes:
                for aid in cm.reachable_leaves(target_id):
                    if aid not in asmps:
                        asmps.append(aid)
            elif target_id in cm.assumptions:
                if target_id not in asmps:
                    asmps.append(target_id)
        for aid in asmps:
            for eid in (cm.assumptions.get(aid) or {}).get("evidence_ids") or []:
                es = str(eid)
                if es not in evs:
                    evs.append(es)
        return asmps, evs

    def _build_table_rows(
        pid: str,
        tbl_prefix: str,
        tbl_cols: List[Dict[str, Any]],
        yr_envs: Dict[int, Dict[str, float]],
        bref_map: Dict[str, Optional[str]],
        prior_yoy_anchor: Optional[Tuple[int, float]] = None,
        max_depth: int = 3,
    ) -> List[Dict[str, Any]]:
        p_out_id = get_path_output_node_id(cm.paths[pid])
        if not p_out_id:
            return []
        p_node_set = {str(n["id"]) for n in (cm.paths[pid].get("nodes") or [])}
        rows_out: List[Dict[str, Any]] = []

        has_hist_anchor_col = any(c["col_type"] == "historical_anchor" for c in tbl_cols)
        def _walk(
            var_id: str,
            level: int,
            parent_key: Optional[str],
            parent_node_id: Optional[str],
            parent_cagr_role: Optional[str],
        ) -> None:
            if level > max_depth:
                return
            rkey = f"{tbl_prefix}::{var_id}" if parent_key is None else f"{parent_key}__{var_id}"

            if var_id in cm.nodes:
                node = cm.nodes[var_id]
                deps = cm.node_deps.get(var_id, [])
                bref = bref_map.get(var_id)
                unit = str(node.get("unit") or "")
                cargs = _parse_cagr_call(str(node.get("expr") or ""))
                is_cagr = cargs is not None
                cagr_base_id = cargs[0].id if (cargs and isinstance(cargs[0], ast.Name)) else None
                cagr_rate_id = cargs[1].id if (cargs and isinstance(cargs[1], ast.Name)) else None

                # Filter children: at L1 cagr_project, skip redundant base echo row when base == baseline_ref
                eff_deps: List[Tuple[str, Optional[str]]] = []
                for dep in deps:
                    role: Optional[str] = None
                    if is_cagr:
                        if dep == cagr_base_id:
                            role = "cagr_base"
                            if level == 1 and bref and dep == bref:
                                continue
                        elif dep == cagr_rate_id:
                            role = "cagr_rate"
                    eff_deps.append((dep, role))

                vals: Dict[str, Optional[float]] = {}
                for col in tbl_cols:
                    y = col["year"]
                    if col["col_type"] == "historical_ref":
                        v = None
                        if bref and bref in hist_metrics and y in hist_metrics[bref]:
                            v = hist_metrics[bref][y]
                        elif var_id in hist_metrics and y in hist_metrics[var_id]:
                            v = hist_metrics[var_id][y]
                        vals[str(y)] = v
                    elif col["col_type"] == "historical_anchor":
                        vals[str(y)] = base_env[bref] if (bref and bref in base_env) else (base_env[var_id] if fcst_yr == hist_yr else None)
                    else:
                        vals[str(y)] = yr_envs.get(y, {}).get(var_id, base_env[var_id])

                asmps, evs = _linked_meta(var_id, bref if has_hist_anchor_col else None)
                soft_asmps = [a for a in asmps if cm.assumptions[a].get("range") is not None]
                primary_tuner = soft_asmps[0] if soft_asmps else (asmps[0] if asmps else None)
                # Direct leaf placeholder flag (only highlight on leaf-bearing node or assumption)
                direct_ph = any(
                    d in cm.assumptions and (cm.assumptions[d].get("needs_research") is True or str(cm.assumptions[d].get("derivation_type")) == "placeholder")
                    for d in deps
                )
                has_children = bool(eff_deps) and level < max_depth
                decs = _infer_row_decimals("node", unit, vals)

                rows_out.append(
                    {
                        "row_key": rkey,
                        "row_id": var_id,
                        "kind": "node",
                        "level": level,
                        "parent_key": parent_key,
                        "has_children": has_children,
                        "collapsed_children": has_children and (level >= 2),
                        "default_visible": level <= 2,
                        "label": _clean_table_label(str(node.get("label") or var_id)),
                        "full_label": re.sub(r"（路径[AB]）", "", str(node.get("label") or var_id)).strip(),
                        "unit": unit,
                        "decimals": decs,
                        "has_placeholder": direct_ph and not has_children,
                        "baseline_ref": bref,
                        "primary_assumption_id": primary_tuner,
                        "linked_assumptions": asmps,
                        "linked_evidences": evs,
                        "values": vals,
                    }
                )

                # YoY row immediately below L0 output
                if level == 0:
                    yoy_vals: Dict[str, Optional[float]] = {}
                    prev_y_val: Optional[float] = prior_yoy_anchor[1] if prior_yoy_anchor else None
                    prev_y_num: Optional[int] = prior_yoy_anchor[0] if prior_yoy_anchor else None
                    for col in tbl_cols:
                        y = col["year"]
                        cur_v = vals.get(str(y))
                        if cur_v is not None and prev_y_val is not None and prev_y_num == y - 1 and abs(prev_y_val) > 1e-12:
                            yoy_vals[str(y)] = (cur_v - prev_y_val) / abs(prev_y_val)
                        else:
                            yoy_vals[str(y)] = None
                        prev_y_val = cur_v
                        prev_y_num = y
                    rows_out.append(
                        {
                            "row_key": f"{rkey}__yoy",
                            "row_id": f"{var_id}__yoy",
                            "kind": "yoy",
                            "level": 0,
                            "parent_key": rkey,
                            "has_children": False,
                            "collapsed_children": False,
                            "default_visible": True,
                            "label": "同比增速 (YoY)",
                            "full_label": "同比增速 (YoY)",
                            "unit": "比例",
                            "decimals": 1,
                            "has_placeholder": False,
                            "baseline_ref": None,
                            "primary_assumption_id": None,
                            "linked_assumptions": [],
                            "linked_evidences": [],
                            "values": yoy_vals,
                        }
                    )

                for dep, role in eff_deps:
                    _walk(dep, level + 1, rkey, var_id, role)

            elif var_id in cm.assumptions:
                a = cm.assumptions[var_id]
                abref = str(a.get("baseline_ref") or "").strip() or None
                asmps, evs = _linked_meta(var_id, abref if has_hist_anchor_col else None)
                unit = str(a.get("unit") or "")
                abval = a.get("baseline_value")
                has_asmp_base = (abref is not None and abref in base_env) or (isinstance(abval, (int, float)) and not isinstance(abval, bool))

                # Determine whether parent node is an endpoint-only analogy/interpolated node (no child nodes & no varied assumption deps)
                parent_is_endpoint_interp = False
                if parent_node_id and parent_node_id in cm.nodes and parent_cagr_role is None:
                    pdeps = cm.node_deps.get(parent_node_id, [])
                    p_has_child_node = any(d in p_node_set for d in pdeps)
                    p_has_varied = any(
                        (d in cm.assumptions) and (
                            (str(cm.assumptions[d].get("baseline_ref") or "") in base_env)
                            or isinstance(cm.assumptions[d].get("baseline_value"), (int, float))
                        )
                        for d in pdeps
                    )
                    if (not p_has_child_node) and (not p_has_varied) and bref_map.get(parent_node_id):
                        parent_is_endpoint_interp = True

                vals = {}
                for col in tbl_cols:
                    y = col["year"]
                    ct = col["col_type"]
                    if parent_cagr_role == "cagr_base":
                        if ct == "historical_ref":
                            vals[str(y)] = hist_metrics.get(var_id, {}).get(y)
                        elif ct == "historical_anchor":
                            vals[str(y)] = base_env[var_id]
                        else:
                            vals[str(y)] = None
                    elif parent_cagr_role == "cagr_rate":
                        if ct in ("forecast_interp", "forecast_anchor"):
                            vals[str(y)] = yr_envs.get(y, {}).get(var_id, base_env[var_id])
                        else:
                            vals[str(y)] = None
                    elif parent_is_endpoint_interp:
                        if ct == "forecast_anchor":
                            vals[str(y)] = base_env[var_id]
                        elif ct == "historical_anchor" and f"_{hist_yr}" in var_id:
                            vals[str(y)] = base_env[var_id]
                        else:
                            vals[str(y)] = None
                    else:
                        if ct in ("forecast_interp", "forecast_anchor"):
                            vals[str(y)] = yr_envs.get(y, {}).get(var_id, base_env[var_id])
                        elif ct == "historical_anchor":
                            if abref and abref in base_env:
                                vals[str(y)] = base_env[abref]
                            elif isinstance(abval, (int, float)) and not isinstance(abval, bool):
                                vals[str(y)] = float(abval)
                            elif f"_{hist_yr}" in var_id:
                                vals[str(y)] = base_env[var_id]
                            else:
                                vals[str(y)] = None
                        else:
                            if abref and abref in hist_metrics and y in hist_metrics[abref]:
                                vals[str(y)] = hist_metrics[abref][y]
                            elif has_asmp_base and var_id in hist_metrics and y in hist_metrics[var_id]:
                                vals[str(y)] = hist_metrics[var_id][y]
                            else:
                                vals[str(y)] = None

                is_ph = a.get("needs_research") is True or str(a.get("derivation_type")) == "placeholder"
                decs = _infer_row_decimals("assumption", unit, vals)
                rows_out.append(
                    {
                        "row_key": rkey,
                        "row_id": var_id,
                        "kind": "assumption",
                        "level": level,
                        "parent_key": parent_key,
                        "has_children": False,
                        "collapsed_children": False,
                        "default_visible": level <= 2,
                        "label": _clean_table_label(str(a.get("label") or var_id)),
                        "full_label": str(a.get("label") or var_id),
                        "unit": unit,
                        "decimals": decs,
                        "has_placeholder": is_ph,
                        "baseline_ref": abref,
                        "primary_assumption_id": var_id,
                        "linked_assumptions": asmps,
                        "linked_evidences": evs,
                        "values": vals,
                    }
                )

        _walk(p_out_id, 0, None, None, None)
        return rows_out

    main_rows = _build_table_rows(fcst_pid, "main", columns, main_envs, main_bref_map, prior_yoy_anchor=None, max_depth=3)

    # Build peer_by_year across BOTH baseline anchor (if verified) AND every forecast year (2026E–2030E)
    t_green, t_red = fcst_comp.get("thresholds") or [0.20, 0.50]
    peer_by_year: Dict[str, Dict[str, Any]] = {}
    main_l0_vals = main_rows[0]["values"] if main_rows else {}

    if peer_hist_pid and peer_hist_out:
        v_main_h = computed_paths[hist_pid]["base_value"]
        v_peer_h = computed_paths[peer_hist_pid]["base_value"]
        peer_by_year[str(hist_yr)] = {
            "year": hist_yr,
            "is_anchor": True,
            "scope_key": hist_comp["scope_key"],
            "tier_label": hist_comp.get("tier_label") or hist_comp["tier"],
            "peer_path_id": peer_hist_pid,
            "peer_path_subtitle": _clean_method_subtitle(computed_paths[peer_hist_pid]["name"]),
            "peer_value": v_peer_h,
            "main_value": v_main_h,
            "signed_diff": v_peer_h - v_main_h,
            "divergence": hist_comp["divergence"],
            "light": hist_comp["light"],
            "unit": hist_comp["unit"],
        }

    peer_fcst_out = get_path_output_node_id(cm.paths[peer_fcst_pid]) if peer_fcst_pid else None
    if peer_fcst_pid and peer_fcst_out and fcst_columns:
        for col in fcst_columns:
            y = col["year"]
            v_main = main_l0_vals.get(str(y))
            v_peer = peer_envs.get(y, {}).get(peer_fcst_out, base_env[peer_fcst_out])
            if v_main is None:
                continue
            div = _divergence_rate(v_main, v_peer)
            light = "green" if div <= t_green else ("yellow" if div <= t_red else "red")
            peer_by_year[str(y)] = {
                "year": y,
                "is_anchor": y == fcst_yr,
                "scope_key": fcst_comp["scope_key"],
                "tier_label": fcst_comp.get("tier_label") or fcst_comp["tier"],
                "peer_path_id": peer_fcst_pid,
                "peer_path_subtitle": _clean_method_subtitle(computed_paths[peer_fcst_pid]["name"]),
                "peer_value": v_peer,
                "main_value": v_main,
                "signed_diff": v_peer - v_main,
                "divergence": div if math.isfinite(div) else None,
                "light": light,
                "unit": fcst_comp["unit"],
            }

    # Build Scheme A2 Table 2 (Verification Path — Forecast Years Only, ZERO Blank Columns!)
    verification_table: Optional[Dict[str, Any]] = None
    if peer_fcst_pid and peer_fcst_out and fcst_columns:
        prior_peer_anchor: Optional[Tuple[int, float]] = None
        if peer_hist_pid and peer_hist_out:
            prior_peer_anchor = (hist_yr, computed_paths[peer_hist_pid]["base_value"])
        elif hist_pid and hist_pid in computed_paths:
            prior_peer_anchor = (hist_yr, computed_paths[hist_pid]["base_value"])
        ver_rows = _build_table_rows(
            peer_fcst_pid,
            "peer",
            fcst_columns,
            peer_envs,
            peer_bref_map,
            prior_yoy_anchor=prior_peer_anchor,
            max_depth=3,
        )
        verification_table = {
            "path_id": peer_fcst_pid,
            "path_subtitle": _clean_method_subtitle(computed_paths[peer_fcst_pid]["name"]),
            "unit": computed_paths[peer_fcst_pid]["unit"],
            "columns": fcst_columns,
            "rows": ver_rows,
            "baseline_year_audit": peer_by_year.get(str(hist_yr)),
        }

    return {
        "primary_forecast_path_id": fcst_pid,
        "primary_forecast_path_name": computed_paths[fcst_pid]["name"],
        "primary_forecast_path_subtitle": _clean_method_subtitle(computed_paths[fcst_pid]["name"]),
        "primary_historical_path_id": hist_pid,
        "historical_year": hist_yr,
        "forecast_year": fcst_yr,
        "unit": computed_paths[fcst_pid]["unit"],
        "historical_source_note": hist_source_note,
        "columns": columns,
        "rows": main_rows,
        "peer_by_year": peer_by_year,
        "verification_table": verification_table,
    }


def _build_multi_scenario_hints(
    model: Dict[str, Any],
    computed_paths: Dict[str, Dict[str, Any]],
    comparisons: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    scope = model.get("market_scope") or {}
    geo = (scope.get("geography") or {}).get("scope") or "目标区域"
    prod = scope.get("product_boundary") or "目标品类"
    cnode = (scope.get("chain_node") or {}).get("domain_label") or "约定节点口径"

    # Prefer value measurement over volume when measurement_type == "both"
    pref_comps = [c for c in comparisons if c.get("measurement") == "value"] or comparisons

    # Prefer SAM/ACTUAL_SEGMENT if present, else ACTUAL/TAM
    by_tier: Dict[str, List[Dict[str, Any]]] = {"ACTUAL": [], "ACTUAL_SEGMENT": [], "TAM": [], "SAM": [], "SOM": []}
    for c in pref_comps:
        by_tier.setdefault(c["tier"], []).append(c)

    primary_comp = (by_tier["SAM"] or by_tier["ACTUAL_SEGMENT"] or by_tier["ACTUAL"] or by_tier["TAM"] or pref_comps)[0] if pref_comps else None
    if primary_comp is None:
        return []

    def _top_assumptions_text(comp: Dict[str, Any]) -> str:
        pid = comp["adopted"].get("primary_path") or comp["path_a_id"]
        sens = (computed_paths.get(pid) or {}).get("sensitivity") or []
        top2 = [f"{s['label']}={fmt_val_unit(s['value'], s['unit'])}" for s in sens[:2]]
        return "、".join(top2) if top2 else "既定核心假设"

    def _method_text(comp: Dict[str, Any]) -> str:
        pa = computed_paths.get(comp["path_a_id"]) or {}
        pb = computed_paths.get(comp["path_b_id"]) if comp.get("path_b_id") else None
        if pb:
            return f"双路径交叉验证（{pa.get('method_label', '')} vs {pb.get('method_label', '')}）"
        return pa.get("method_label", "单路径测算")

    hints: List[Dict[str, Any]] = []
    u = primary_comp["unit"]
    lo = primary_comp["adopted"]["lower_value"]
    hi = primary_comp["adopted"]["upper_value"]
    yr = primary_comp["year"]
    tr = primary_comp.get("tier_label") or primary_comp["tier"]
    is_dual_red = primary_comp["adopted"]["mode"] == "dual_caliber"

    # 1. Internal project approval
    if is_dual_red:
        rec1 = f"优先取口径更严路径下沿：{fmt_num(lo)} {u}（红灯双口径未取均值）"
    else:
        rec1 = f"{yr}年 {tr} 合理区间下限：{fmt_num(lo)} {u}"
    script1 = (
        f"基于{_method_text(primary_comp)}，在『{_top_assumptions_text(primary_comp)}』等核心假设条件下，"
        f"{yr}年{geo}{prod}（{cnode}）{tr} 稳健下限估算为 {fmt_num(lo)} {u}，用于内部立项与 ROI 安全边界评估。"
    )
    hints.append(
        {
            "scenario": "内部立项 / 资源投入评估",
            "recommended_caliber": rec1,
            "tip": "优先取 SAM 或颗粒度更细路径的区间下限，降低过度乐观预期，为 ROI 测算留足安全垫。",
            "copyable_script": script1,
        }
    )

    # 2. External fundraising / upward executive report
    if is_dual_red:
        rec2 = f"双口径并列说明：路径 A {fmt_num(primary_comp['path_a_value'])} {u} vs 路径 B {fmt_num(primary_comp['path_b_value'])} {u}"
        script2 = (
            f"基于{_method_text(primary_comp)}，在『{_top_assumptions_text(primary_comp)}』条件下，"
            f"{yr}年{geo}{prod}（{cnode}）存在实质口径分歧：路径 A 估算 {fmt_num(primary_comp['path_a_value'])} {u}，"
            f"路径 B 估算 {fmt_num(primary_comp['path_b_value'])} {u}（未强行取均值，具体差异见 4 把尺子归因）。"
        )
    else:
        rec2 = f"{yr}年 {tr} 合理区间：{fmt_num(lo)} ~ {fmt_num(hi)} {u}"
        script2 = (
            f"基于{_method_text(primary_comp)}，在『{_top_assumptions_text(primary_comp)}』等核心假设条件下，"
            f"{yr}年{geo}{prod}（{cnode}）{tr} 市场规模合理区间为 {fmt_num(lo)} ~ {fmt_num(hi)} {u}。"
        )
    hints.append(
        {
            "scenario": "对外融资 / 向上汇报",
            "recommended_caliber": rec2,
            "tip": "对外汇报优先呈现合理区间并同步交代双路径逻辑与核心假设，避免被单点精准数字反杀。",
            "copyable_script": script2,
        }
    )

    # 3. Strategic opportunity scan (TAM + SAM/SOM)
    tam_c = by_tier["TAM"][-1] if by_tier["TAM"] else None
    som_c = by_tier["SOM"][0] if by_tier["SOM"] else None
    sam_c = by_tier["SAM"][-1] if by_tier["SAM"] else None
    if tam_c:
        tail_c = som_c or sam_c
        if tail_c:
            rec3 = (
                f"并列看 {tam_c['year']}年 TAM 天花板（{fmt_num(tam_c['adopted']['lower_value'])} ~ {fmt_num(tam_c['adopted']['upper_value'])} {tam_c['unit']}）"
                f" + {tail_c['year']}年 {tail_c['tier']} 可及盘（{fmt_num(tail_c['adopted']['lower_value'])} ~ {fmt_num(tail_c['adopted']['upper_value'])} {tail_c['unit']}）"
            )
            script3 = (
                f"基于{_method_text(tam_c)}，{tam_c['year']}年{geo}{prod}（{cnode}）行业天花板 TAM 约 "
                f"{fmt_num(tam_c['adopted']['lower_value'])} ~ {fmt_num(tam_c['adopted']['upper_value'])} {tam_c['unit']}，"
                f"对应聚焦约束后的 {tail_c['year']}年 {tail_c['tier']} 为 {fmt_num(tail_c['adopted']['lower_value'])} ~ {fmt_num(tail_c['adopted']['upper_value'])} {tail_c['unit']}。"
            )
        else:
            rec3 = f"{tam_c['year']}年 TAM 天花板：{fmt_num(tam_c['adopted']['lower_value'])} ~ {fmt_num(tam_c['adopted']['upper_value'])} {tam_c['unit']}（建议补测 SAM/SOM 落脚可及性）"
            script3 = (
                f"基于{_method_text(tam_c)}，在『{_top_assumptions_text(tam_c)}』条件下，{tam_c['year']}年{geo}{prod}（{cnode}）"
                f"行业总盘 TAM 约为 {fmt_num(tam_c['adopted']['lower_value'])} ~ {fmt_num(tam_c['adopted']['upper_value'])} {tam_c['unit']}（仅作天花板参考）。"
            )
        hints.append(
            {
                "scenario": "战略机会扫描",
                "recommended_caliber": rec3,
                "tip": "TAM 仅看行业天花板，防止只喊大数字显得空洞，应结合 SAM/SOM 落地可及空间。",
                "copyable_script": script3,
            }
        )

    # 4. Short-term business goal breakdown (SOM)
    if som_c:
        rec4 = f"聚焦 {som_c['year']}年 SOM：{fmt_num(som_c['adopted']['lower_value'])} ~ {fmt_num(som_c['adopted']['upper_value'])} {som_c['unit']}"
        script4 = (
            f"基于{_method_text(som_c)}并叠加当前渠道/份额约束（{scope.get('som_constraints') or '既定约束'}），"
            f"{som_c['year']}年{geo}{prod}短期可及目标 SOM 为 {fmt_num(som_c['adopted']['lower_value'])} ~ {fmt_num(som_c['adopted']['upper_value'])} {som_c['unit']}。"
        )
        hints.append(
            {
                "scenario": "短期业务目标拆解",
                "recommended_caliber": rec4,
                "tip": "SOM 直接对应 1~3 年渠道与资源约束下的可落地业绩目标。",
                "copyable_script": script4,
            }
        )
    return hints


# ==============================================================================
# Part 4: Four-Dimensional Version Diff (v{N-1} -> v{N})
# ==============================================================================

def compute_version_diff(
    prev_model: Dict[str, Any],
    curr_model: Dict[str, Any],
    prev_res: Dict[str, Any],
    curr_res: Dict[str, Any],
) -> Dict[str, Any]:
    # 1. Scope changes
    scope_changes: List[Dict[str, Any]] = []
    ps = prev_model.get("market_scope") or {}
    cs = curr_model.get("market_scope") or {}
    all_scope_keys = list(dict.fromkeys(list(ps.keys()) + list(cs.keys())))
    for k in all_scope_keys:
        if ps.get(k) != cs.get(k):
            scope_changes.append({"field": k, "old": ps.get(k), "new": cs.get(k)})

    # 2. Assumption changes
    assumption_changes: List[Dict[str, Any]] = []
    pa = prev_model.get("assumptions") or {}
    ca = curr_model.get("assumptions") or {}
    all_aids = list(dict.fromkeys(list(pa.keys()) + list(ca.keys())))
    changed_numeric_aids: Dict[str, Tuple[float, float]] = {}

    for aid in all_aids:
        old_a = pa.get(aid)
        new_a = ca.get(aid)
        if old_a is None and new_a is not None:
            assumption_changes.append(
                {
                    "assumption_id": aid,
                    "change_type": "added",
                    "label": new_a.get("label", aid),
                    "old_value": None,
                    "new_value": new_a.get("value"),
                    "unit": new_a.get("unit", ""),
                    "derivation_change": f"新增（{DERIVATION_LABELS.get(str(new_a.get('derivation_type')), '')}）",
                    "rationale": new_a.get("rationale", ""),
                }
            )
        elif old_a is not None and new_a is None:
            assumption_changes.append(
                {
                    "assumption_id": aid,
                    "change_type": "removed",
                    "label": old_a.get("label", aid),
                    "old_value": old_a.get("value"),
                    "new_value": None,
                    "unit": old_a.get("unit", ""),
                    "derivation_change": "移除",
                    "rationale": old_a.get("rationale", ""),
                }
            )
        elif old_a is not None and new_a is not None:
            old_v, new_v = float(old_a["value"]), float(new_a["value"])
            old_r, new_r = old_a.get("range"), new_a.get("range")
            old_d, new_d = str(old_a.get("derivation_type")), str(new_a.get("derivation_type"))
            old_rat, new_rat = str(old_a.get("rationale") or ""), str(new_a.get("rationale") or "")
            if abs(old_v - new_v) > 1e-12 or old_r != new_r or old_d != new_d or old_rat != new_rat:
                if abs(old_v - new_v) > 1e-12:
                    changed_numeric_aids[aid] = (old_v, new_v)
                d_chg = (
                    f"{DERIVATION_LABELS.get(old_d, old_d)} → {DERIVATION_LABELS.get(new_d, new_d)}"
                    if old_d != new_d
                    else f"{DERIVATION_LABELS.get(new_d, new_d)}（未变）"
                )
                assumption_changes.append(
                    {
                        "assumption_id": aid,
                        "change_type": "modified",
                        "label": new_a.get("label", aid),
                        "old_value": old_v,
                        "new_value": new_v,
                        "delta_pct": ((new_v - old_v) / abs(old_v)) if abs(old_v) > 1e-12 else None,
                        "old_range": old_r,
                        "new_range": new_r,
                        "unit": new_a.get("unit", ""),
                        "derivation_change": d_chg,
                        "rationale": new_rat,
                    }
                )

    # 3. Evidence & formula changes
    evidence_changes: List[Dict[str, Any]] = []
    pe = prev_model.get("evidences") or {}
    ce = curr_model.get("evidences") or {}
    for eid in dict.fromkeys(list(pe.keys()) + list(ce.keys())):
        if eid not in pe:
            ev = ce[eid]
            evidence_changes.append(
                {
                    "evidence_id": eid,
                    "change_type": "added",
                    "source_name": ev.get("source_name"),
                    "source_tier": ev.get("source_tier"),
                    "metric": ev.get("metric"),
                    "detail": f"新增 {SOURCE_TIER_LABELS.get(str(ev.get('source_tier')).upper(), ev.get('source_tier'))}：{ev.get('source_name')}（{ev.get('metric')}={ev.get('value')}{ev.get('unit')}）",
                }
            )
        elif eid not in ce:
            ev = pe[eid]
            evidence_changes.append(
                {
                    "evidence_id": eid,
                    "change_type": "removed",
                    "source_name": ev.get("source_name"),
                    "source_tier": ev.get("source_tier"),
                    "metric": ev.get("metric"),
                    "detail": f"移除旧证据：{ev.get('source_name')}（{ev.get('metric')}）",
                }
            )
        elif pe[eid] != ce[eid]:
            old_t, new_t = pe[eid].get("source_tier"), ce[eid].get("source_tier")
            tier_txt = f"（来源级别 {old_t} → {new_t}）" if old_t != new_t else ""
            evidence_changes.append(
                {
                    "evidence_id": eid,
                    "change_type": "modified",
                    "source_name": ce[eid].get("source_name"),
                    "source_tier": new_t,
                    "metric": ce[eid].get("metric"),
                    "detail": f"更新证据 `{eid}`{tier_txt}：{pe[eid].get('value')} → {ce[eid].get('value')} {ce[eid].get('unit')}",
                }
            )

    formula_changes: List[Dict[str, Any]] = []
    pp = prev_model.get("paths") or {}
    cp = curr_model.get("paths") or {}
    for pid in dict.fromkeys(list(pp.keys()) + list(cp.keys())):
        if pid not in pp:
            formula_changes.append({"path_id": pid, "change_type": "added", "detail": f"新增路径 `{cp[pid].get('name', pid)}`"})
        elif pid not in cp:
            formula_changes.append({"path_id": pid, "change_type": "removed", "detail": f"移除路径 `{pp[pid].get('name', pid)}`"})
        else:
            old_nodes = {n["id"]: n for n in (pp[pid].get("nodes") or [])}
            new_nodes = {n["id"]: n for n in (cp[pid].get("nodes") or [])}
            for nid in dict.fromkeys(list(old_nodes.keys()) + list(new_nodes.keys())):
                if nid not in old_nodes:
                    formula_changes.append({"path_id": pid, "node_id": nid, "change_type": "node_added", "detail": f"新增公式节点 `{nid}` = `{new_nodes[nid].get('expr')}`"})
                elif nid not in new_nodes:
                    formula_changes.append({"path_id": pid, "node_id": nid, "change_type": "node_removed", "detail": f"移除公式节点 `{nid}`"})
                elif old_nodes[nid].get("expr") != new_nodes[nid].get("expr"):
                    formula_changes.append(
                        {
                            "path_id": pid,
                            "node_id": nid,
                            "change_type": "expr_modified",
                            "detail": f"公式节点 `{nid}`：`{old_nodes[nid].get('expr')}` → `{new_nodes[nid].get('expr')}`",
                        }
                    )

    # 4. Result impact attribution (with per-parameter delta contribution)
    result_impacts: List[Dict[str, Any]] = []
    prev_comp_map = {c["scope_key"]: c for c in prev_res.get("comparisons") or []}
    prev_comp_ym = {(int(c["year"]), str(c.get("measurement") or "value")): c for c in prev_res.get("comparisons") or []}
    curr_cm = CompiledModel(curr_model)
    curr_base_env = curr_cm.eval_all()

    for cc in curr_res.get("comparisons") or []:
        skey = cc["scope_key"]
        pc = prev_comp_map.get(skey) or prev_comp_ym.get((int(cc["year"]), str(cc.get("measurement") or "value")))
        if pc is None:
            continue

        def _delta_obj(old_val: Optional[float], new_val: Optional[float]) -> Dict[str, Any]:
            if old_val is None or new_val is None:
                return {"old": old_val, "new": new_val, "delta": None, "delta_pct": None}
            d = new_val - old_val
            dp = d / abs(old_val) if abs(old_val) > 1e-12 else None
            return {"old": old_val, "new": new_val, "delta": d, "delta_pct": dp}

        # Parameter-level contribution via OAT revert on current model
        param_contribs: List[Dict[str, Any]] = []
        pa_id = cc["path_a_id"]
        pb_id = cc["path_b_id"]
        out_a = curr_res["paths"][pa_id]["output_node_id"]
        out_b = curr_res["paths"][pb_id]["output_node_id"] if pb_id else None
        for aid, (old_v, new_v) in changed_numeric_aids.items():
            try:
                rev_env = curr_cm.eval_all({aid: old_v})
                da = curr_base_env[out_a] - rev_env[out_a]
                db = (curr_base_env[out_b] - rev_env[out_b]) if out_b else 0.0
                if abs(da) > 1e-9 or abs(db) > 1e-9:
                    param_contribs.append(
                        {
                            "assumption_id": aid,
                            "label": str((ca.get(aid) or {}).get("label") or aid),
                            "old_value": old_v,
                            "new_value": new_v,
                            "path_a_contrib": da,
                            "path_b_contrib": db,
                            "max_abs_contrib": max(abs(da), abs(db)),
                        }
                    )
            except FormulaError:
                continue
        param_contribs.sort(key=lambda r: r["max_abs_contrib"], reverse=True)

        result_impacts.append(
            {
                "scope_key": skey,
                "year": cc["year"],
                "tier": cc["tier"],
                "unit": cc["unit"],
                "path_a": _delta_obj(pc.get("path_a_value"), cc.get("path_a_value")),
                "path_b": _delta_obj(pc.get("path_b_value"), cc.get("path_b_value")),
                "old_divergence": pc.get("divergence"),
                "new_divergence": cc.get("divergence"),
                "old_light": pc.get("light"),
                "new_light": cc.get("light"),
                "old_adopted_summary": (pc.get("adopted") or {}).get("summary_text", ""),
                "new_adopted_summary": (cc.get("adopted") or {}).get("summary_text", ""),
                "top_driver": param_contribs[0] if param_contribs else None,
                "parameter_contributions": param_contribs,
            }
        )

    return {
        "prev_version": prev_model.get("version"),
        "curr_version": curr_model.get("version"),
        "scope_changes": scope_changes,
        "assumption_changes": assumption_changes,
        "evidence_changes": evidence_changes,
        "formula_changes": formula_changes,
        "result_impacts": result_impacts,
    }


# ==============================================================================
# Part 5: Audit CLI Output, Markdown Report Renderer & HTML Workbench Compiler
# ==============================================================================

def _clean_node_label(label: str) -> str:
    """Strip technical derivation/path suffixes so report.md matches v5 clean frontend titles."""
    s = str(label or "")
    s = re.sub(r"[（(](?:路径[AB]|国际类比折算|挪威类比折算|类比折算|代理推算)[）)]", "", s)
    return s.strip()


def format_audit_text(res: Dict[str, Any]) -> str:
    lines: List[str] = []
    meta = res["meta"]
    lines.append(f"=== 市场规模测算确定性计算摘要（{meta['title']}｜v{meta['version']} · {meta['status']}） ===")
    lines.append("")

    for comp in res["comparisons"]:
        pa = res["paths"][comp["path_a_id"]]
        tlbl = comp.get("tier_label") or comp["tier"]
        if not comp["path_b_id"]:
            lines.append(f"【{comp['year']}年 {tlbl}（{comp['measurement']}）】 单路径权威实绩基线（不做交叉校验）")
            lines.append(f"  - 主路径（{pa['name']}）：{fmt_num(pa['base_value'])} {pa['unit']}")
            lines.append("")
            continue

        light_str = LIGHT_EMOJI.get(comp["light"], "")
        div_str = fmt_pct(comp["divergence"]) if comp["divergence"] is not None else "N/A"
        t_g, t_r = comp["thresholds"]
        pb = res["paths"][comp["path_b_id"]]
        sgn = "+" if (pb["base_value"] - pa["base_value"]) >= 0 else "−"
        lines.append(
            f"【{comp['year']}年 {tlbl}（{comp['measurement']}）】 {light_str} | "
            f"校验路径相对主路径 {sgn}{div_str}（经验警示线：{fmt_pct(t_g, 0)} / {fmt_pct(t_r, 0)}）"
        )
        lines.append(f"  - 主路径（{pa['name']}）：{fmt_num(pa['base_value'])} {pa['unit']}")
        lines.append(f"  - 校验路径（{pb['name']}）：{fmt_num(pb['base_value'])} {pb['unit']}")
        lines.append(f"  - 绝对差距：{fmt_num(comp['abs_gap'])} {comp['unit']}")

        if comp["light"] in ("yellow", "red"):
            lines.append("  - 差距归因与收敛反演（Top 5）：")
            for idx, r in enumerate(comp["gap_attribution"][:5], 1):
                tgt_txt = f"{fmt_num(r['convergence_target'])}{r['unit']}" if r["convergence_target"] is not None else "无解"
                star = "★ 头号分歧 " if idx == 1 and r["within_range"] else ""
                lines.append(
                    f"    {idx}. {star}{r['path_side']} · {r['label']}（当前 {fmt_num(r['current_value'])}{r['unit']}）"
                    f"→ 覆盖差距 {fmt_pct(r['gap_closure_pct'], 0)}；收敛至绿灯需调至 {tgt_txt}（{r['verdict']}）"
                )
            if comp["trigger_framework_checkup"]:
                lines.append("  - ⚠️ 【触发框架结构 4 项理论体检】所有假设在参考边界内均无法收敛，建议回调 S2 核查框架：")
                for item in comp["framework_checkup_items"]:
                    lines.append(f"    • {item['title']}：{item['question']}")
        else:
            sens = (res["paths"][comp["path_a_id"]].get("sensitivity") or [])[:3]
            if sens:
                lines.append("  - Top 3 敏感假设（主路径）：")
                for idx, s in enumerate(sens, 1):
                    lines.append(
                        f"    {idx}. {s['label']}（当前 {fmt_num(s['value'])}{s['unit']}）："
                        f"+10% 变动影响 {fmt_pct(s['plus_10_pct'])}"
                    )
        lines.append("")

    if res["research_needed"]:
        lines.append(f"【暂无公开一手基准的经验假设（{len(res['research_needed'])} 项，可在工作台直接调参或定向复核）】")
        for item in res["research_needed"]:
            hint_s = f"｜复核建议：{item['research_hint']}" if item.get("research_hint") else ""
            lines.append(f"  - {item['label']}（当前 {fmt_num(item['value'])} {item['unit']}）{hint_s}")
    return "\n".join(lines)


def render_report_md(res: Dict[str, Any], diff: Optional[Dict[str, Any]] = None) -> str:
    meta = res["meta"]
    scope = res["market_scope"]
    geo = scope.get("geography") or {}
    cnode = scope.get("chain_node") or {}
    rulers = res.get("four_rulers_audit") or {}

    horizon_cn = {"historical": "历史基线", "current": "当年", "forecast": "远期预测"}
    meas_cn = {"value": "金额", "volume": "物理量", "both": "量额双算"}
    tier_cn = {
        "ACTUAL": "实际总盘",
        "ACTUAL_SEGMENT": "细分实际盘",
        "TAM": "TAM潜在市场",
        "SAM": "SAM可服务市场",
        "SOM": "SOM可获得市场",
    }
    light_cn = {"green": "绿灯", "yellow": "黄灯", "red": "红灯", "single": "单路径"}

    md: List[str] = []
    md.append(f"# {meta['title']} — 市场规模测算说明（v{meta['version']}）")
    md.append("")
    md.append(
        f"> **版本状态**：`v{meta['version']}` ({meta['status']}) ｜ **项目 ID**：`{meta['project_id']}` ｜ "
        f"**更新时间**：{meta.get('updated_at') or meta['computed_at']} ｜ **唯一事实源**：`model.yaml`（由 `calc.py` 确定性生成）"
    )
    md.append("")

    # Permanent Red Flag Banner if red_flag_override or red pair
    if res.get("any_red_flag"):
        reason = res.get("override_reason") or "双路径存在 >50% 实质分歧，请结合 4 把尺子与差距归因审慎判断，严禁强行取均值。"
        md.append("> [!CAUTION]")
        md.append("> **🔴 红灯分歧永久警示（未洗白留痕）**")
        md.append(f"> 本版本存在双路径偏差超过红灯警示线的情形，经用户显式确认按『`{res['adoption_decision'].get('adoption_mode')}`』模式放行（严禁取均值）。")
        md.append(f"> **分歧与放行说明**：{reason}")
        md.append("")

    # 1. Core Sizing Results & Multi-Year Driver Tables
    md.append("## 一、 核心测算结论与多年驱动表")
    md.append("")
    md.append("| 年份与层级 | 主路径 | 校验路径 | 相对偏差 | 说明 |")
    md.append("| :--- | ---: | ---: | :-: | :--- |")
    multi_meas = len({c.get("measurement") for c in res["comparisons"]}) > 1
    for c in res["comparisons"]:
        pa = res["paths"][c["path_a_id"]]
        pa_txt = f"**{fmt_num(pa['base_value'])} {pa['unit']}**"
        if c["path_b_id"]:
            pb = res["paths"][c["path_b_id"]]
            pb_txt = f"**{fmt_num(pb['base_value'])} {pb['unit']}**"
            sgn = "+" if (pb["base_value"] - pa["base_value"]) >= 0 else "−"
            icon = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(c["light"], "")
            div_txt = f"{icon} {sgn}{fmt_pct(c['divergence'])}"
            note_txt = "预测期双路径独立交叉印证"
        else:
            pb_txt = "—"
            div_txt = "—"
            note_txt = "历史实绩基线（权威源，不做交叉校验）" if c.get("year_type") == "historical" else "单路径测算"
        m_tag = ("（金额）" if c.get("measurement") == "value" else "（物理量）") if multi_meas else ""
        tlbl = c.get("tier_label") or c["tier"]
        md.append(f"| **{c['year']} · {tlbl}{m_tag}** | {pa_txt} | {pb_txt} | {div_txt} | {note_txt} |")
    md.append("")

    # Twin-Table Driver Matrix (Main Path Full Timeline + Verification Path Forecast Only)
    dm = res.get("driver_matrix")
    if dm and len(dm.get("columns") or []) >= 2:
        cols = dm["columns"]
        md.append(f"### 主路径预测总表（{cols[0]['label']}–{cols[-1]['label']}）")
        md.append("")
        md.append(f"> **主路径**：{dm.get('primary_forecast_path_subtitle') or dm['primary_forecast_path_name']}（单位：{dm['unit']}）")
        if dm.get("historical_source_note"):
            md.append(f"> **历史实绩出处**：{dm['historical_source_note']}")
        md.append("")
        hdr_cells = ["指标", "单位"] + [c["label"] for c in cols]
        md.append("| " + " | ".join(hdr_cells) + " |")
        md.append("| :--- | :-: | " + " | ".join(["---:"] * len(cols)) + " |")
        for r in dm["rows"]:
            if not r.get("default_visible"):
                continue
            indent = "　" * (1 if r["kind"] == "yoy" else r["level"])
            clean_lbl = _clean_node_label(r["label"])
            if r["level"] == 0 and r["kind"] == "node":
                name_txt = f"**{clean_lbl}**"
            elif r["level"] == 1:
                name_txt = f"{indent}**{clean_lbl}**"
            else:
                name_txt = f"{indent}{clean_lbl}"
            u_txt = "%" if is_percent_unit(r["unit"]) else r["unit"]
            decs = int(r.get("decimals", 1))
            val_cells = []
            for c in cols:
                v = (r.get("values") or {}).get(str(c["year"]))
                s_val = fmt_table_num(v, r["kind"], r["unit"], decs)
                val_cells.append(f"**{s_val}**" if (r["level"] == 0 and r["kind"] == "node" and v is not None) else s_val)
            md.append("| " + " | ".join([name_txt, u_txt] + val_cells) + " |")

        peer_map = dm.get("peer_by_year") or {}
        if peer_map:
            p_vals = []
            p_diffs = []
            for c in cols:
                py = peer_map.get(str(c["year"]))
                if py:
                    p_vals.append(f"**{fmt_table_num(py['peer_value'], 'node', dm['unit'], 1)}**")
                    icon = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(py["light"], "⚪")
                    sgn = "+" if py["signed_diff"] >= 0 else "−"
                    p_diffs.append(f"{icon} {sgn}{fmt_pct(py['divergence'], 1)}")
                else:
                    p_vals.append("—")
                    p_diffs.append("—")
            md.append("| **校验路径对照** | " + dm["unit"] + " | " + " | ".join(p_vals) + " |")
            md.append("| 　相对主路径偏差 | % | " + " | ".join(p_diffs) + " |")
        md.append("")

        vt = dm.get("verification_table")
        if vt and len(vt.get("columns") or []) >= 1:
            vcols = vt["columns"]
            md.append(f"### 校验路径预测期精算表（{vcols[0]['label']}–{vcols[-1]['label']}）")
            md.append("")
            vt_note = (
                "仅展示预测期独立精算，零历史空白列"
                if vt.get("baseline_year_audit")
                else "仅展示预测期独立精算，零历史空白列；历史基线年直接采信权威实绩，不做双路径交叉校验"
            )
            md.append(f"> **校验路径**：{vt['path_subtitle']}（{vt_note}）")
            md.append("")
            vhdr = ["指标", "单位"] + [c["label"] for c in vcols]
            md.append("| " + " | ".join(vhdr) + " |")
            md.append("| :--- | :-: | " + " | ".join(["---:"] * len(vcols)) + " |")
            for r in vt["rows"]:
                if not r.get("default_visible"):
                    continue
                indent = "　" * (1 if r["kind"] == "yoy" else r["level"])
                clean_lbl = _clean_node_label(r["label"])
                if r["level"] == 0 and r["kind"] == "node":
                    name_txt = f"**{clean_lbl}**"
                elif r["level"] == 1:
                    name_txt = f"{indent}**{clean_lbl}**"
                else:
                    name_txt = f"{indent}{clean_lbl}"
                u_txt = "%" if is_percent_unit(r["unit"]) else r["unit"]
                decs = int(r.get("decimals", 1))
                val_cells = []
                for c in vcols:
                    v = (r.get("values") or {}).get(str(c["year"]))
                    s_val = fmt_table_num(v, r["kind"], r["unit"], decs)
                    val_cells.append(f"**{s_val}**" if (r["level"] == 0 and r["kind"] == "node" and v is not None) else s_val)
                md.append("| " + " | ".join([name_txt, u_txt] + val_cells) + " |")
            m_vals = []
            d_vals = []
            for c in vcols:
                py = peer_map.get(str(c["year"]))
                if py:
                    m_vals.append(fmt_table_num(py["main_value"], "node", vt["unit"], 1))
                    icon = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(py["light"], "⚪")
                    sgn = "+" if py["signed_diff"] >= 0 else "−"
                    d_vals.append(f"{icon} {sgn}{fmt_pct(py['divergence'], 1)}")
                else:
                    m_vals.append("—")
                    d_vals.append("—")
            md.append("| **主路径对照** | " + vt["unit"] + " | " + " | ".join(m_vals) + " |")
            md.append("| 　相对主路径偏差 | % | " + " | ".join(d_vals) + " |")
            md.append("")
    else:
        cseries = res.get("continuous_series") or {}
        has_multi_series = any(len(s.get("points") or []) >= 3 for s in cseries.values())
        if has_multi_series:
            md.append("### 连续年份市场规模走势")
            md.append("")
            for meas_key, sdata in cseries.items():
                pts = sdata.get("points") or []
                if len(pts) < 2:
                    continue
                md.append(f"#### {sdata['measurement_label']}（单位：{sdata['unit']}）")
                md.append("")
                md.append("| 年份 | 实绩 / 预测值 | 说明 |")
                md.append("| :-: | ---: | :--- |")
                for pt in pts:
                    md.append(f"| **{pt['label']}** | {fmt_num(pt['value'])} {sdata['unit']} | {pt.get('note', '')} |")
                md.append("")

    # 2. Locked 6-Dim Scope (4 rulers remain backend process verification, not rendered on result report)
    md.append("## 二、 已锁定的 6 维市场界定口径")
    md.append("")
    md.append("| 维度 | 已锁定口径内容 |")
    md.append("| :--- | :--- |")
    md.append(f"| 1. 品类边界 | {scope.get('product_boundary', '')}（分类依据：{scope.get('taxonomy_basis', '—')}） |")
    cons_txt = "需求/消费维度守恒（含进口、剔出口）" if geo.get("market_conservation", True) else "本土产业产值维度（含出口）"
    md.append(f"| 2. 地域边界 | {geo.get('scope', '')}（{cons_txt}） |")
    th_str = " / ".join(f"{x.get('year')}（{horizon_cn.get(str(x.get('type')), x.get('type'))}）" for x in (scope.get("time_horizon") or []))
    md.append(f"| 3. 时间年份 | {th_str} |")
    raw_mtype = str(scope.get("measurement_type") or "")
    md.append(f"| 4. 量/额口径 | {meas_cn.get(raw_mtype, raw_mtype)} |")
    md.append(f"| 5. 计算节点 | {cnode.get('domain_label', '')} |")
    ytp = normalize_year_tier_plan(scope.get("year_tier_plan"))
    ytp_str = "；".join(f"{yr}: {', '.join(tier_cn.get(t, t) for t in ts)}" for yr, ts in sorted(ytp.items()))
    extra_c = []
    if scope.get("sam_constraints"):
        extra_c.append(f"SAM约束：{scope['sam_constraints']}")
    if scope.get("som_constraints"):
        extra_c.append(f"SOM约束：{scope['som_constraints']}")
    md.append(f"| 6. 目标层级 | {ytp_str}" + (f"（{'；'.join(extra_c)}）" if extra_c else "") + " |")
    md.append("")

    # 3. Logic & Formula Trees
    md.append("## 三、 计算逻辑与公式树")
    md.append("")
    for pid, p in res["paths"].items():
        tlbl = p.get("tier_label") or tier_cn.get(p["target_tier"], p["target_tier"])
        md.append(f"### {p['name']}（{p['target_year']} · {tlbl}）")
        md.append(f"- **方法归属**：{p['method_label']}")
        if p.get("selection_rationale"):
            md.append(f"- **选型依据**：{p['selection_rationale']}")
        if p.get("why_not_alternative"):
            md.append(f"- **未选常见替代法说明**：{p['why_not_alternative']}")
        md.append(f"- **计算结果**：**{fmt_num(p['base_value'])} {p['unit']}**")
        md.append("")
        md.append("| 节点 ID | 节点名称 | 声明式公式 (`expr`) | 计算值 |")
        md.append("| :--- | :--- | :--- | ---: |")
        for n in p["nodes"]:
            star = " ★" if n["is_output"] else ""
            clean_lbl = _clean_node_label(n["label"])
            if is_percent_unit(n["unit"]):
                b_txt = fmt_pct(n["base_value"], 1)
            else:
                b_txt = f"{fmt_num(n['base_value'])} {n['unit']}"
            md.append(f"| `{n['id']}`{star} | {clean_lbl} | `{n['expr']}` | {b_txt} |")
        md.append("")

    # 4. Forecast Cross-Check & Sensitivity (Dual-path scopes only)
    dual_comps = [c for c in res["comparisons"] if c.get("path_b_id")]
    if dual_comps:
        md.append("## 四、 预测期双路径校验与敏感性")
        md.append("")
        for c in dual_comps:
            t_g, t_r = c["thresholds"]
            tlbl = c.get("tier_label") or c["tier"]
            m_tag = ("（金额）" if c.get("measurement") == "value" else "（物理量）") if multi_meas else ""
            pa = res["paths"][c["path_a_id"]]
            pb = res["paths"][c["path_b_id"]]
            sgn = "+" if (pb["base_value"] - pa["base_value"]) >= 0 else "−"
            md.append(
                f"### {c['year']}年 {tlbl}{m_tag} — {LIGHT_EMOJI.get(c['light'], '')}（校验路径相对主路径 {sgn}{fmt_pct(c['divergence'])}｜经验警示线 {fmt_pct(t_g, 0)}/{fmt_pct(t_r, 0)}）"
            )
            md.append("")
            if c["light"] in ("yellow", "red"):
                md.append("| 排名 | 归属与假设 | 当前值 | 差距解释力 | 收敛进绿灯目标值 | 判定 |")
                md.append("| :-: | :--- | ---: | ---: | ---: | :--- |")
                for idx, r in enumerate(c["gap_attribution"][:8], 1):
                    tgt_txt = f"{fmt_num(r['convergence_target'])} {r['unit']}" if r["convergence_target"] is not None else "无解"
                    md.append(
                        f"| {idx} | {r['path_side']} · {r['label']} | {fmt_num(r['current_value'])} {r['unit']} | "
                        f"{fmt_pct(r['gap_closure_pct'], 0)} | {tgt_txt} | {r['verdict']} |"
                    )
                md.append("")
                if c["trigger_framework_checkup"]:
                    md.append("> [!WARNING]")
                    md.append("> **触发框架结构 4 项理论体检**：所有假设在参考边界内单调均无法收敛进绿灯，提示可能存在结构性逻辑差异，建议回调 S2 核查：")
                    for item in c["framework_checkup_items"]:
                        md.append(f"> - **{item['title']}**：{item['question']}")
                    md.append("")
            else:
                md.append("双路径处于绿灯印证区间，以下列出影响最大的核心假设（`±10%` 敏感性）：")
                md.append("")
                md.append("| 路径 | 假设指标 | 当前值 | -10% 影响 | +10% 影响 |")
                md.append("| :--- | :--- | ---: | ---: | ---: |")
                for side_lbl, pobj in (("主路径", pa), ("校验路径", pb)):
                    for s in (pobj.get("sensitivity") or [])[:3]:
                        v_s = fmt_pct(s["value"], 1) if is_percent_unit(s["unit"]) else f"{fmt_num(s['value'])} {s['unit']}"
                        md.append(
                            f"| {side_lbl} | {s['label']} | {v_s} | "
                            f"{fmt_pct(s['minus_10_pct'])} | {fmt_pct(s['plus_10_pct'])} |"
                        )
                md.append("")

    # 5. Assumptions (Tunable) & Objective Facts + Data Sources (v5 Two-Part Mental Model)
    md.append("## 五、 关键假设与事实数据源台账")
    md.append("")
    tunable_asmp: List[Tuple[str, Dict[str, Any]]] = []
    fact_asmp: List[Tuple[str, Dict[str, Any]]] = []
    for aid, a in res["assumptions"].items():
        if str(a.get("derivation_type") or "").lower() == "direct" and a.get("range") is None:
            fact_asmp.append((aid, a))
        else:
            tunable_asmp.append((aid, a))

    if tunable_asmp:
        md.append("### 5.1 关键判断假设（可在工作台调参）")
        md.append("")
        md.append("| 假设 ID | 假设指标 | 当前值 | 单位 | 假设逻辑与复核建议 |")
        md.append("| :--- | :--- | ---: | :-: | :--- |")
        for aid, a in tunable_asmp:
            val_f = float(a["value"])
            val_s = fmt_pct(val_f, 1) if is_percent_unit(a["unit"]) else fmt_num(val_f)
            u_s = "%" if is_percent_unit(a["unit"]) else a["unit"]
            logic_parts = [str(a.get("rationale") or "").strip()]
            eids = [f"`{e}`" for e in (a.get("evidence_ids") or [])]
            if eids:
                logic_parts.append(f"参考数据源：{', '.join(eids)}")
            elif str(a.get("derivation_type") or "").lower() == "placeholder":
                hint = str(a.get("research_hint") or "").strip()
                extra = f"暂无公开一手基准，属经验假设；复核建议：{hint}" if hint else "暂无公开一手基准，属经验假设"
                logic_parts.append(extra)
            md.append(f"| `{aid}` | {a['label']} | {val_s} | {u_s} | {'；'.join(p for p in logic_parts if p)} |")
        md.append("")

    if fact_asmp:
        md.append("### 5.2 客观事实底座（只读溯源）")
        md.append("")
        md.append("| 参数 ID | 指标名称 | 实绩值 | 单位 | 关联数据源 | 说明 |")
        md.append("| :--- | :--- | ---: | :-: | :--- | :--- |")
        for aid, a in fact_asmp:
            val_f = float(a["value"])
            val_s = fmt_pct(val_f, 1) if is_percent_unit(a["unit"]) else fmt_num(val_f)
            u_s = "%" if is_percent_unit(a["unit"]) else a["unit"]
            eids = ", ".join(f"`{e}`" for e in (a.get("evidence_ids") or [])) or "—"
            md.append(f"| `{aid}` | {a['label']} | {val_s} | {u_s} | {eids} | {a['rationale']} |")
        md.append("")

    md.append("### 5.3 原始事实数据源台账")
    md.append("")
    md.append("| 证据 ID | 级别 | 指标内容 | 原始值 | 统计年 | 来源机构 | 出处定位 |")
    md.append("| :--- | :-: | :--- | ---: | :-: | :--- | :--- |")
    for eid, ev in res["evidences"].items():
        tlbl = SOURCE_TIER_LABELS.get(str(ev.get("source_tier")).upper(), ev.get("source_tier"))
        md.append(
            f"| `{eid}` | {tlbl} | {ev.get('metric', '')} | {fmt_num(float(ev['value']))} {ev.get('unit', '')} | "
            f"{ev.get('stat_year', '')} | {ev.get('source_name', '')} | {ev.get('source_ref', '')} |"
        )
    md.append("")

    # 6. Four-Dimensional Version Diff (v2+)
    if diff is not None:
        md.append(f"## 六、 版本演化 Diff（`v{diff['prev_version']} → v{diff['curr_version']}`）")
        md.append("")
        md.append("### 6.1 口径变化")
        if not diff["scope_changes"]:
            md.append("- 无口径变动（6 维硬口径保持一致）。")
        else:
            for sc in diff["scope_changes"]:
                md.append(f"- `{sc['field']}`：`{sc['old']}` → `{sc['new']}`")
        md.append("")

        md.append("### 6.2 参数与假设变更")
        if not diff["assumption_changes"]:
            md.append("- 无参数变更。")
        else:
            md.append("| 参数 | 变更类型 | 旧值 → 新值 | 说明 |")
            md.append("| :--- | :-: | :--- | :--- |")
            chg_cn = {"added": "新增", "removed": "移除", "modified": "调整"}
            for ac in diff["assumption_changes"]:
                old_s = "—" if ac["old_value"] is None else fmt_num(ac["old_value"])
                new_s = "—" if ac["new_value"] is None else fmt_num(ac["new_value"])
                val_s = f"{old_s} → {new_s} {ac['unit']}".strip()
                md.append(f"| {ac['label']} (`{ac['assumption_id']}`) | {chg_cn.get(ac['change_type'], ac['change_type'])} | {val_s} | {ac['rationale']} |")
        md.append("")

        md.append("### 6.3 数据源与公式变更")
        if not diff["evidence_changes"] and not diff["formula_changes"]:
            md.append("- 无新增/修改数据源或公式结构变更。")
        else:
            for ec in diff["evidence_changes"]:
                md.append(f"- [数据源] {ec['detail']}")
            for fc in diff["formula_changes"]:
                md.append(f"- [公式] {fc['detail']}")
        md.append("")

        md.append("### 6.4 测算结果变化")
        if not diff["result_impacts"]:
            md.append("- 无可比对结果组。")
        else:
            md.append("| 年份与层级 | 主路径变动 | 校验路径变动 | 偏差状态变化 | 最大变动贡献假设 |")
            md.append("| :--- | :--- | :--- | :--- | :--- |")
            for ri in diff["result_impacts"]:
                pa_d = ri["path_a"]
                pb_d = ri["path_b"]
                pa_s = f"{fmt_num(pa_d['old'])} → {fmt_num(pa_d['new'])} ({fmt_pct(pa_d['delta_pct'])})" if pa_d["delta_pct"] is not None else f"{fmt_num(pa_d['old'])} → {fmt_num(pa_d['new'])}"
                if pb_d["old"] is not None and pb_d["new"] is not None:
                    pb_s = f"{fmt_num(pb_d['old'])} → {fmt_num(pb_d['new'])} ({fmt_pct(pb_d['delta_pct'])})"
                elif pb_d["old"] is not None and pb_d["new"] is None:
                    pb_s = f"{fmt_num(pb_d['old'])} → 已移除（单路径基线）"
                elif pb_d["old"] is None and pb_d["new"] is not None:
                    pb_s = f"新增 → {fmt_num(pb_d['new'])}"
                else:
                    pb_s = "—"
                old_l = f"{fmt_pct(ri['old_divergence'])} ({light_cn.get(str(ri['old_light']), ri['old_light'])})" if ri["old_divergence"] is not None else light_cn.get(str(ri["old_light"]), "单路径")
                new_l = f"{fmt_pct(ri['new_divergence'])} ({light_cn.get(str(ri['new_light']), ri['new_light'])})" if ri["new_divergence"] is not None else light_cn.get(str(ri["new_light"]), "单路径")
                l_s = f"{old_l} → {new_l}"
                td = ri.get("top_driver")
                td_s = (
                    f"{td['label']}（{fmt_num(td['old_value'])}→{fmt_num(td['new_value'])}，贡献 主:{fmt_num(td['path_a_contrib'])} / 校:{fmt_num(td['path_b_contrib'])}）"
                    if td
                    else "—"
                )
                tlbl = tier_cn.get(ri["tier"], ri["tier"])
                md.append(f"| **{ri['year']} · {tlbl}** | {pa_s} | {pb_s} | {l_s} | {td_s} |")
        md.append("")

    # Changelog
    if res.get("changelog"):
        md.append("---")
        md.append("### 版本修订日志（Changelog）")
        for cl in res["changelog"]:
            md.append(f"- **v{cl.get('version')}**（{cl.get('date', '')}）：{cl.get('summary', '')}")
        md.append("")

    return "\n".join(md)


def compile_dashboard_html(
    model: Dict[str, Any],
    computed: Dict[str, Any],
    diff: Optional[Dict[str, Any]],
    template_path: Path,
    output_path: Path,
) -> None:
    if not template_path.exists():
        raise FileNotFoundError(f"Dashboard template not found: {template_path}")
    tpl = template_path.read_text(encoding="utf-8")
    payload = {
        "model": model,
        "computed": computed,
        "version_diff": diff,
    }
    # Escape closing script sequences safely for inline <script> injection
    json_blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    marker = "/*__MARKET_SIZING_DATA_PLACEHOLDER__*/null"
    if marker not in tpl:
        raise RuntimeError(f"Template {template_path} missing injection marker {marker!r}")
    rendered = tpl.replace(marker, json_blob, 1)
    title_safe = str(computed["meta"]["title"]).replace("<", "&lt;").replace(">", "&gt;")
    rendered = rendered.replace("__PAGE_TITLE__", f"{title_safe} · 市场规模测算工作台 v{computed['meta']['version']}")
    output_path.write_text(rendered, encoding="utf-8")


# ==============================================================================
# Part 6: CLI Entrypoint
# ==============================================================================

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic market-sizing engine (audit / publish / export-json)."
    )
    parser.add_argument("--model", required=True, help="Path to model.yaml")
    parser.add_argument(
        "--mode",
        choices=["audit", "publish"],
        default=None,
        help="Execution mode: audit (S3/S4 Gate 3) or publish (S5 delivery)",
    )
    parser.add_argument("--prev-version", default=None, help="Path to previous versions/v{N-1}.yaml for 4D Diff")
    parser.add_argument("--export-json", default=None, help="Output path for standardized P1 read-only JSON contract")
    parser.add_argument(
        "--template",
        default=str(SKILL_DIR / "assets" / "dashboard_template.html"),
        help="Path to offline dashboard HTML template",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary to stdout")
    parser.add_argument("--no-draft-dashboard", action="store_true", help="Skip generating draft_dashboard.html in audit mode")
    args = parser.parse_args(argv)

    mode = args.mode or ("audit" if args.export_json else "audit")
    model_path = Path(args.model).resolve()
    if not model_path.exists():
        print(f"[calc] ERROR: model file not found: {model_path}", file=sys.stderr)
        return 2

    try:
        model = load_yaml_file(model_path)
    except Exception as exc:
        print(f"[calc] ERROR: YAML parse failed: {exc}", file=sys.stderr)
        return 2

    val_res = validate_model(model)
    if not val_res["valid"]:
        if args.as_json:
            print(json.dumps({"ok": False, "validation": val_res}, ensure_ascii=False, indent=2))
        else:
            print(f"[calc] BLOCKED: model.yaml failed static validation ({len(val_res['errors'])} errors):", file=sys.stderr)
            for e in val_res["errors"]:
                print(f"  [ERROR] {e['code']} @ {e['field']}: {e['message']}", file=sys.stderr)
        return 1

    try:
        computed = compute_model(model)
    except FormulaError as exc:
        print(f"[calc] ERROR: formula evaluation failed: {exc}", file=sys.stderr)
        return 1

    diff: Optional[Dict[str, Any]] = None
    prev_version_arg = args.prev_version
    if not prev_version_arg and mode == "publish" and int(model.get("version") or 1) > 1:
        auto_prev = model_path.parent / "versions" / f"v{int(model['version']) - 1}.yaml"
        if auto_prev.exists():
            prev_version_arg = str(auto_prev)

    if prev_version_arg:
        prev_path = Path(prev_version_arg).resolve()
        if not prev_path.exists():
            print(f"[calc] ERROR: prev-version file not found: {prev_path}", file=sys.stderr)
            return 2
        prev_model = load_yaml_file(prev_path)
        prev_computed = compute_model(prev_model)
        diff = compute_version_diff(prev_model, model, prev_computed, computed)
        computed["version_diff"] = diff
    else:
        computed["version_diff"] = None

    if args.export_json:
        export_path = Path(args.export_json).resolve()
        export_path.parent.mkdir(parents=True, exist_ok=True)
        export_path.write_text(json.dumps(computed, ensure_ascii=False, indent=2), encoding="utf-8")

    if mode == "publish":
        # Gate 3 confirmation & True Red Flag enforcement
        if str(model.get("status")) != "confirmed":
            print("[calc] BLOCKED: --mode publish 要求 model.yaml 中 `status: confirmed`（须先通过 Gate 3 确认）。", file=sys.stderr)
            return 1
        ad = (model.get("triangulation") or {}).get("adoption_decision") or {}
        if ad.get("confirmed_by_user") is not True:
            print("[calc] BLOCKED: --mode publish 要求 `adoption_decision.confirmed_by_user: true`。", file=sys.stderr)
            return 1
        has_red_comp = any(c["light"] == "red" for c in computed["comparisons"])
        if has_red_comp:
            if ad.get("red_flag_override") is not True or not str(ad.get("override_reason") or "").strip():
                print(
                    "[calc] BLOCKED: 检测到双路径红灯（偏差 > 红灯警示线），必须经用户显式放行并写入 "
                    "`red_flag_override: true` + 非空 `override_reason`，且 `adoption_mode` 仅允许 `single_anchor` 或 `dual_caliber`。",
                    file=sys.stderr,
                )
                return 1
            if str(ad.get("adoption_mode") or "").lower() not in ("single_anchor", "dual_caliber"):
                print(
                    "[calc] BLOCKED: 真红灯放行严禁使用 interval/均值模式，请显式指定 `single_anchor` 或 `dual_caliber`。",
                    file=sys.stderr,
                )
                return 1

        task_dir = model_path.parent
        versions_dir = task_dir / "versions"
        versions_dir.mkdir(parents=True, exist_ok=True)
        ver = int(model["version"])
        snap_path = versions_dir / f"v{ver}.yaml"
        # Preserve original model text cleanly as immutable snapshot
        snap_path.write_text(model_path.read_text(encoding="utf-8"), encoding="utf-8")

        report_path = task_dir / "report.md"
        report_md = render_report_md(computed, diff)
        report_path.write_text(report_md, encoding="utf-8")

        dashboard_path = task_dir / "dashboard.html"
        compile_dashboard_html(
            model=model,
            computed=computed,
            diff=diff,
            template_path=Path(args.template).resolve(),
            output_path=dashboard_path,
        )

        out_info = {
            "ok": True,
            "mode": "publish",
            "version": ver,
            "artifacts": {
                "model": str(model_path),
                "snapshot": str(snap_path),
                "report": str(report_path),
                "dashboard": str(dashboard_path),
                "export_json": str(Path(args.export_json).resolve()) if args.export_json else None,
            },
            "any_red_flag": computed["any_red_flag"],
            "warnings": val_res["warnings"],
        }
        if args.as_json:
            print(json.dumps(out_info, ensure_ascii=False, indent=2))
        else:
            print(f"[calc] PUBLISH OK — v{ver}")
            print(f"  snapshot : {snap_path}")
            print(f"  report   : {report_path}")
            print(f"  dashboard: {dashboard_path}")
            if args.export_json:
                print(f"  json     : {Path(args.export_json).resolve()}")
            if val_res["warnings"]:
                print(f"  warnings : {len(val_res['warnings'])} (run validate_model.py for details)")
        return 0

    # Audit mode output (+ Gate 3 draft workbench compilation)
    draft_dash_path: Optional[Path] = None
    tpl_path = Path(args.template).resolve()
    if not args.no_draft_dashboard and tpl_path.exists():
        draft_dash_path = model_path.parent / "draft_dashboard.html"
        compile_dashboard_html(
            model=model,
            computed=computed,
            diff=diff,
            template_path=tpl_path,
            output_path=draft_dash_path,
        )

    if args.as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "mode": "audit",
                    "draft_dashboard": str(draft_dash_path) if draft_dash_path else None,
                    "validation_warnings": val_res["warnings"],
                    "result": computed,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(format_audit_text(computed))
        if draft_dash_path:
            print(f"[Gate 3 草稿工作台已编译] {draft_dash_path}")
        if val_res["warnings"]:
            print(f"[Warnings ({len(val_res['warnings'])})]")
            for w in val_res["warnings"]:
                print(f"  [WARN] {w['code']} @ {w['field']}: {w['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
