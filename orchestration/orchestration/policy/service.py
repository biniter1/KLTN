"""Ghép generator + validator trên dữ liệu trong DB — dùng chung cho API và CLI."""

from __future__ import annotations

from typing import Optional

from ..api import readers
from .generator import render_bundle, select_edges
from .impact import analyze, parse_policies
from .inventory import Inventory


def _rows(conn, run_id: Optional[str]) -> list[dict]:
    return readers.list_dependencies(conn, run_id=run_id)


def generate(conn, inv: Inventory, *, run_id: Optional[str], ambient: bool) -> tuple[str, dict]:
    """Sinh từ quan hệ của `run_id` (hoặc mọi trial), nhưng KIỂM với MỌI quan hệ trong DB:
    policy áp cho cả namespace nên có thể cắt quan hệ của trial khác dùng chung namespace."""
    sel = select_edges(_rows(conn, run_id))
    bundle = render_bundle(sel.edges, inv, ambient=ambient)
    text = bundle.yaml()
    policies, ignored = parse_policies(text)
    report = analyze(policies, inv, _rows(conn, None), ambient=ambient)
    report["ignored"] = ignored
    report["generation"] = {
        "edges_in_yaml": len(bundle.edges_in_yaml),
        "policies": len(bundle.policies),
        "pending_review": sel.pending,
        "rejected": sel.rejected,
        "skipped": sel.skipped,
        "needs_manual_selector": bundle.needs_manual_selector,
        "basis": _count(e.basis for e in bundle.edges_in_yaml),
    }
    return text, report


def check(conn, inv: Inventory, policy_yaml: str, *, run_id: Optional[str], ambient: bool,
          default_namespace: str = "default") -> dict:
    policies, ignored = parse_policies(policy_yaml, default_namespace)
    report = analyze(policies, inv, _rows(conn, None), ambient=ambient)
    report["ignored"] = ignored
    return report


def _count(items) -> dict:
    out: dict = {}
    for i in items:
        out[i] = out.get(i, 0) + 1
    return out
