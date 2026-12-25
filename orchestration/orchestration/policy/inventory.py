"""Danh sách pod để dịch qua lại giữa selector của NetworkPolicy và canonical_service.

Nhận 3 dạng đầu vào (tự nhận biết):
  - JSON của `kubectl get pods -A -o json` (cụm thật, cách khuyên dùng),
  - JSON danh sách `{"namespace","name","labels","service_account"}` (đã rút gọn),
  - YAML manifest (Deployment/StatefulSet/DaemonSet/Job/Pod -> lấy nhãn pod template).
Canonical service suy theo đúng chuỗi fallback của Config Collector (identity.py):
service.istio.io/canonical-name -> app.kubernetes.io/name -> app -> tên workload."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Iterable, Optional

import yaml

CANONICAL_KEYS = ("service.istio.io/canonical-name", "security.istio.io/canonical-name",
                  "app.kubernetes.io/name", "app")
_WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"}


@dataclass(frozen=True)
class Pod:
    namespace: str
    name: str
    labels: tuple                       # tuple sắp xếp (key, value) — để băm được
    service_account: str = "default"

    @property
    def label_map(self) -> dict:
        return dict(self.labels)

    @property
    def canonical(self) -> str:
        m = self.label_map
        for k in CANONICAL_KEYS:
            if m.get(k):
                return m[k]
        return self.name


@dataclass
class Inventory:
    pods: list[Pod] = field(default_factory=list)
    # namespace -> nhãn namespace; namespace chưa khai báo vẫn có kubernetes.io/metadata.name
    namespace_labels: dict = field(default_factory=dict)
    source: str = ""
    digest: str = ""

    def ns_labels(self, ns: str) -> dict:
        return {"kubernetes.io/metadata.name": ns, **self.namespace_labels.get(ns, {})}

    def namespaces(self) -> set:
        return {p.namespace for p in self.pods} | set(self.namespace_labels)

    def pods_of(self, ns: str, canonical: str) -> list[Pod]:
        return [p for p in self.pods if p.namespace == ns and p.canonical == canonical]

    def services(self) -> set:
        return {(p.namespace, p.canonical) for p in self.pods}


def _pod(ns: str, name: str, labels: Optional[dict], sa: Optional[str]) -> Pod:
    return Pod(ns or "default", name, tuple(sorted((labels or {}).items())), sa or "default")


def _from_manifest_docs(docs: Iterable[dict], default_ns: Optional[str]) -> Inventory:
    inv = Inventory()
    for d in docs:
        if not isinstance(d, dict):
            continue
        kind = d.get("kind")
        meta = d.get("metadata") or {}
        ns = meta.get("namespace") or default_ns or "default"
        if kind == "List":
            sub = _from_manifest_docs(d.get("items") or [], default_ns)
            inv.pods += sub.pods
            inv.namespace_labels.update(sub.namespace_labels)
        elif kind == "Namespace":
            inv.namespace_labels[meta.get("name")] = meta.get("labels") or {}
        elif kind == "Pod":
            spec = d.get("spec") or {}
            inv.pods.append(_pod(ns, meta.get("name", "pod"), meta.get("labels"), spec.get("serviceAccountName")))
        elif kind in _WORKLOAD_KINDS:
            tpl = ((d.get("spec") or {}).get("template")) or {}
            if kind == "Job" and not tpl:
                continue
            inv.pods.append(_pod(ns, meta.get("name", kind.lower()), (tpl.get("metadata") or {}).get("labels"),
                                 (tpl.get("spec") or {}).get("serviceAccountName")))
    return inv


def parse_inventory(text: str, *, default_namespace: Optional[str] = None, source: str = "") -> Inventory:
    text = text.strip()
    if not text:
        raise ValueError("danh sách pod rỗng")
    data = None
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    if isinstance(data, list) and data and isinstance(data[0], dict) and "labels" in data[0]:
        inv = Inventory(pods=[_pod(p.get("namespace"), p.get("name", "pod"), p.get("labels"),
                                   p.get("service_account")) for p in data])
    elif isinstance(data, dict):
        inv = _from_manifest_docs([data], default_namespace)
    else:
        inv = _from_manifest_docs(list(yaml.safe_load_all(text)), default_namespace)
    if not inv.pods:
        raise ValueError("không đọc được pod nào (cần kubectl get pods -o json, danh sách rút gọn, hoặc manifest)")
    inv.source = source
    inv.digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    return inv


def load_inventory(paths: Iterable[str], *, default_namespace: Optional[str] = None) -> Inventory:
    """Gộp nhiều file (vd. manifest Online Boutique + manifest harness)."""
    merged = Inventory()
    texts = []
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            t = fh.read()
        texts.append(t)
        sub = parse_inventory(t, default_namespace=default_namespace, source=p)
        merged.pods += sub.pods
        merged.namespace_labels.update(sub.namespace_labels)
    merged.source = ", ".join(map(str, paths))
    merged.digest = hashlib.sha256("\n".join(texts).encode()).hexdigest()[:16]
    return merged


def to_compact_json(inv: Inventory) -> str:
    return json.dumps([{"namespace": p.namespace, "name": p.name, "labels": p.label_map,
                        "service_account": p.service_account} for p in inv.pods], ensure_ascii=False)
