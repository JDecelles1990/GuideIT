"""Opt-in standalone CLI smoke benchmark for local Ollama Playbook Editor AI.

Not collected by pytest. Run manually when Ollama is running locally:
    python tools/smoke_ollama_editor.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from guideit_master.guideit.playbook_serializer import parse_playbook_md
from guideit_master.paths import get_bundle_dir
from guideit_master.services.catalog_context_builder import CatalogContextBuilder
from guideit_master.services.playbook_ollama_service import OllamaConfig, PlaybookOllamaService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test PlaybookOllamaService locally.")
    parser.add_argument(
        "--playbook",
        default="playbooks/01_Identity_AD_Entra/id-001-account-lockout.md",
        help="Relative path to a bundled playbook under repo root.",
    )
    args = parser.parse_args(argv)

    config = OllamaConfig.from_env()
    builder = CatalogContextBuilder(root_dir=get_bundle_dir())
    service = PlaybookOllamaService(config=config, context_builder=builder)

    print(f"Checking Ollama at {config.base_url} (model={config.model})...")
    health = service.check_health()
    print(json.dumps(health.__dict__, indent=2, ensure_ascii=False))
    if not health.available:
        print("Ollama is offline. Start Ollama and retry.", file=sys.stderr)
        return 1
    if not health.model_installed:
        print(f"Model '{config.model}' not installed. Run: ollama pull {config.model}", file=sys.stderr)
        return 1

    pb_path = (get_bundle_dir() / args.playbook).resolve()
    rel_short = pb_path.relative_to(get_bundle_dir() / "playbooks").as_posix()
    draft = parse_playbook_md(pb_path.read_text(encoding="utf-8"), source_rel_path=rel_short)

    t0 = time.perf_counter()
    suggestions = service.suggest_metadata_and_links(draft)
    dt_suggest = (time.perf_counter() - t0) * 1000.0
    print(f"\n=== suggest_metadata_and_links ({dt_suggest:.0f} ms) ===")
    print(f"Usage: {json.dumps(service.last_usage, ensure_ascii=False)}")
    print(suggestions.model_dump_json(indent=2))

    t1 = time.perf_counter()
    updates = service.generate_bilingual_updates(draft)
    dt_updates = (time.perf_counter() - t1) * 1000.0
    print(f"\n=== generate_bilingual_updates ({dt_updates:.0f} ms) ===")
    print(f"Usage: {json.dumps(service.last_usage, ensure_ascii=False)}")
    print(updates.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
