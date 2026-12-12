"""CXP outer envelope only; inner project serialization is not implemented.

Evidence: .work/cxpfblck.txt, CX-P 9.7.3.1 sub_125ACA30.
"""
import argparse
import hashlib
import json
from pathlib import Path

MAGICS = (b'CXPFBLCK', b'CX-Pv401', b'CXLHDR10')


def decode(data):
    magic = data[:8]
    if magic not in MAGICS:
        raise ValueError('Unsupported or truncated CXP envelope')
    if magic == b'CXPFBLCK':
        body = bytes(((c ^ 0x40) + 0x80) & 255 for c in data[8:])
    elif magic == b'CX-Pv401':
        body = bytes((c + 0x80) & 255 for c in data[8:])
    else:
        body = bytes(c ^ 1 for c in data[8:])
    return magic, body


def encode(body, magic=b'CXPFBLCK'):
    if magic == b'CXPFBLCK':
        payload = bytes(((p + 0x80) & 255) ^ 0x40 for p in body)
    elif magic == b'CX-Pv401':
        payload = bytes((p + 0x80) & 255 for p in body)
    elif magic == b'CXLHDR10':
        payload = bytes(p ^ 1 for p in body)
    else:
        raise ValueError('Unsupported CXP envelope')
    return magic + payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--decoded-output', type=Path)
    args = parser.parse_args()
    data = args.source.read_bytes()
    magic, body = decode(data)
    if encode(body, magic) != data:
        raise RuntimeError('Envelope round-trip failed')
    if args.decoded_output:
        with args.decoded_output.open('xb') as stream:
            stream.write(body)
    print(json.dumps(dict(source=str(args.source.resolve()), size=len(data),
                         sha256=hashlib.sha256(data).hexdigest(),
                         magic=magic.decode('ascii'), outer_roundtrip=True,
                         inner_serialization='not implemented'), indent=2))


if __name__ == '__main__':
    main()
