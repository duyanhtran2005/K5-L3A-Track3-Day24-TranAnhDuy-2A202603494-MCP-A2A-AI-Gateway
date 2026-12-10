from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .contracts import ContractError
from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter

REFUND_STATUS = re.compile(
    r"received my refund|where is (?:the|my) refund|refund status|refund failed"
)
DELIVERY = re.compile(r"\blate\b|promised date|never received|not delivered|delivery delay")
PAYMENT = re.compile(r"\bcharged?\b|\bcharges\b|\bpayment\b|amount taken|\btwice\b")
CENT = Decimal("0.01")
ZERO = Decimal("0.00")


@dataclass
class Finding:
    issue: str
    cause: str
    status: str
    confidence: float
    party: str
    action: str
    party_id: str | None = None
    refunds: tuple[tuple[str, Decimal, str | None], ...] = ()
    other_party_ids: tuple[str, ...] = ()


class Investigation:
    def __init__(self, case_id: str, gateway: ResilientGateway, trace: TraceWriter) -> None:
        self.case_id = case_id
        self.gateway = gateway
        self.trace = trace
        self.evidence: dict[str, dict[str, Any]] = {}
        self.entities: dict[str, list[str]] = {
            "order_ids": [],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": [],
            "shipment_ids": [],
        }
        self.conflicts: list[dict[str, Any]] = []

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self.trace.emit(case_id=self.case_id, event_type=event_type, actor=actor, **fields)

    async def consult(self, actor: str, task: str, tool: str, **args: str) -> dict[str, Any]:
        self.emit("task_assigned", "coordinator", target=actor, decision_code=task)
        evidence = await self.gateway.call(tool, case_id=self.case_id, **args)
        ref = evidence["evidence_ref"]
        data = evidence["data"]
        self.evidence[ref] = data
        self.emit("tool_result_consumed", actor, tool_name=tool, evidence_refs=[ref])
        code = "MISSING_RECORD" if data.get("found") is False else "EVIDENCE_READY"
        self.emit("handoff", actor, target="coordinator", decision_code=code, evidence_refs=[ref])
        return data

    async def policy(self, topic: str) -> dict[str, Any]:
        return await self.consult("policy-agent", "LOOKUP_POLICY", "get_policy", topic=topic)

    def include(self, field: str, identifiers: Iterable[str | None]) -> None:
        self.entities[field] = list(dict.fromkeys(value for value in identifiers if value))[:20]

    def finish(self, finding: Finding | None, reason: str = "MISSING_SUPPORT") -> dict[str, Any]:
        self.emit("task_assigned", "coordinator", target="verifier", decision_code="VERIFY_OUTPUT")
        if finding is None:
            output = insufficient_evidence_output(
                self.case_id, reason=reason, evidence_refs=self.evidence
            )
            output["affected_entities"] = self.entities
            output["data_conflicts"] = self.conflicts
            code = reason
        else:
            try:
                output = self.output(finding)
                self.trace.contracts.validate_output(output, "workflow draft")
                code = "PASS" if self.verified(output) else "INVALID_FINDING"
            except ContractError:
                code = "INVALID_FINDING"
            if code != "PASS":
                output = insufficient_evidence_output(
                    self.case_id, reason=code, evidence_refs=self.evidence
                )
        self.emit(
            "verification_completed",
            "verifier",
            decision_code=code,
            evidence_refs=output["evidence_refs"],
        )
        return output

    def output(self, finding: Finding) -> dict[str, Any]:
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": self.case_id,
            "assessment": {
                "primary_issue": finding.issue,
                "case_status": finding.status,
                "confidence": finding.confidence,
            },
            "affected_entities": self.entities,
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": finding.cause, "rank": 1}],
                "responsible_parties": [
                    {"party_type": finding.party, "party_id": party_id}
                    for party_id in (finding.party_id, *finding.other_party_ids)
                ],
            },
            "evidence_refs": list(self.evidence),
            "data_conflicts": self.conflicts,
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": float(
                    sum((amount for _, amount, _ in finding.refunds), ZERO)
                ),
                "refund_lines": [
                    {"reason_code": code, "amount_brl": float(amount), "entity_id": entity}
                    for code, amount, entity in finding.refunds
                ],
            },
            "resolution_actions": [finding.action],
        }

    def verified(self, output: dict[str, Any]) -> bool:
        finance = output["financial_resolution"]
        total = money(finance["recommended_refund_brl"])
        status = output["assessment"]["case_status"]
        parties = output["root_cause_analysis"]["responsible_parties"]
        identifiers: dict[str, set[str]] = {}
        for data in self.evidence.values():
            if data.get("found") is False:
                continue
            records = [
                data,
                *data.get("items", []),
                *data.get("payments", []),
                *data.get("refunds", []),
            ]
            for record in records:
                for field in (
                    "order_id",
                    "item_id",
                    "seller_id",
                    "payment_reference",
                    "shipment_id",
                    "refund_id",
                    "carrier_id",
                ):
                    if record.get(field):
                        identifiers.setdefault(field, set()).add(record[field])
        entity_fields = {
            "order_ids": "order_id",
            "item_ids": "item_id",
            "seller_ids": "seller_id",
            "payment_references": "payment_reference",
            "shipment_ids": "shipment_id",
        }
        refund_targets = (
            identifiers.get("order_id", set())
            | identifiers.get("payment_reference", set())
            | identifiers.get("refund_id", set())
        )
        return (
            bool(output["evidence_refs"])
            and all(ref in self.evidence for ref in output["evidence_refs"])
            and all(
                set(ids) <= identifiers.get(entity_fields[field], set())
                for field, ids in output["affected_entities"].items()
            )
            and all(line["entity_id"] in refund_targets for line in finance["refund_lines"])
            and total == sum((money(line["amount_brl"]) for line in finance["refund_lines"]), ZERO)
            and (status == "action_required" or total == ZERO)
            and (status != "action_required" or bool(output["resolution_actions"]))
            and all(
                p["party_type"] != "seller" or p["party_id"] in identifiers.get("seller_id", set())
                for p in parties
            )
        )


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


