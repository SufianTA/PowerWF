"""Compare two trusted PowerMCP stdio server scripts against one source file."""
import argparse
import asyncio
import hashlib
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from .workflow import Revision, compare_revisions


def unpack(call):
    if call.is_error:
        details = [item.text for item in call.content if getattr(item, "type", None) == "text"]
        return {"status": "unavailable", "overload": None,
                "message": "\n".join(details) if details else "MCP tool reported an error"}
    payload = call.structured_content
    if payload is None:
        if len(call.content) != 1 or getattr(call.content[0], "type", None) != "text":
            raise ValueError("Expected one JSON response")
        payload = json.loads(call.content[0].text)
    if isinstance(payload, dict) and set(payload) == {"result"}:
        payload = payload["result"]
    if not isinstance(payload, dict):
        raise TypeError("Expected a dictionary result")
    return payload


def stdio_revision(label, python, server, timeout):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    script = Path(server).resolve()

    async def assess(source, args):
        # Capture adjacent source and the versions installed in this revision's interpreter.
        sources = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                   for p in sorted(script.parent.glob("*.py"))} if script.is_file() else {}
        provenance = {"server_entrypoint": script.name, "server_module_sha256": sources}
        with tempfile.TemporaryDirectory(prefix="powerwf-line-") as folder:
            snapshot = Path(folder) / "input.json"
            snapshot.write_bytes(source)
            sha = hashlib.sha256(snapshot.read_bytes()).hexdigest()
            params = StdioServerParameters(command=str(python), args=[str(script)], cwd=folder,
                                           env={"POWERIO_MCP_ALLOWED_ROOTS": folder})
            phase = "starting server"
            async def exchange():
                nonlocal phase
                if not script.is_file():
                    raise FileNotFoundError("Missing server script")
                version_probe = ("import json,importlib.metadata as m; print(json.dumps("
                                 "{n:m.version(n) for n in ('pandapower','mcp','powerio')}))")
                versions = await asyncio.to_thread(subprocess.run, [str(python), "-c", version_probe],
                                                   capture_output=True, text=True, timeout=timeout)
                if versions.returncode == 0:
                    provenance["installed_versions"] = json.loads(versions.stdout)
                async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                    init = await session.initialize()
                    provenance.update({"mcp_server_name": init.server_info.name,
                                       "mcp_server_version": init.server_info.version,
                                       "mcp_protocol": init.protocol_version})
                    phase = "loading source"
                    loaded = unpack(await session.call_tool("load_network", {"file_path": str(snapshot)}))
                    if loaded.get("status") != "success":
                        return {"status": "unavailable", "overload": None, "message": loaded.get("message", "Load failed")}
                    phase = "running line assessment"
                    result = unpack(await session.call_tool("assess_line_mva_after_outages", args))
                    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != sha:
                        raise ValueError("Source snapshot changed during the run")
                    return result
            try:
                raw = await asyncio.wait_for(exchange(), timeout=timeout)
            except Exception as exc:  # noqa: BLE001 -- preserve the other revision's independent result
                raw = {"status": "unavailable", "overload": None,
                       "message": f"MCP session failed while {phase} ({type(exc).__name__})"}
            return {"source_sha256": sha, "provenance": provenance, "result": raw}
    return Revision(label, assess)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--case", type=Path, required=True, help="Native pandapower JSON")
    for name in ("before", "after"):
        cli.add_argument(f"--{name}-server", type=Path, required=True)
        cli.add_argument(f"--{name}-label", default=name)
        cli.add_argument(f"--{name}-python", default=sys.executable, help="Python with that server's dependencies")
    cli.add_argument("--outages", nargs=2, type=int, required=True)
    cli.add_argument("--monitor", type=int, required=True)
    cli.add_argument("--limit-mva", type=float, required=True)
    cli.add_argument("--power-tolerance", type=float, default=1e-5)
    cli.add_argument("--timeout", type=float, default=120.0, help="Seconds per server including initialization")
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        cli.error("timeout must be finite and positive")
    endpoints = [stdio_revision(getattr(args, n + "_label"), getattr(args, n + "_python"),
                                getattr(args, n + "_server"), args.timeout) for n in ("before", "after")]
    report = asyncio.run(compare_revisions(args.case.read_bytes(), args.outages, args.monitor, args.limit_mva,
                                           *endpoints, power_tolerance=args.power_tolerance))
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(report, file, allow_nan=False, indent=2)
        file.write("\n")
    outcome = report["comparison"]["classification"]
    print(outcome)
    return 0 if outcome == "agreement" else (2 if outcome == "unassessed" else 1)


if __name__ == "__main__":
    sys.exit(main())
