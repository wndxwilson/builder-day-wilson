"""Download the full competition dataset from the host machine."""
import argparse
from pathlib import Path
from sim.store import Store

parser = argparse.ArgumentParser()
parser.add_argument('output', type=Path)
parser.add_argument('--database', type=Path, default=Path('data/brickshift.sqlite'))
args = parser.parse_args()
if not args.database.is_file():
    parser.error('The competition database does not exist.')
if args.output.exists():
    parser.error('Choose a new output path.')
with args.output.open('xb') as output:
    Store(args.database).export(destination=output)
print(args.output)
