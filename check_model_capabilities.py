"""Preflight an input spec or serialized project without opening CX-Programmer."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / '.deps')]
from cxp_project_codec import unpack
from model_capabilities import check_source, check_spec, model_from_source
from generate_cxp import infer_tc_binary, rung_instructions, validate_spec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument('--project', type=Path)
    sources.add_argument('--input', type=Path)
    parser.add_argument('--template', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--kbase', action='store_true', help='Also validate instructions via OMRON KBaseEngine COM')
    parser.add_argument('--force', '--overwrite', dest='force', action='store_true')
    args = parser.parse_args()
    template = unpack(args.template.read_bytes()) if args.template else None
    model = model_from_source(template) if template else None
    if args.project:
        report = check_source(unpack(args.project.read_bytes()), model, use_kbase=args.kbase)
    else:
        if template is None:
            parser.error('--input requires --template')
        spec = validate_spec(json.loads(args.input.read_text(encoding='utf-8-sig')), model=model)
        inferred = infer_tc_binary(spec)
        mode = re.search(rb'TCSettingBinary:=(\d+);', template)
        binary = inferred if inferred is not None else bool(mode and int(mode[1]))
        report = check_spec(spec, model, rung_instructions, binary, use_kbase=args.kbase)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        open_mode = 'w' if args.force else 'x'
        with args.report.open(open_mode, encoding='utf-8') as stream:
            stream.write(output)
    print(output)
    return 0 if report['can_proceed'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
