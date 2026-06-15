#!/usr/bin/env python3
"""
TIFF contact sheet generator.

Recursively scans a folder for TIFF images, creates web-friendly thumbnails, and
writes a simple HTML contact sheet. This is useful when large image folders need
a quick visual review without opening every original file.

Originally written to support an LTO-5 tape restoration project: dozens of tapes
were pulled from long-term storage and restored to disk, but nobody had a clear
record of what was on each one. Running this script against each restored tape
produced a browsable HTML sheet that an executive producer could open in a browser
to identify which jobs were portfolio-worthy — without waiting for anyone to open
individual TIFFs in a production app.

The script handles common production-image annoyances:
  - large TIFFs
  - CMYK images that need RGB thumbnails
  - transparent images that should remain PNG thumbnails
  - concurrent thumbnail generation for speed
"""

from __future__ import annotations

import argparse
import html
import logging
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

from PIL import Image


logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# Large production TIFFs can trigger Pillow's decompression-bomb protection.
# Keep this high for trusted internal image libraries.
Image.MAX_IMAGE_PIXELS = 1_000_000_000


def sanitize_filename(filename: str) -> str:
    """Make thumbnail filenames safe for simple web/file sharing."""
    return filename.replace("#", "_")


def thumbnail_format(image: Image.Image) -> tuple[str, str]:
    """Choose PNG for transparency and JPEG for normal thumbnails."""
    if image.mode == "RGBA":
        return "PNG", ".png"
    return "JPEG", ".jpg"


def create_thumbnail(
    input_file: Path,
    output_dir: Path,
    thumbnail_size: tuple[int, int],
    source_folder_name: str,
) -> Optional[tuple[str, Path, Path]]:
    """Create one thumbnail and return display metadata for the HTML page."""
    try:
        logging.info("Processing image: %s", input_file)
        with Image.open(input_file) as image:
            if image.mode == "CMYK":
                image = image.convert("RGB")

            image.thumbnail(thumbnail_size)
            thumbnail_dir = output_dir / "thumbnails" / source_folder_name
            thumbnail_dir.mkdir(parents=True, exist_ok=True)

            base_filename = Path(sanitize_filename(input_file.name)).stem
            file_format, extension = thumbnail_format(image)
            thumb_path = thumbnail_dir / f"{base_filename}_thumb{extension}"

            if not thumb_path.exists():
                if file_format == "JPEG":
                    image = image.convert("RGB")
                image.save(thumb_path, file_format)
                logging.info("Created thumbnail: %s", thumb_path)

            return base_filename, thumb_path, input_file

    except Exception as exc:  # Keep batch jobs moving when one image is bad.
        logging.error("Error creating thumbnail for %s: %s", input_file, exc)
        return None


def find_tiffs(input_dir: Path) -> list[Path]:
    """Return all .tif/.tiff files under the input directory."""
    return [
        Path(root) / filename
        for root, _, files in os.walk(input_dir)
        for filename in files
        if filename.lower().endswith((".tif", ".tiff"))
    ]


def write_html_contact_sheet(rows: list[tuple[str, Path, Path]], html_path: Path) -> None:
    """Write a static HTML gallery using relative thumbnail paths when possible."""
    html_rows = []
    base_dir = html_path.parent

    for filename, thumbnail, original_path in rows:
        try:
            thumb_src = thumbnail.relative_to(base_dir)
        except ValueError:
            thumb_src = thumbnail

        html_rows.append(
            f"""
            <div class="thumbnail">
              <img src="{html.escape(str(thumb_src))}" title="{html.escape(str(original_path))}">
              <span class="filename" data-fullpath="{html.escape(str(original_path))}">
                {html.escape(filename)}
              </span>
            </div>
            """
        )

    html_content = f"""
    <html>
    <head>
      <meta charset="utf-8">
      <style>
        body {{ font-family: Arial, sans-serif; margin: 24px; }}
        .grid {{ display: flex; flex-wrap: wrap; gap: 16px; }}
        .thumbnail {{ flex: 0 0 220px; min-width: 0; }}
        .thumbnail img {{ max-width: 100%; height: auto; border: 1px solid #ddd; }}
        .filename {{ display: block; overflow-wrap: anywhere; font-size: 13px; margin-top: 6px; }}
        .thumbnail:hover .filename::after {{
          content: attr(data-fullpath);
          display: block;
          color: #555;
          margin-top: 4px;
        }}
      </style>
    </head>
    <body>
      <div class="grid">
        {''.join(html_rows)}
      </div>
    </body>
    </html>
    """

    html_path.write_text(html_content, encoding="utf-8")


def remove_macos_finder_xattrs(path: Path) -> None:
    """Best-effort cleanup for FinderInfo xattrs on macOS-generated files."""
    try:
        subprocess.run(
            ["find", str(path), "-type", "f", "-exec", "xattr", "-d", "com.apple.FinderInfo", "{}", "+"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def create_contact_sheet(input_dir: Path, output_dir: Path, thumbnail_size: tuple[int, int]) -> Path:
    """Create thumbnails and return the generated HTML path."""
    tiff_files = find_tiffs(input_dir)
    logging.info("Found %s TIFF image files.", len(tiff_files))

    source_folder_name = input_dir.name
    rows: list[tuple[str, Path, Path]] = []

    with ThreadPoolExecutor() as executor:
        futures = [
            executor.submit(create_thumbnail, image_path, output_dir, thumbnail_size, source_folder_name)
            for image_path in tiff_files
        ]
        for future in as_completed(futures):
            result = future.result()
            if result:
                rows.append(result)

    rows.sort(key=lambda row: str(row[2]).lower())
    html_path = output_dir / f"{source_folder_name}_contact_sheet.html"
    write_html_contact_sheet(rows, html_path)
    remove_macos_finder_xattrs(output_dir)
    return html_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an HTML contact sheet from TIFF images.")
    parser.add_argument("input_dir", type=Path, help="Directory containing TIFF images.")
    parser.add_argument("--output-dir", type=Path, help="Directory for thumbnails and HTML output.")
    parser.add_argument("--thumbnail-size", type=int, nargs=2, default=(200, 200), metavar=("WIDTH", "HEIGHT"))
    args = parser.parse_args()

    start = time.time()
    input_dir = Path(str(args.input_dir).replace("\\", "")).resolve()
    output_dir = (args.output_dir or input_dir.parent).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    html_path = create_contact_sheet(input_dir, output_dir, tuple(args.thumbnail_size))
    logging.info("HTML contact sheet created at: %s", html_path)
    logging.info("Script completed in %.2f seconds.", time.time() - start)


if __name__ == "__main__":
    main()
