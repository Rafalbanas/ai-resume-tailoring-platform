import argparse
import json
import os
import re
import statistics
from typing import Any, Dict, List

try:
    import pypdf
except ImportError:
    pypdf = None

try:
    import pymupdf as fitz
except ImportError:
    fitz = None

def get_header_order(text: str) -> List[str]:
    text = text.replace('\f', '\n')
    headers = r'contact|professional summary|experience|projects|(?:core )?skills|education|languages|interests|certifications|currently learning'
    return [match[1].casefold().removeprefix('core ') for match in
            re.finditer(rf'(?im)^[ \t]*({headers})[ \t]*:?[ \t]*$', text)]

def parse_with_pypdf(file_path: str) -> Dict[str, Any]:
    if pypdf is None:
        return {"error": "parser_missing: pypdf"}

    try:
        reader = pypdf.PdfReader(file_path)
        full_text = ""
        for page in reader.pages:
            full_text += page.extract_text() + "\n"

        return {
            "header_order": get_header_order(full_text),
            "status": "success"
        }
    except Exception as e:
        return {"error": str(e)}

def parse_with_pymupdf(file_path: str) -> Dict[str, Any]:
    if fitz is None:
        return {"error": "parser_missing: PyMuPDF"}

    try:
        doc = fitz.open(file_path)
        full_text = ""
        font_sizes = []
        github_splits = 0
        vertical_occupancy = {}

        for i in range(len(doc)):
            page = doc[i]
            full_text += page.get_text() + "\n"

            blocks = page.get_text("dict")["blocks"]
            intervals = []
            for b in blocks:
                if "lines" in b:
                    for line in b["lines"]:
                        for s in line["spans"]:
                            font_sizes.append(s["size"])
                            github_splits += bool(re.search(r'github\.com/\s*$', s["text"], re.I))
                        intervals.append((line["bbox"][1], line["bbox"][3]))

            total_page_height = page.rect.height
            if total_page_height > 0:
                end = used = 0
                for top, bottom in sorted(intervals):
                    used += max(0, bottom - max(top, end))
                    end = max(end, bottom)
                vertical_occupancy[i] = round(used / total_page_height, 3)
            else:
                vertical_occupancy[i] = 0

        median_size = statistics.median(font_sizes) if font_sizes else 0

        return {
            "header_order": get_header_order(full_text),
            "stats": {
                "median_font_size": median_size,
                "minimum_font_size": min(font_sizes, default=None),
                "vertical_occupancy": vertical_occupancy,
                "github_line_end_fragments": github_splits
            },
            "status": "success"
        }
    except Exception as e:
        return {"error": str(e)}

def parse_with_pdftotext(file_path: str) -> Dict[str, Any]:
    import subprocess
    try:
        # Using -layout is omitted as requested
        result = subprocess.run(
            ["pdftotext", file_path, "-"],
            capture_output=True,
            text=True,
            check=True
        )
        text = result.stdout
        return {
            "header_order": get_header_order(text),
            "status": "success"
        }
    except FileNotFoundError:
        return {"error": "parser_missing: pdftotext"}
    except Exception as e:
        return {"error": str(e)}

def main():
    parser = argparse.ArgumentParser(description="PDF Parser Report")
    parser.add_argument("inputs", nargs="+", help="PDF files or directories")
    args = parser.parse_args()

    all_results = {}

    for input_path in args.inputs:
        if not os.path.exists(input_path):
            all_results[input_path] = {"error": "Path does not exist"}
            continue

        files_to_process = []
        if os.path.isdir(input_path):
            for root, _, files in os.walk(input_path):
                for file in files:
                    if file.lower().endswith(".pdf"):
                        files_to_process.append(os.path.join(root, file))
        elif os.path.isfile(input_path) and input_path.lower().endswith(".pdf"):
            files_to_process.append(input_path)
        else:
            all_results[input_path] = {"error": "Not a PDF file or directory"}
            continue

        for path in files_to_process:
            all_results[path] = {
                "pypdf": parse_with_pypdf(path),
                "PyMuPDF": parse_with_pymupdf(path),
                "pdftotext": parse_with_pdftotext(path)
            }

    print(json.dumps(all_results, indent=2))

if __name__ == "__main__":
    main()
