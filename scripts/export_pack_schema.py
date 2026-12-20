"""Export the ``adra-rules-pack`` contract: its JSON Schema, and check the example packs.

    python scripts/export_pack_schema.py           # write the schema file
    python scripts/export_pack_schema.py --check   # exit 1 when the schema file is missing
                                                   # or stale, or an example pack is invalid

The owner of the contract is ``adra/rules_pack.py``; this script renders it to
``docs/contracts/adra-rules-pack.schema.json``. ``--check`` is a byte comparison of the
schema file, then validates every example pack under ``docs/contracts/examples/packs/``
against the schema and loads it with the engine's loader.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adra.rules_pack import (
    PACK_CONTRACT_NAME,
    PACK_CONTRACT_VERSION,
    PackError,
    load_pack,
    pack_schema,
    read_pack_document,
)

CONTRACTS = REPO_ROOT / "docs" / "contracts"
SCHEMA_FILE = CONTRACTS / "adra-rules-pack.schema.json"
EXAMPLE_PACKS = CONTRACTS / "examples" / "packs"


def rendered() -> str:
    return json.dumps(pack_schema(), indent=2, ensure_ascii=False) + "\n"


def check_examples() -> list[str]:
    """Every example pack validates against the schema and loads; the problems found."""
    import jsonschema

    validator = jsonschema.Draft202012Validator(pack_schema())
    problems: list[str] = []
    packs = sorted(p for p in EXAMPLE_PACKS.iterdir() if p.is_dir()) if EXAMPLE_PACKS.is_dir() \
        else []
    if not packs:
        problems.append("no example pack under docs/contracts/examples/packs")
    for pack in packs:
        try:
            errors = sorted(validator.iter_errors(read_pack_document(pack)),
                            key=lambda e: list(e.path))
            if errors:
                problems.append(f"{pack.name}: {errors[0].message}")
                continue
            load_pack(pack)
        except PackError as exc:
            problems.append(f"{pack.name}: {exc}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="exit 1 when the schema is stale or an example pack is invalid")
    args = parser.parse_args(argv)
    text = rendered()
    if args.check:
        failed = False
        if not SCHEMA_FILE.is_file() or SCHEMA_FILE.read_text(encoding="utf-8") != text:
            print(f"stale or missing: {SCHEMA_FILE.relative_to(REPO_ROOT).as_posix()}")
            print("run: python scripts/export_pack_schema.py")
            failed = True
        for problem in check_examples():
            print(f"invalid example pack: {problem}")
            failed = True
        if failed:
            return 1
        count = len([p for p in EXAMPLE_PACKS.iterdir() if p.is_dir()])
        print(f"{PACK_CONTRACT_NAME} {PACK_CONTRACT_VERSION}: schema is current and "
              f"{count} example packs validate and load")
        return 0
    SCHEMA_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_FILE.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_FILE.relative_to(REPO_ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
