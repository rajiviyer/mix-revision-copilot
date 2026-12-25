"""Command-line interface to the local project capability."""

import argparse
import sys

from .project import ImportErrorDetail, create_project


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a local Mix Revision Copilot project.")
    parser.add_argument("destination", help="New project directory (must not already exist)")
    parser.add_argument("stems", nargs="+", help="Aligned source WAV files, referenced in place")
    parser.add_argument("--confirm-aligned", action="store_true", help="Confirm shared frame-zero alignment")
    parser.add_argument("--no-protected-regions", action="store_true", help="Confirm the project has no protected regions")
    args = parser.parse_args(argv)
    try:
        manifest = create_project(args.destination, args.stems,
                                  alignment_confirmed=args.confirm_aligned,
                                  no_protected_regions=args.no_protected_regions)
    except ImportErrorDetail as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    print(f"Created project {manifest['project_id']} with {len(manifest['stems'])} stems.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
