"""Static analysis, dependency, secret, configuration and image scans.

    python scripts/scan.py [--images]

Raw reports go to evidence/raw (ignored by version control, because they contain local paths).
A path-free summary goes to evidence/scan-summary.json, and with --images a CycloneDX bill of
materials for each image goes to evidence/sbom. Exits non-zero on any unexplained finding.
Tool rules and vulnerability databases are downloaded; no source code leaves this machine.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "evidence/raw"
SBOM = ROOT / "evidence/sbom"
SKIP = "node_modules,.venv,dist,evidence,tests/fixtures/generated"
PACKS = ("p/python", "p/typescript", "p/react", "p/owasp-top-ten", "p/security-audit", "p/secrets", "p/dockerfile", "p/docker-compose", "p/nginx", "p/sql-injection")
IMAGES = ("api", "agent", "worker", "trainer", "connector", "web")
ONE_AT_A_TIME = Lock()  # Trivy cannot share its cache between processes


def execute(command: list[str], cwd: Path = ROOT) -> tuple[int, str]:
    program = shutil.which(command[0])
    if program is None:
        return 127, f"{command[0]} is not installed"
    env = os.environ | {"PYTHONUTF8": "1", "SEMGREP_SEND_METRICS": "off"}
    done = subprocess.run([program, *command[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    return done.returncode, done.stdout + done.stderr


def load(name: str) -> dict | list | None:
    try:
        return json.loads((RAW / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def relative(path: str) -> str:
    return path.replace("\\", "/").replace(ROOT.as_posix() + "/", "").removeprefix("./")


def semgrep() -> tuple[list, str | None]:
    out = "semgrep.json"
    _, text = execute(["semgrep", "scan", "--metrics=off", "--disable-version-check", "--quiet", "--json", "-o", str(RAW / out),
                       *(f"--config={p}" for p in PACKS), *(f"--exclude={p}" for p in SKIP.split(",")), "."])
    report = load(out)
    if not isinstance(report, dict):
        return [], text[-400:]
    blocking = [e for e in report["errors"] if e.get("level") == "error"]
    found = [{"rule": r["check_id"].split(".")[-1], "severity": r["extra"]["severity"], "where": f"{relative(r['path'])}:{r['start']['line']}"} for r in report["results"]]
    return found, f"{len(blocking)} files could not be fully parsed" if blocking else None


def bandit() -> tuple[list, str | None]:
    _, text = execute(["uvx", "bandit", "-q", "-r", "packages", "apps/api", "apps/worker", "scripts", "-f", "json", "-o", str(RAW / "bandit.json")])
    report = load("bandit.json")
    if not isinstance(report, dict):
        return [], text[-400:]
    return [{"rule": r["test_id"], "severity": r["issue_severity"], "where": f"{relative(r['filename'])}:{r['line_number']}"} for r in report["results"]], None


def gitleaks() -> tuple[list, str | None]:
    code, text = execute(["gitleaks", "dir", ".", "--no-banner", "--redact", "--config", "infra/gitleaks.toml", "--report-format", "json", "--report-path", str(RAW / "gitleaks.json")])
    report = load("gitleaks.json")
    if report is None:
        return [], text[-400:]
    return [{"rule": r["RuleID"], "severity": "HIGH", "where": f"{relative(r['File'])}:{r['StartLine']}"} for r in report], None if code in (0, 1) else text[-400:]


def trivy(name: str, args: list[str]) -> tuple[list, str | None]:
    out = f"trivy-{name}.json"
    with ONE_AT_A_TIME:
        _, text = execute(["trivy", *args, "--quiet", "--format", "json", "--output", str(RAW / out)])
    report = load(out)
    if not isinstance(report, dict):
        return [], text[-400:]
    found = []
    for result in report.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            found.append({"rule": v["VulnerabilityID"], "severity": v["Severity"], "where": f"{v['PkgName']} {v['InstalledVersion']}", "fixed_in": v.get("FixedVersion", "")})
        for m in result.get("Misconfigurations") or []:
            found.append({"rule": m["ID"], "severity": m["Severity"], "where": relative(result["Target"])})
    return found, None


def image(name: str) -> tuple[list, str | None]:
    reference = f"luna-agent/{name}:local"
    found, problem = trivy(f"image-{name}", ["image", "--scanners", "vuln", "--ignore-unfixed", "--severity", "HIGH,CRITICAL", reference])
    with ONE_AT_A_TIME:
        code, text = execute(["trivy", "image", "--quiet", "--format", "cyclonedx", "--output", str(SBOM / f"{name}.cdx.json"), reference])
    return found, problem or (text[-400:] if code else None)


def npm_audit() -> tuple[list, str | None]:
    _, text = execute(["npm", "audit", "--json"], ROOT / "apps/web")
    try:
        report = json.loads(text[text.index("{"):])
    except ValueError:
        return [], text[-400:]
    return [{"rule": "npm-audit", "severity": v["severity"].upper(), "where": n} for n, v in report.get("vulnerabilities", {}).items()], None


def main() -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    skip = [a for d in SKIP.split(",") for a in ("--skip-dirs", d)]
    jobs = {
        "semgrep": semgrep, "bandit": bandit, "gitleaks": gitleaks, "npm audit": npm_audit,
        "trivy dependencies": lambda: trivy("fs", ["fs", "--scanners", "vuln", *skip, "."]),
        "trivy configuration": lambda: trivy("config", ["config", *skip, "."]),
    }
    if "--images" in sys.argv:
        SBOM.mkdir(parents=True, exist_ok=True)
        jobs |= {f"trivy image {name}": lambda name=name: image(name) for name in IMAGES}
    accepted = json.loads((ROOT / "infra/scan-accepted.json").read_text(encoding="utf-8"))
    summary, open_findings = {}, 0
    with ThreadPoolExecutor(3) as pool:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
    for name, future in futures.items():
        found, problem = future.result()
        for item in found:
            item["accepted"] = next((a["reason"] for a in accepted if a["rule"] == item["rule"] and a["where"] in item["where"]), None)
        unexplained = [i for i in found if not i["accepted"]]
        open_findings += len(unexplained) + (1 if problem else 0)
        summary[name] = {"findings": len(found), "accepted": len(found) - len(unexplained), "open": unexplained, "problem": problem}
        print(f"{name}: {len(found)} found, {len(found) - len(unexplained)} accepted, {len(unexplained)} open" + (f"  PROBLEM: {problem}" if problem else ""))
        for item in unexplained:
            print("   ", item["severity"], item["rule"], item["where"], item.get("fixed_in", ""))
    (ROOT / "evidence/scan-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 1 if open_findings else 0


if __name__ == "__main__":
    sys.exit(main())
