"""Offline location comparison; never send cities to a geocoder."""

import csv
from collections import defaultdict
from functools import lru_cache
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from unicodedata import normalize

INDEX = Path(__file__).resolve().parents[1] / 'resources' / 'job-cities-pl.tsv'


def city_key(text):
    return ' '.join(''.join(c for c in normalize('NFKD', text.casefold().replace('ł', 'l'))
                           if not 0x300 <= ord(c) <= 0x36F).split())


@lru_cache(maxsize=1)
def _coordinates():
    points = defaultdict(set)
    with INDEX.open(encoding='utf-8') as stream:
        for name, ascii_name, lat, lon in csv.reader(stream, delimiter='\t'):
            point = (radians(float(lat)), radians(float(lon)))
            for label in {name, ascii_name}:
                points[city_key(label)].add(point)
    return {name: next(iter(matches)) for name, matches in points.items() if len(matches) == 1}


def _distance(a, b):
    lat, lon = a
    lat2, lon2 = b
    circle = sin((lat2 - lat) / 2) ** 2 + cos(lat) * cos(lat2) * sin((lon2 - lon) / 2) ** 2
    return 12742 * asin(min(1, sqrt(circle)))


def location_match(wanted, actual, radius_km):
    """True for any matching pair, None for insufficient data, otherwise False."""
    if not wanted:
        return True
    if not actual:
        return None
    a, b = set(map(city_key, wanted)), set(map(city_key, actual))
    if a & b:
        return True
    if not radius_km:
        return False
    points = _coordinates()
    unresolved = False
    for candidate in a:
        for location in b:
            if candidate not in points or location not in points:
                unresolved = True
            elif _distance(points[candidate], points[location]) <= radius_km:
                return True
    return None if unresolved else False
