"""Reproduce the offline PL city index from a downloaded GeoNames cities500 ZIP."""

import argparse
import csv
import io
from pathlib import Path
from zipfile import ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    destination = Path(__file__).resolve().parents[1] / 'app' / 'resources' / 'job-cities-pl.tsv'
    with ZipFile(args.archive) as archive, archive.open('cities500.txt') as source:
        rows = [row for row in csv.reader(io.TextIOWrapper(source, encoding='utf-8'), delimiter='\t')
                if row[8] == 'PL' and row[6] == 'P' and not row[7].startswith('PPLX')]
    destination.parent.mkdir(exist_ok=True)
    with destination.open('w', encoding='utf-8', newline='') as output:
        writer = csv.writer(output, delimiter='\t', lineterminator='\n')
        writer.writerows((row[1], row[2], row[4], row[5]) for row in sorted(rows, key=lambda row: (row[1], row[0])))


if __name__ == '__main__':
    main()
