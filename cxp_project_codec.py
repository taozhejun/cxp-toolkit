"""PKWARE DCL project codec. Requires dclimplode (Python 3.11 tested)."""
import argparse
from pathlib import Path
import dclimplode
from cxp_container import MAGICS, decode, encode


def unpack(data):
    if data[:8] in MAGICS:
        _, data = decode(data)
    elif data[:2] not in (b'\x00\x04', b'\x00\x05', b'\x00\x06',
                          b'\x01\x04', b'\x01\x05', b'\x01\x06'):
        raise ValueError('Unknown CXP compression header')
    result = dclimplode.decompressobj().decompress(data)
    if not result.startswith(b'CXProgVer:='):
        raise ValueError('Decoded data is not a CXP project')
    return result


def pack(project, envelope=True):
    if not project.startswith(b'CXProgVer:='):
        raise ValueError('Expected serialized CXP project')
    compressor = dclimplode.compressobj()
    data = compressor.compress(project) + compressor.flush()
    result = encode(data) if envelope else data
    if unpack(result) != project:
        raise ValueError('Project content round-trip failed')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['unpack', 'pack'])
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--raw-dcl', action='store_true')
    args = parser.parse_args()
    source = args.source.read_bytes()
    result = unpack(source) if args.action == 'unpack' else pack(source, not args.raw_dcl)
    with args.output.open('xb') as stream:
        stream.write(result)
    print(f'{args.action}: {len(source)} -> {len(result)} bytes: {args.output}')


if __name__ == '__main__':
    main()
