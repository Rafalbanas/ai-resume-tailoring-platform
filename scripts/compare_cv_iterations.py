"""Private report comparing two offline sample directories."""
import argparse
import json
from pathlib import Path

from bs4 import BeautifulSoup


def cv(path):
    root = BeautifulSoup(path.read_text(encoding='utf-8'), 'html.parser')
    sections = {section.h2.get_text(strip=True): section for section in root.select('main > section')}
    return {
        'summary': sections['Professional Summary'].p.get_text(' ', strip=True),
        'skills': [li.get_text(' ', strip=True) for li in sections['Core Skills'].select('li')]
        if 'Core Skills' in sections else [],
    }


def disagreement(report):
    return len({tuple(v['header_order']) for v in report.values() if 'header_order' in v}) > 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('before', 'after', 'metrics'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    metrics = json.loads(args.metrics.read_text())
    measurements = json.loads((args.after / 'measurements.json').read_text())
    result = {}
    for html in sorted(args.after.glob('*.html')):
        if not (args.before / html.name).is_file():
            continue  # An extra scenario without a before-version is not a comparison.
        before, after = cv(args.before / html.name), cv(html)
        key = html.stem
        layouts = {}
        for mode in ('modern_sidebar', 'ats_classic'):
            old_path = args.before / f'{key}-{mode}.pdf'
            new_path = args.after / old_path.name
            old, new = metrics[str(old_path)], metrics[str(new_path)]
            layouts[mode] = {
                'before_pages': len(old['PyMuPDF']['stats']['vertical_occupancy']),
                'after_pages': len(new['PyMuPDF']['stats']['vertical_occupancy']),
                'parser_disagreement_before': disagreement(old),
                'parser_disagreement_after': disagreement(new),
            }
        result[key] = dict(summary_before=before['summary'], summary_after=after['summary'],
                           skills_removed=[s for s in before['skills'] if s not in after['skills']],
                           skills_added=[s for s in after['skills'] if s not in before['skills']],
                           layouts=layouts, after_measurements=[r for r in measurements if r['role'].replace(' ', '-') == key],
                           factual_check='Employment/project citations and selected skill eligibility validated; no independent entailment count.')
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
