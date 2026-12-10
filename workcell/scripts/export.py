"""Export verified competition recordings from SQLite."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from sim.store import Store, configured_database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--database', help='SQLite file. Defaults to BRICKSHIFT_DB_PATH or data/brickshift.sqlite.')
    parser.add_argument('--format', choices=('raw', 'lerobot'), default='raw')
    parser.add_argument('--repo-id', default='brickshift/so101-sim', help='Local LeRobot dataset identifier.')
    parser.add_argument('--state-only', action='store_true', help='Export LeRobot without rendering camera videos.')
    parser.add_argument('--fps', type=int, choices=(25,30), default=25, help='Sampling rate for a LeRobot export.')
    args = parser.parse_args()
    if args.state_only and args.format != 'lerobot':
        parser.error('--state-only requires --format lerobot.')
    if args.output.exists():
        parser.error('Choose a new output path.')

    database = args.database or configured_database()
    try:
        store = Store(database, initialize=False)
    except FileNotFoundError:
        parser.error('The SQLite database does not exist.')

    with TemporaryDirectory(dir=args.output.parent) as temp:
        staged = Path(temp) / args.output.name
        if args.format == 'raw':
            with staged.open('wb') as output:
                store.export(destination=output)
        else:
            from scripts.lerobot_export import export

            export(store, staged, args.repo_id, cameras=not args.state_only, fps=args.fps)
        if args.output.exists():
            parser.error('The output path already exists.')
        staged.rename(args.output)
    print(args.output)


if __name__ == '__main__':
    main()
