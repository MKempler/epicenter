"""Build the console as a static site: replay and evidence, no server.

    python scripts/build_static.py              # writes site/
    python -m http.server -d site 8000          # http://127.0.0.1:8000

site/index.html is the homepage (static/home.html), with its results filled in
from the same recorded runs the Evidence view shows, and its header copied
from the console's (the CSS between the masthead markers and the
<header class="mast"> markup), so the two pages share one header. The console is served at
site/replay/. Every JSON response the replay and evidence views read is
written to a file under site/replay/api/, using the API's own handlers on the committed records under
runs/, so the static site shows exactly what the server would. The console
is marked static, which hides the live lab and the user study (both need a
server) and makes it read those files instead of calling /api/.

The benchmark's answer is never inside a replay bundle: it sits in a
separate <case>.answer.json that the console fetches only on Reveal.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ANCHORS = {"": "inject", "detector": "detector", "detector+logs": "detector-logs"}
STATIC_MARK = '<meta name="epicenter-static" content="1">'
# The homepage shows the full agent on each suite: RE1 has metrics only, RE2 and RE3 add logs and traces.
HOME_RANKERS = [("Spark agent", {"RE1": "spark-agent", "RE2": "spark-agent-all", "RE3": "spark-agent-all"}),
                ("N-Sigma", "nsigma"), ("No-AI control", "no-ai")]


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, separators=(",", ":"), default=str))


def build(out: Path) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmp) / 'static.db'}"
        from src import api
        from src.db import setup
        api.app.state.engine = setup()

        if out.exists():
            shutil.rmtree(out)
        console = out / "replay"
        api_dir = console / "api"
        counts = {"results": 0, "replays": 0}
        for suite in api.SUITES:
            for anchor, name in ANCHORS.items():
                write(api_dir / "results" / f"{suite}-{name}.json",
                      api.results(suite=suite, anchor=anchor or "inject", part="test"))
                counts["results"] += 1
            write(api_dir / "replays" / suite / "index.json", api.replay_index(suite=suite))
            for entry in api.replay_index(suite=suite)["cases"]:
                case_id = entry["case_id"]
                write(api_dir / "replays" / suite / f"{case_id}.json", api.replay(suite, case_id, reveal=False))
                full = api.replay(suite, case_id, reveal=True)
                write(api_dir / "replays" / suite / f"{case_id}.answer.json",
                      {k: full[k] for k in api.HIDDEN_UNTIL_REVEAL if k in full})
                counts["replays"] += 1
        write(api_dir / "detection.json", api.detection())
        write(api_dir / "trust.json", api.trust())

    html = (ROOT / "static" / "console.html").read_text()
    if "<head>" not in html:
        raise SystemExit("console.html has no <head> to mark as static")
    (console / "index.html").write_text(html.replace("<head>", f"<head>\n{STATIC_MARK}", 1))
    (out / "index.html").write_text(home(api_dir / "results"))
    shutil.copy(ROOT / "media" / "hero.jpg", out / "hero.jpg")
    (out / ".nojekyll").write_text("")      # GitHub Pages: serve files as they are
    return counts


def masthead() -> tuple[str, str]:
    """The console's header, CSS and markup, adapted to sit one level up: no Live tab, no current tab,
    and its view links point into the console."""
    console = (ROOT / "static" / "console.html").read_text()
    css = re.search(r"/\* masthead:start.*?/\* masthead:end \*/", console, re.S)
    markup = re.search(r'<header class="mast">.*?</header>', console, re.S)
    if not (css and markup):
        raise SystemExit("console.html has no masthead block to share")
    markup, n = re.subn(r'\n\s*<a data-view="live"[^>]*>Live</a>', "", markup.group(0))
    markup = markup.replace(' aria-current="page"', "").replace('href="#', 'href="replay/#').replace('href="../"', 'href="./"')
    if n != 1 or 'href="replay/#replay"' not in markup or 'href="replay/#evidence"' not in markup:
        raise SystemExit("console masthead changed shape; update masthead() in build_static.py")
    return css.group(0), markup


def home(results_dir: Path) -> str:
    """The homepage, with top-1 accuracy per suite read from the result files just written."""
    html = (ROOT / "static" / "home.html").read_text()
    css, markup = masthead()
    blocks, total = [], 0
    for suite in ("RE1", "RE2", "RE3"):
        runs = {r["ranker"]: r for r in json.loads((results_dir / f"{suite}-inject.json").read_text())["rankers"]}
        rows, cases = [], None
        for i, (label, ranker) in enumerate(HOME_RANKERS):
            run = runs[ranker[suite] if isinstance(ranker, dict) else ranker]
            cases = cases or run["cases"]
            if run["cases"] != cases:
                raise SystemExit(f"{suite}: homepage rows were scored on different case counts")
            pct = 100 * run["ac1"]
            lo, hi = (100 * x for x in run["ci95"]["ac1"])  # the bootstrap interval the Evidence page shows
            rows.append(f'<div class="bar{" us" if i == 0 else ""}"><span class="who">{label}</span>'
                        f'<span class="track"><i style="width:{pct:.1f}%"></i></span><span class="v">{pct:.1f}%</span>'
                        f'<span class="ci">95% CI {lo:.1f}-{hi:.1f}</span></div>')
        total += cases
        blocks.append(f'      <div class="suite"><header><b>{suite}</b><span>{cases} outages</span></header>\n        '
                      + "\n        ".join(rows) + "\n      </div>")
    e2e, baro = [], []
    for suite in ("RE1", "RE2", "RE3"):
        # end to end: Epicenter's own detector (metrics + logs) picks the window, no fault time given
        run = {r["ranker"]: r for r in json.loads((results_dir / f"{suite}-detector-logs.json").read_text())["rankers"]}["spark-agent-all"]
        lo, hi = (100 * x for x in run["ci95"]["ac1"])
        e2e.append(f"<span class=\"nw\">{suite} {100 * run['ac1']:.1f}% ({lo:.1f}-{hi:.1f})</span>")
        baro.append(100 * {r["ranker"]: r for r in json.loads((results_dir / f"{suite}-inject.json").read_text())["rankers"]}["baro"]["ac1"])
    for mark, value in (("<!--RESULTS-->", "\n".join(blocks)), ("<!--E2E-->", ", ".join(e2e)),
                        ("<!--BARO-->", f"{round(min(baro))}-{round(max(baro))}%"), ("/*MASTHEAD*/", css), ("<!--MASTHEAD-->", markup)):
        if mark not in html:
            raise SystemExit(f"home.html has no {mark}")
        html = html.replace(mark, value)
    html, n = re.subn(r"<!--CASES-->\d+<!--/CASES-->", str(total), html)
    if n != 1:
        raise SystemExit("home.html has no case count to fill")
    return html


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "site")
    parser.add_argument("--cname", help="custom domain for GitHub Pages, e.g. epicenter.watch")
    args = parser.parse_args()
    counts = build(args.out)
    if args.cname:
        (args.out / "CNAME").write_text(args.cname + "\n")
    print(f"wrote {args.out}: {counts['replays']} replays, {counts['results']} result tables")


if __name__ == "__main__":
    main()
