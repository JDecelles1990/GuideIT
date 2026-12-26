"""CLI entrypoint to build or rebuild the GuideIT SQLite FTS5 search index."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from guideit_master.guideit.indexer import build_index  # noqa: E402
from guideit_master.guideit.taxonomy_bridge import export_taxonomy_bridge_json  # noqa: E402
from guideit_master.paths import (  # noqa: E402
    ENV_DATA_DIR,
    get_bundle_dir,
    get_guideit_db_path,
    get_taxonomy_bridge_path,
)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Build the GuideIT SQLite FTS5 search index from playbooks/."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Target SQLite database path (default: data/guideit.db).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output build statistics as JSON.",
    )
    args = parser.parse_args(argv)

    bundle_dir = get_bundle_dir()
    target_db = args.db.resolve() if args.db is not None else get_guideit_db_path()
    stats = build_index(bundle_dir, db_path=target_db)

    if args.db is None or os.environ.get(ENV_DATA_DIR):
        bridge_out = get_taxonomy_bridge_path()
    else:
        bridge_out = get_taxonomy_bridge_path(data_dir=target_db.parent)

    bridge_path = export_taxonomy_bridge_json(
        output_path=bridge_out,
        root_dir=bundle_dir,
        db_path=target_db,
    )
    bridge_data = json.loads(bridge_path.read_text(encoding="utf-8"))
    domains = bridge_data.get("domains", [])
    domain_count = len(domains)
    subject_count = sum(len(dom.get("subjects", [])) for dom in domains)

    if args.json:
        payload = stats.to_dict()
        payload["taxonomy_bridge_path"] = str(bridge_path)
        payload["taxonomy_domain_count"] = domain_count
        payload["taxonomy_subject_count"] = subject_count
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(
            f"Indexed {stats.indexed_count} playbook(s) into {stats.db_path} "
            f"(built_at={stats.built_at}, hash={stats.source_hash[:12]})."
        )
        print(
            f"Exported taxonomy bridge to {bridge_path} "
            f"({domain_count} domains, {subject_count} subjects)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
