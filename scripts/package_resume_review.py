"""Package a local before/after review without publishing candidate documents."""
import argparse
import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image, ImageDraw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('before', 'after', 'metrics', 'output'):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    args.output.mkdir(mode=0o700, exist_ok=False)
    with ZipFile(args.output / 'cv-review.zip', 'x', compression=ZIP_DEFLATED) as archive:
        archive.write(args.metrics, 'parser-report.json')
        archive.write(args.after / 'measurements.json', 'measurements.json')
        for html in sorted(args.after.glob('*.html')):
            stem = html.stem
            archive.write(html, f'{stem}/After/CV.html')
            offer = args.before / stem / 'offer.txt'
            if offer.is_file():
                archive.write(offer, f'{stem}/offer.txt')
            for mode, label in [('modern_sidebar', 'Modern-Sidebar'), ('ats_classic', 'ATS-Friendly')]:
                old = args.before / stem / f'{label}.pdf'
                new = args.after / f'{stem}-{mode}.pdf'
                archive.write(new, f'{stem}/After/{label}.pdf')
                archive.write(new.with_suffix('.docx'), f'{stem}/After/{label}.docx')
                if not old.is_file():
                    continue
                archive.write(old, f'{stem}/Before/{old.name}')
                sheet = Image.new('RGB', (1100, 1640), 'white')
                draw = ImageDraw.Draw(sheet)
                for column, pdf in enumerate((old, new)):
                    from subprocess import run

                    prefix = args.output / f'{stem}-{mode}-{column}'
                    run(['pdftoppm', '-scale-to', '780', '-png', str(pdf), str(prefix)], check=True)
                    draw.text((column * 550 + 16, 8), 'Before' if column == 0 else 'After', fill='black')
                    for row, png in enumerate(sorted(args.output.glob(prefix.name + '-*.png'))):
                        with Image.open(png) as bitmap:
                            bitmap.thumbnail((540, 790))
                            sheet.paste(bitmap, (column * 550 + 5, 28 + row * 800))
                        png.unlink()
                name = args.output / f'{stem}-{mode}.jpg'
                sheet.save(name, quality=91)
                archive.write(name, f'{stem}/{label}-comparison.jpg')
    with ZipFile(args.output / 'cv-review.zip') as archive:
        if archive.testzip() is not None:
            raise RuntimeError('Archive verification failed')


if __name__ == '__main__':
    main()
