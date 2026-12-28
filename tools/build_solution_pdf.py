#!/usr/bin/env python3
"""Render the standalone solution HTML into a verified 3-page A4 PDF via headless Chrome/Edge."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HTML = REPO_ROOT / "docs" / "reference" / "南湖赛区_赛题3_解决方案_精简通俗版.html"
DEFAULT_PDF = REPO_ROOT / "docs" / "reference" / "南湖赛区_赛题3_解决方案_精简通俗版.pdf"

BROWSER_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)


def find_browser() -> Path:
    for candidate in BROWSER_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "No headless Chrome or Edge executable found in standard Windows locations."
    )


def count_pdf_pages(pdf_path: Path) -> int:
    try:
        import fitz  # type: ignore[import-not-found]

        with fitz.open(pdf_path) as doc:
            return len(doc)
    except ImportError:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        return len(PdfReader(str(pdf_path)).pages)


def render_pdf(html_path: Path, pdf_path: Path, expected_pages: int | None) -> int:
    if not html_path.is_file():
        raise FileNotFoundError(f"HTML source not found: {html_path}")

    browser = find_browser()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    file_uri = html_path.resolve().as_uri()

    cmd = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        "--allow-file-access-from-files",
        "--virtual-time-budget=3000",
        f"--print-to-pdf={pdf_path.resolve()}",
        file_uri,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Headless browser exited with code {proc.returncode}.\n"
            f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
        )

    if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
        raise RuntimeError(f"PDF was not generated or is empty: {pdf_path}")

    pages = count_pdf_pages(pdf_path)
    size_kb = pdf_path.stat().st_size / 1024.0
    print(f"Generated: {pdf_path} ({pages} pages, {size_kb:.1f} KB) via {browser.name}")

    if expected_pages is not None and pages != expected_pages:
        raise RuntimeError(
            f"Page count mismatch: expected {expected_pages}, got {pages}."
        )
    return pages


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML, help="Input HTML path")
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF, help="Output PDF path")
    parser.add_argument(
        "--expected-pages",
        type=int,
        default=3,
        help="Expected exact PDF page count (default: 3)",
    )
    args = parser.parse_args()
    render_pdf(args.html, args.pdf, args.expected_pages)
    return 0


if __name__ == "__main__":
    sys.exit(main())