async def order_items(inv: Investigation, oid: str) -> list[dict[str, Any]]:
    data = await inv.consult("order-agent", "LOOKUP_ITEMS", "get_order_items", order_id=oid)
    items = data["items"]
    inv.include("item_ids", (row["item_id"] for row in items))
    inv.include("seller_ids", (row["seller_id"] for row in items))
    return items


async def payment_finding(inv: Investigation, oid: str, status: str) -> Finding | None:
    items = [] if status == "canceled" else await order_items(inv, oid)
    data = await inv.consult("payment-agent", "CHECK_CAPTURES", "get_payments", order_id=oid)
    payments = [row for row in data["payments"] if row.get("status") == "captured"]
    inv.include("payment_references", (row["payment_reference"] for row in payments))
    captured = sum((money(row["payment_value"]) for row in payments), ZERO)

    if status in {"canceled", "unavailable"}:
        if captured <= ZERO:
            return None
        policy = await inv.policy("refund")
        if not policy.get("canceled_or_unavailable_after_payment"):
            return None
        reason = "CANCELED_ORDER_PAID" if status == "canceled" else "UNAVAILABLE_ORDER_PAID"
        sellers = inv.entities["seller_ids"]
        seller = sellers[0] if status == "unavailable" and len(sellers) == 1 else None
        return Finding(
            reason.lower(),
            reason,
            "action_required",
            0.98,
            "seller" if seller else "platform",
            "ISSUE_FULL_REFUND",
            seller,
            ((reason, captured, oid),),
        )

    policy = await inv.policy("payments")
    seen = set()
    duplicates = []
    for row in sorted(payments, key=lambda p: p.get("payment_sequential", 0)):
        amount = money(row["payment_value"])
        authorization = row.get("authorization_id")
        if not authorization or amount <= ZERO:
            continue
        key = (authorization, amount)
        if key in seen:
            duplicates.append(("DUPLICATE_CAPTURE", amount, row["payment_reference"]))
        seen.add(key)
    if duplicates and policy.get("duplicate_capture"):
        return Finding(
            "duplicate_charge",
            "DUPLICATE_CAPTURE",
            "action_required",
            0.99,
            "payment_provider",
            "REFUND_DUPLICATE_CAPTURE",
            refunds=tuple(duplicates),
        )

    if not items or not payments:
        return None
    expected = sum((money(row["price"]) + money(row["freight_value"]) for row in items), ZERO)
    if captured > expected and policy.get("overcharge"):
        return Finding(
            "payment_mismatch",
            "CAPTURED_ABOVE_ORDER_TOTAL",
            "action_required",
            0.98,
            "platform",
            "REFUND_OVERCHARGE",
            refunds=(("OVERCHARGE", captured - expected, oid),),
        )
    if captured == expected:
        if len(payments) > 1 and policy.get("split_payment"):
            return Finding(
                "valid_split_payment",
                "VALID_SPLIT_PAYMENT",
                "no_action",
                0.98,
                "unknown",
                "EXPLAIN_SPLIT_PAYMENT",
            )
        return Finding(
            "unsupported_claim",
            "PAYMENT_MATCHES_ORDER",
            "no_action",
            0.94,
            "unknown",
            "EXPLAIN_PAYMENT_TOTAL",
        )
    return None


