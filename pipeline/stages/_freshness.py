"""Track which stage outputs are stale relative to the stages they were derived from.

The failure this prevents is quiet and expensive. The executive pipeline is a chain — corpus →
frames → ledger → links → verdicts → web payload — and re-running one stage silently
invalidates every stage after it. Today that chaining was done by hand, and getting it wrong
does not raise: the published payload just mixes vintages, pairing (say) newly decomposed
promise components with verdicts written against the old ones. Every row still renders. The
reasoning simply stops matching the promise it is reasoning about, and nothing anywhere says so.

So each stage stamps the mtimes of the inputs it read, and the runner compares them before it
runs. Cheap, and it turns an invisible correctness bug into a message.
"""

import json
from pathlib import Path

OUTPUT = Path(__file__).parent.parent / "output"

# Which stage output dirs feed which. The runner walks this to find what a re-run invalidates.
DEPENDENCIES: dict[str, list[str]] = {
    "campaign_corpus": [],
    "actions": [],
    "extract": ["e1_campaign_corpus"],
    "select": ["e1_campaign_corpus", "e3_frames"],
    "frame_actions": ["e2_actions"],
    "link": ["e4_ledger", "e2_actions", "e5_action_frames"],
    "adjudicate": ["e4_ledger", "e6_links", "e2_actions"],
    "publish": ["e4_ledger", "e6_links", "e7_verdicts"],
}

STAGE_OUTPUT_DIR: dict[str, str] = {
    "campaign_corpus": "e1_campaign_corpus",
    "actions": "e2_actions",
    "extract": "e3_frames",
    "select": "e4_ledger",
    "frame_actions": "e5_action_frames",
    "link": "e6_links",
    "adjudicate": "e7_verdicts",
    "publish": "e9_web",
}


def _newest_mtime(dirname: str) -> float:
    d = OUTPUT / dirname
    files = list(d.glob("*.json")) if d.exists() else []
    return max((f.stat().st_mtime for f in files), default=0.0)


def stale_stages(order: list[str]) -> list[tuple[str, list[str]]]:
    """[(stage, [inputs newer than its output])] for every stage with out-of-date output.

    Only reports stages that have actually run — a stage with no output yet is not stale, it
    is simply pending, and conflating the two would cry wolf on a fresh checkout.
    """
    out: list[tuple[str, list[str]]] = []
    for stage in order:
        produced = _newest_mtime(STAGE_OUTPUT_DIR[stage])
        if produced == 0.0:
            continue
        newer = [dep for dep in DEPENDENCIES.get(stage, []) if _newest_mtime(dep) > produced]
        if newer:
            out.append((stage, newer))
    return out


def downstream_of(stage: str, order: list[str]) -> list[str]:
    """Stages that must re-run after `stage`, in pipeline order. Backs `--from`."""
    if stage not in order:
        return []
    start = order.index(stage)
    return order[start:]


def write_manifest(output_dir: Path, stage: str, extra: dict | None = None) -> None:
    """Record what this stage was built from, for provenance a human can read later."""
    manifest = {
        "stage": stage,
        "inputs": {dep: _newest_mtime(dep) for dep in DEPENDENCIES.get(stage, [])},
        **(extra or {}),
    }
    (output_dir / "_manifest.json").write_text(json.dumps(manifest, indent=2))
