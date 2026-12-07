"""Separate coverage gates for governance and for the synthetic ML suite.

Control-plane authorization is not averaged with model training. API prediction
routes live in api_server.py and are printed. Client-IP trust is gated on
utils/client_ip.py. The ML gate applies only when this script is called with ``ml``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

AUTH_MIN = 85.0
AUTH_FILES = (
    "src/control_plane/approvals.py",
    "src/control_plane/audit.py",
    "src/control_plane/binding.py",
    "src/control_plane/control_generator.py",
    "src/control_plane/default_policies.py",
    "src/control_plane/evaluator.py",
    "src/control_plane/runtime.py",
    "src/control_plane/store.py",
)
# Individual floors, separate from the 85% aggregate above.
AUTH_CRITICAL = {
    "src/control_plane/approvals.py": 90.0,
    "src/control_plane/runtime.py": 90.0,
}
API_MIN = 85.0
API_FILE = "utils/client_ip.py"
ML_MIN = 80.0
# The synthetic suite trains the EBM and the interpret bridge. Other model and
# monitoring files are printed. Several are 0% because this suite does not
# import them; averaging those zeros is not an 80% measurement of the EBM.
ML_GATED = (
    "src/models/ebm_train.py",
    "src/models/interpret_bridge.py",
)


def _norm(name: str) -> str:
    return name.replace("\\", "/")


def _load() -> dict:
    report = json.loads(Path("coverage.json").read_text(encoding="utf-8"))
    return {_norm(name): info for name, info in report["files"].items()}


def _combined(files: dict, names: tuple[str, ...]) -> float:
    statements = 0
    missing = 0
    for suffix in names:
        matches = [info for name, info in files.items() if name.endswith(suffix)]
        if len(matches) != 1:
            raise SystemExit(f"missing coverage entry for {suffix}")
        summary = matches[0]["summary"]
        statements += int(summary["num_statements"])
        missing += int(summary["missing_lines"])
        print(f"  {suffix}: {float(summary['percent_covered']):.2f}%")
    if statements == 0:
        raise SystemExit("authorization files have no statements")
    return 100.0 * (statements - missing) / statements


def governance(files: dict) -> int:
    failed = False
    print("authorization and control-plane store:")
    try:
        percent = _combined(files, AUTH_FILES)
    except SystemExit as exc:
        print(exc)
        return 1
    print(f"authorization line coverage: {percent:.2f}% (minimum {AUTH_MIN:.0f}%)")
    if percent + 1e-9 < AUTH_MIN:
        failed = True
    for suffix, minimum in AUTH_CRITICAL.items():
        matches = [info for name, info in files.items() if name.endswith(suffix)]
        if len(matches) != 1:
            print(f"missing coverage entry for {suffix}")
            failed = True
            continue
        file_percent = float(matches[0]["summary"]["percent_covered"])
        status = "ok" if file_percent + 1e-9 >= minimum else "below minimum"
        print(f"critical {suffix}: {file_percent:.2f}% (minimum {minimum:.0f}%) {status}")
        if status != "ok":
            failed = True
    client_ip = next((info for name, info in files.items() if name.endswith(API_FILE)), None)
    if client_ip is None:
        print(f"missing coverage entry for {API_FILE}")
        return 1
    client_percent = float(client_ip["summary"]["percent_covered"])
    client_status = "ok" if client_percent + 1e-9 >= API_MIN else "below minimum"
    print(f"{API_FILE}: {client_percent:.2f}% (minimum {API_MIN:.0f}%) {client_status}")
    if client_status != "ok":
        failed = True
    api = next((info for name, info in files.items() if name.endswith("api_server.py")), None)
    if api is not None:
        print(
            "api_server.py file coverage "
            f"{float(api['summary']['percent_covered']):.2f}% "
            "(prediction routes are not the authorization gate)"
        )
    print("other measured files:")
    gated = {path.rsplit("/", 1)[-1] for path in AUTH_FILES}
    gated.add("api_server.py")
    for name in sorted(files):
        if name.rsplit("/", 1)[-1] in gated:
            continue
        print(f"  {name}: {float(files[name]['summary']['percent_covered']):.2f}%")
    return 1 if failed else 0


def ml(files: dict) -> int:
    failed = False
    print("ML, features, and monitoring:")
    for name in sorted(files):
        rooted = f"/{name}"
        if not any(token in rooted for token in ("/src/models/", "/src/data_processing/", "/src/monitoring/")):
            continue
        print(f"  {name}: {float(files[name]['summary']['percent_covered']):.2f}%")
    for suffix in ML_GATED:
        matches = [info for name, info in files.items() if name.endswith(suffix)]
        if len(matches) != 1:
            print(f"missing coverage entry for {suffix}")
            failed = True
            continue
        percent = float(matches[0]["summary"]["percent_covered"])
        status = "ok" if percent + 1e-9 >= ML_MIN else "below minimum"
        print(f"gated {suffix}: {percent:.2f}% (minimum {ML_MIN:.0f}%) {status}")
        if status != "ok":
            failed = True
    return 1 if failed else 0


def main() -> int:
    suite = sys.argv[1] if len(sys.argv) > 1 else "governance"
    files = _load()
    if suite == "governance":
        return governance(files)
    if suite == "ml":
        return ml(files)
    print("usage: coverage_gate.py [governance|ml]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
