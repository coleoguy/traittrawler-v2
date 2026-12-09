"""CLI entrypoint for inspecting ontologies, profiling spreadsheets, and checking local compute."""

from __future__ import annotations

import argparse
import json

from traittrawler.bootstrap.ontology_compiler import compile_linkml_from_ontology
from traittrawler.bootstrap.ontology_loader import audit_ontology_hygiene, load_ontology
from traittrawler.bootstrap.spreadsheet_profiler import profile_spreadsheet
from traittrawler.providers.cli_bridge import detect_installed_clis
from traittrawler.providers.cloud_api import KeychainVault
from traittrawler.providers.local_mlx import detect_local_hardware


def main() -> int:
    parser = argparse.ArgumentParser(prog="traittrawler", description="TraitTrawler 2.0 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ont = sub.add_parser("inspect-ontology", help="Load an ontology snapshot and run hygiene audit")
    p_ont.add_argument("source", help="Path to OLS4 snapshot dir, .obo, .owl, or .tsv")
    p_ont.add_argument("--compile-slug", default=None, help="Compile LinkML YAML & Rulebook for slug")

    p_ss = sub.add_parser("profile-spreadsheet", help="Profile a lab spreadsheet against an ontology")
    p_ss.add_argument("spreadsheet", help="Path to .csv, .tsv, or .xlsx")
    p_ss.add_argument("--ontology", default=None, help="Optional ontology snapshot path")

    sub.add_parser("detect-compute", help="Inspect local Apple Silicon hardware, CLIs, and API keys")

    p_srv = sub.add_parser("serve", help="Launch the TraitTrawler 2.0 local web GUI & API server")
    p_srv.add_argument("--data-dir", default="~/.traittrawler-v2", help="Local database & blob directory")
    p_srv.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=8420, help="Bind port (default 8420)")

    args = parser.parse_args()

    if args.cmd == "inspect-ontology":
        graph = load_ontology(args.source)
        report = audit_ontology_hygiene(graph)
        print(json.dumps(report.model_dump(), indent=2))
        if args.compile_slug:
            compiled = compile_linkml_from_ontology(graph, project_slug=args.compile_slug)
            print(f"\nCompiled {len(compiled.slots)} slots (sha256={compiled.content_sha256[:12]})")
            print(compiled.linkml_yaml[:1200])
        return 0

    if args.cmd == "profile-spreadsheet":
        ont = load_ontology(args.ontology) if args.ontology else None
        prof = profile_spreadsheet(args.spreadsheet, ontology=ont)
        print(json.dumps(prof.model_dump(), indent=2))
        return 0

    if args.cmd == "detect-compute":
        hw = detect_local_hardware()
        clis = detect_installed_clis()
        vault = KeychainVault()
        api_status = {v: vault.has_key(v) for v in ("anthropic", "openai", "gemini", "openrouter")}
        print(
            json.dumps(
                {
                    "hardware": hw.model_dump(),
                    "subscription_clis": [c.model_dump() for c in clis],
                    "keychain_api_keys": api_status,
                },
                indent=2,
            )
        )
        return 0

    if args.cmd == "serve":
        import uvicorn

        from traittrawler.api.app import create_app

        app = create_app(data_dir=args.data_dir)
        print(f"TraitTrawler 2.0 GUI -> http://{args.host}:{args.port}")
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
