"""One command for CI status, sanity, live checks and test regression.

    python scripts/regress.py                    # everything (~30 min, mostly pytest)
    python scripts/regress.py --quick            # skip the full pytest run
    python scripts/regress.py --update-baseline  # accept current failures

(python = .venv\\Scripts\\python.exe)

Regression = a test failing now that is not in .regress-baseline.txt (this PC's
known failures: POSIX/macOS-only, live APIs). New failures are re-run once alone
so order-dependent flakes don't count. Exit code 1 if anything fails.
"""

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / ".regress-baseline.txt"  # local only (.git/info/exclude)
REPO = "codeWithNitish01/OpenUltron"
API, HUD = "http://127.0.0.1:8001", "http://localhost:5174"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
problems: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
    if not ok:
        problems.append(name)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **kw,
    )


def http(
    path: str, body: dict | None = None, origin: str = HUD, host: str = ""
) -> tuple[int, str]:
    req = urllib.request.Request(
        API + path,
        method="POST" if body is not None else "GET",
        data=json.dumps(body).encode() if body is not None else None,
    )
    req.add_header("Origin", origin)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except OSError as e:
        return 0, str(e)


def ask(q: str) -> str:
    code, text = http(
        "/v1/ultron/reply",
        {"conversation_id": "regress", "messages": [{"role": "user", "content": q}]},
    )
    return json.loads(text).get("text", "") if code == 200 else f"HTTP {code}"


def ci() -> None:
    print("CI (OpenUltron main)")
    r = run(
        [
            "gh",
            "run",
            "list",
            "-R",
            REPO,
            "-b",
            "main",
            "-L",
            "20",
            "--json",
            "name,status,conclusion,headSha",
        ]
    )
    if r.returncode:
        return check("gh run list", False, r.stderr.strip()[:200])
    runs = json.loads(r.stdout)
    head = runs[0]["headSha"] if runs else ""
    for w in {x["name"]: x for x in reversed(runs) if x["headSha"] == head}.values():
        if w["status"] != "completed":
            print(f"  ....  {w['name']} still running on {head[:7]}")
        else:
            check(
                f"{w['name']} @ {head[:7]}",
                w["conclusion"] in ("success", "skipped"),
                w["conclusion"],
            )
    prs = run(["gh", "pr", "list", "-R", REPO, "--json", "number,title"]).stdout
    print(f"  info  open PRs: {[p['number'] for p in json.loads(prs or '[]')]}")


def sanity() -> None:
    print("Sanity")
    for args in (
        ["check", "src", "tests"],
        ["format", "--check", "src", "tests"],
    ):  # same as CI lint job
        r = run(["uvx", "ruff", *args])
        check(
            "ruff " + args[0],
            r.returncode == 0,
            (r.stdout + r.stderr).strip().splitlines()[-1:][0] if r.returncode else "",
        )
    r = subprocess.run(
        "npx tsc --noEmit -p .",
        cwd=ROOT / "frontend",
        shell=True,  # npx is a .cmd on Windows
        capture_output=True,
        text=True,
    )
    check("frontend tsc", r.returncode == 0, r.stdout.strip()[:200])
    r = run(
        [
            "git",
            "grep",
            "-I",
            "-i",
            "-l",
            "-P",
            r"(?<![Oo]pen)(?<!OPEN)(?<!open-)(?<!Open-)jarvis",
            "--",
            ".",
            ":!LICENSE",
            ":!NOTICE",
            ":!scripts/regress.py",
        ]
    )
    check("no Jarvis traces", not r.stdout.strip(), r.stdout.strip()[:200])
    r = run([PY, "-c", "import ultron.server.app, ultron.ultron_desktop"])
    check("imports", r.returncode == 0, r.stderr.strip()[-200:])


def live() -> None:
    print("Live (running Ultron)")
    code, _ = http("/health")
    check("API health :8001", code == 200)
    if code != 200:
        return
    try:
        with urllib.request.urlopen(HUD + "/ultron", timeout=10) as r:
            check("HUD :5174", r.status == 200)
    except OSError as e:
        check("HUD :5174", False, str(e))
    for route in ("apps", "actions", "events", "bugbounty"):
        check(f"GET /v1/ultron/{route}", http(f"/v1/ultron/{route}")[0] == 200)
    # security guards (403 = blocked); 5173 is the trading bot's UI
    check(
        "blocks origin :5173",
        http("/v1/ultron/reply", {"messages": []}, origin="http://localhost:5173")[0]
        == 403,
    )
    check(
        "blocks foreign origin",
        http("/v1/ultron/reply", {"messages": []}, origin="https://evil.com")[0] == 403,
    )
    check("blocks DNS rebinding", http("/v1/ultron/apps", host="evil.com")[0] == 403)
    t = ask("what time is it")
    check("instant answer", bool(re.search(r"\d{1,2}:\d{2}", t)), t[:60])
    t = ask(
        "Reply with just the word OK."
    )  # ponytail: one cloud round trip proves OmniRoute + ultron-free combo
    check("cloud brain (OmniRoute)", bool(t) and not t.startswith("HTTP"), t[:60])
    code, wav = http("/v1/ultron/speak", {"text": "Ultron online."})
    check("voice /speak", code == 200 and len(wav) > 1000)


def failures(out: str) -> set[str]:
    return {m.group(1) for m in re.finditer(r"^(?:FAILED|ERROR) (\S+)", out, re.M)}


def regression(update: bool) -> None:
    print("Regression (full pytest, ~30 min)")
    r = run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE"])
    print("  info  " + (r.stdout.strip().splitlines() or ["no output"])[-1])
    now = failures(r.stdout)
    if update or not BASELINE.exists():
        BASELINE.write_text("\n".join(sorted(now)) + "\n", encoding="utf-8")
        return print(f"  info  baseline saved: {len(now)} known failures")
    base = set(BASELINE.read_text(encoding="utf-8").split())
    new = sorted(now - base)
    if new:  # re-run alone: order-dependent flakes pass here
        again = run([PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE", *new])
        new = sorted(failures(again.stdout) & set(new))
    check(
        "no new test failures",
        not new,
        "\n        " + "\n        ".join(new) if new else "",
    )
    fixed = sorted(base - now)
    if fixed:
        print(
            f"  info  {len(fixed)} baseline failures now pass; "
            "run --update-baseline to accept"
        )


if __name__ == "__main__":
    ci()
    sanity()
    live()
    if "--quick" not in sys.argv:
        regression("--update-baseline" in sys.argv)
    print(f"\n{'ALL GOOD' if not problems else 'PROBLEMS: ' + ', '.join(problems)}")
    sys.exit(1 if problems else 0)
