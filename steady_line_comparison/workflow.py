"""Same-source, two-revision comparison for one post-outage line rating."""
import asyncio
import copy
import hashlib
import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

POWER = ("p_from_mw", "q_from_mvar", "p_to_mw", "q_to_mvar")


@dataclass(frozen=True)
class Revision:
    label: str
    # Adapter receives exact native source bytes and a copy of the MCP tool arguments.
    # It returns source_sha256, provenance, and result after loading the source.
    assess: Callable[[bytes, dict], Awaitable[dict]]


def finite(value, field):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{field} must be finite and numeric")
    return float(value)


def source_mapping(source, outage_ids, monitor_id):
    """Read native pandapower line DataFrame indices and physical orientation."""
    if len(outage_ids) != 2:
        raise ValueError("Exactly two native outage lines are required")
    ids = (*outage_ids, monitor_id)
    if any(type(i) is not int for i in ids) or len(set(ids)) != 3:
        raise ValueError("Outage and monitor IDs must be three distinct native line IDs")
    doc = json.loads(source)
    if doc.get("_class") != "pandapowerNet":
        raise ValueError("Expected serialized native pandapower JSON")
    raw = doc["_object"]["line"]["_object"]
    table = json.loads(raw) if isinstance(raw, str) else raw
    f, t = (table["columns"].index(k) for k in ("from_bus", "to_bus"))
    indices = table["index"]
    if any(type(i) is not int for i in indices) or len(set(indices)) != len(indices):
        raise ValueError("Native line index must contain unique integer labels")
    rows = dict(zip(indices, table["data"], strict=True))
    if not set(ids) <= rows.keys():
        raise ValueError("Requested line absent from source's native index")
    mapping = [{"id": i, "from_bus": rows[i][f], "to_bus": rows[i][t]} for i in ids]
    for row in mapping:
        if any(type(row[key]) is not int for key in ("from_bus", "to_bus")):
            raise ValueError("Native endpoints must be integer bus labels")
    return mapping


def verify(raw, args, line):
    if raw.get("status") != "success":
        if raw.get("status") == "unavailable" and raw.get("overload") is None:
            return {"status": "unavailable", "message": str(raw.get("message", "No result"))}
        raise ValueError("Expected a successful or explicitly unavailable measurement")
    if raw.get("profile") != "basic-ac-flat-nr":
        raise ValueError("Unexpected or missing AC profile")
    outages = raw.get("outage_line_ids")
    if (not isinstance(outages, list) or any(type(i) is not int for i in outages)
            or type(raw.get("monitor_line_id")) is not int):
        raise ValueError("Returned line IDs must be native integer labels")
    finite(raw.get("limit_mva"), "limit_mva")
    if any(raw.get(k) != v for k, v in args.items()):
        raise ValueError("Returned outage, monitor or rating differs from request")
    if any(type(raw.get(k)) is not int or raw[k] != line[k] for k in ("from_bus", "to_bus")):
        raise ValueError("Source-oriented line endpoints differ")
    pf, qf, pt, qt = (finite(raw.get(k), k) for k in POWER)
    sf, st = math.hypot(pf, qf), math.hypot(pt, qt)
    maximum = max(sf, st)
    margin = args["limit_mva"] - maximum
    for k, target in (("s_from_mva", sf), ("s_to_mva", st), ("max_terminal_mva", maximum),
                      ("margin_mva", margin)):
        if not math.isclose(finite(raw.get(k), k), target, rel_tol=1e-9, abs_tol=1e-8):
            raise ValueError(f"{k} differs from reconstructed oriented terminal powers")
    if raw.get("overload") is not (margin < 0):
        raise ValueError("Reported verdict differs from strict MVA rating comparison")
    return {"status": "assessed", "overload": margin < 0, "margin_mva": margin,
            "max_terminal_mva": maximum, **dict(zip(POWER, (pf, qf, pt, qt), strict=True))}


async def compare_revisions(source, outage_line_ids, monitor_line_id, limit_mva, before, after, *,
                            power_tolerance=1e-5):
    """Run both revisions on identical, immutable bytes; retain outcomes independently."""
    if not isinstance(source, bytes):
        raise TypeError("Provide the exact bytes of one native pandapower JSON source")
    if not before.label or not after.label or before.label == after.label:
        raise ValueError("Provide distinct labels for before and after")
    tolerance = finite(power_tolerance, "power_tolerance")
    limit = finite(limit_mva, "limit_mva")
    if tolerance < 0 or limit <= 0:
        raise ValueError("Power tolerance must be nonnegative and MVA limit positive")
    mapping = source_mapping(source, outage_line_ids, monitor_line_id)
    args = {"outage_line_ids": list(outage_line_ids), "monitor_line_id": monitor_line_id, "limit_mva": limit}
    sha = hashlib.sha256(source).hexdigest()

    async def run(revision):
        report = {"revision": revision.label}
        try:
            observation = copy.deepcopy(await revision.assess(source, copy.deepcopy(args)))
            report["provenance"] = observation["provenance"]
            if not report["provenance"] or not isinstance(report["provenance"], dict):
                raise ValueError("Adapter provenance missing")
            if observation.get("source_sha256") != sha:
                raise ValueError("Adapter did not bind its received source to the expected input")
            report["source_sha256"] = sha
            report["measurement"] = verify(observation["result"], args, mapping[-1])
        except Exception as exc:  # noqa: BLE001 -- an injected backend failure is a reportable outcome
            report["measurement"] = {"status": "error", "message": f"{type(exc).__name__}: {exc}"}
        return report

    first, second = await asyncio.gather(run(before), run(after))
    a, b = (r["measurement"] for r in (first, second))
    comparison = {"classification": "unassessed"}
    if a["status"] == b["status"] == "assessed":
        gaps = {k: abs(a[k] - b[k]) for k in POWER}
        if a["overload"] != b["overload"]:
            near = min(abs(a["margin_mva"]), abs(b["margin_mva"])) <= tolerance
            outcome = "verdict_flip_near_rating" if near else "verdict_flip"
        else:
            outcome = "same_verdict_changed_powers" if max(gaps.values()) > tolerance else "agreement"
        comparison = {"classification": outcome, "absolute_terminal_differences": gaps,
                      "change_in_max_terminal_mva": b["max_terminal_mva"] - a["max_terminal_mva"]}
    return {"source_sha256": sha, "source_bytes": len(source), "native_line_rows": mapping,
            "case_arguments": args, "power_tolerance": tolerance, "before": first, "after": second,
            "comparison": comparison}