async def refund_finding(inv: Investigation, oid: str, received: str) -> Finding | None:
    data = await inv.consult("refund-agent", "CHECK_REFUND_STATUS", "get_refunds", order_id=oid)
    refunds = data["refunds"]
    if not refunds:
        return None
    policy = await inv.policy("refund_sla")
    refund = max(refunds, key=lambda row: row.get("requested_at") or "")
    inv.include("payment_references", [refund.get("payment_reference")])
    if refund["status"] == "failed" and policy.get("failed_refund"):
        amount = money(refund["amount"])
        if amount > ZERO:
            return Finding(
                "refund_failed",
                "PAYMENT_PROVIDER_REFUND_FAILED",
                "action_required",
                0.98,
                "payment_provider",
                "REISSUE_REFUND",
                refunds=(("REFUND_FAILED", amount, refund["refund_id"]),),
            )
    if refund["status"] == "pending" and policy.get("pending_within_sla"):
        deadline = timestamp(refund.get("expected_by"))
        requested = timestamp(refund.get("requested_at"))
        if deadline is None and requested and isinstance(policy.get("processing_days"), int):
            deadline = requested + timedelta(days=policy["processing_days"])
        reported = timestamp(received)
        if deadline and reported and reported <= deadline:
            return Finding(
                "refund_pending",
                "REFUND_WITHIN_SLA",
                "no_action",
                0.98,
                "unknown",
                "INFORM_EXPECTED_REFUND_DATE",
            )
    return None


async def delivery_finding(inv: Investigation, oid: str, order: dict[str, Any]) -> Finding | None:
    shipment = await inv.consult(
        "shipment-agent", "CHECK_CARRIER_TRACKING", "get_shipment", order_id=oid
    )
    if shipment.get("found") is False:
        return None
    inv.include("shipment_ids", [shipment.get("shipment_id")])
    delivered = timestamp(shipment.get("delivered_at"))
    order_delivered = timestamp(order.get("order_delivered_customer_date"))
    if delivered and order_delivered and delivered != order_delivered:
        source_policy = await inv.policy("data_sources")
        rule = source_policy.get("delivery_date", "").lower()
        authoritative = "carrier tracking" in rule and "authoritative" in rule
        inv.conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment" if authoritative else None,
                "resolution_code": "PREFER_CARRIER_TRACKING" if authoritative else "UNRESOLVED",
            }
        )
        if not authoritative:
            return None

    estimated = timestamp(order.get("order_estimated_delivery_date"))
    if not delivered or not estimated:
        return None
    policy = await inv.policy("late_delivery")
    if not policy.get("definition"):
        return None
    if delivered.date() <= estimated.date():
        return Finding(
            "unsupported_claim",
            "DELIVERED_ON_TIME",
            "no_action",
            0.98,
            "unknown",
            "EXPLAIN_TRACKING",
        )

    items = await order_items(inv, oid)
    limits = [timestamp(row.get("shipping_limit_date")) for row in items]
    handoff = timestamp(shipment.get("handed_to_carrier_at"))
    if not limits or any(limit is None for limit in limits) or not handoff:
        return None
    if not policy.get("responsibility") or not policy.get("compensation"):
        return None

    freight = sum((money(row["freight_value"]) for row in items), ZERO)
    lines = (("LATE_DELIVERY_FREIGHT", freight, oid),) if freight > ZERO else ()
    action = "REFUND_FREIGHT" if lines else "NOTIFY_CUSTOMER_OF_DELAY"
    latest_limit = max(limit for limit in limits if limit is not None)
    if handoff > latest_limit:
        sellers = list(
            dict.fromkeys(
                row["seller_id"]
                for row, limit in zip(items, limits, strict=True)
                if limit == latest_limit and row["seller_id"]
            )
        )[:5]
        if not sellers:
            return None
        return Finding(
            "late_delivery_seller",
            "SELLER_HANDOFF_LATE",
            "action_required",
            0.98 if len(sellers) == 1 else 0.90,
            "seller",
            action,
            sellers[0],
            lines,
            tuple(sellers[1:]),
        )
    return Finding(
        "late_delivery_logistics",
        "CARRIER_DELIVERY_LATE",
        "action_required",
        0.98,
        "logistics_provider",
        action,
        shipment.get("carrier_id"),
        lines,
    )


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Route the complaint to scoped specialists, then verify the evidence-based decision."""
    inv = Investigation(case["case_id"], gateway, trace)
    ids = case["referenced_order_ids"]
    if len(ids) != 1:
        return inv.finish(None, "NO_UNAMBIGUOUS_ORDER_ID")
    oid = ids[0]
    order = await inv.consult("order-agent", "LOOKUP_ORDER", "get_order", order_id=oid)
    if order.get("found") is False:
        return inv.finish(None, "ORDER_NOT_FOUND")
    inv.include("order_ids", [order["order_id"]])

    message = case["customer_message"].lower()
    status = order["order_status"]
    if REFUND_STATUS.search(message):
        finding = await refund_finding(inv, oid, case["received_at"])
    elif status in {"canceled", "unavailable"}:
        finding = await payment_finding(inv, oid, status)
    elif DELIVERY.search(message):
        finding = await delivery_finding(inv, oid, order)
    elif PAYMENT.search(message):
        finding = await payment_finding(inv, oid, status)
    else:
        finding = None
    return inv.finish(finding)
