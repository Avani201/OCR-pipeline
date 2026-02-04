# ---
# jupyter:
#   jupytext:
#     formats: ipynb,py:light
#     text_representation:
#       extension: .py
#       format_name: light
#       format_version: '1.5'
#       jupytext_version: 1.18.1
#   kernelspec:
#     display_name: Python 3 (ipykernel)
#     language: python
#     name: python3
# ---

# +
from collections import Counter
import datetime
import json
from loguru import logger
import numpy as np
import matplotlib.pyplot as plt
from pathlib import Path
from PIL import Image, ImageDraw

import lambda_function as main


# -

def timestamp():
    return datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S_%f")


input_dir = Path("inspection_inputs")
_newline = "\n"


# **Caution:** The code below duplicates some of the logic in the main code,
# with extra instrumentation to help us inspect and debug.  _If you change the
# main code, this code may get out of sync!_  If you are going to change the
# code again, I highly recommend refactoring so that there is less duplication
# and thus less risk of diverging prod vs. debug code.

def run_all_inspection():
    subdirs = list(input_dir.iterdir())
    logger.info(f"Will run inspection tools on these inputs:\n{_newline.join(str(s) for s in subdirs)}")
    run_ts = timestamp()
    for subdir in subdirs:
        logger.info(f"Now looking at input {str(subdir)}")
        with open(subdir / "detect_document_text_response.json", "r") as f:
            response = json.load(f)
        basename = subdir.name
        run_dir = Path("runs") / run_ts / basename
        run_dir.mkdir(parents=True, exist_ok=True)
        results = main.textract_to_records(response["Blocks"])
        with open(run_dir / "results", "w") as f:
            print("\n".join(str(r) for r in results) , file=f)
    
        all_lines = [block for block in response["Blocks"]
                     if (block["BlockType"] == "LINE")]
        printable_width = main.estimate_printable_width(all_lines)
        headers_bottom = main.bottom_of_lowest_wide_line(all_lines,
                                                         minwidth=0.6*printable_width)
        def should_mark_as_header(line):
            return (main.is_header_line(line, printable_width)
                    or line["Geometry"]["BoundingBox"]["Top"] < headers_bottom)

        header_lines = [line for line in all_lines
                        if should_mark_as_header(line)]
        regular_lines = [line for line in all_lines
                         if (not should_mark_as_header(line)
                             and not main.is_continuation_line(line["Text"]))]
        continuation_lines = [line for line in all_lines
                          if main.is_continuation_line(line["Text"])]
        
        cols = main.classify_columns_simple(response["Blocks"])

        lines_pg1 = main.json_to_lines(response["Blocks"])[1]
        thresh = main.compute_column_threshold(lines_pg1)
        
        with open(run_dir / "stats", "w") as f:
            print(f"Total lines: {len(all_lines)}", file=f)
            print(f"Header lines: {len(header_lines)}", file=f)
            print(f"Regular lines: {len(regular_lines)}", file=f)
            print(f"Continuation lines: {len(continuation_lines)}", file=f)
            print(f"Column left-edge threshold: {thresh}", file=f)
            print(f"Line counts per column: {Counter(cols.values())}", file=f)

        c_threshold = (150, 150, 0, 255)
        with Image.open(subdir / "input.png").convert("RGB") as img:
            draw = ImageDraw.Draw(img, "RGBA")
            for (lines, c_outline, c_fill) in [
                (header_lines, (0, 0, 100, 255), (0, 0, 255, 50)),
                (regular_lines, (0, 100, 0, 255), (0, 255, 0, 50)),
                (continuation_lines, (100, 0, 0, 255), (255, 0, 0, 50)),
            ]:
                for line in lines:
                    xys = [(int(draw.im.size[0] * pt["X"]),
                            int(draw.im.size[1] * pt["Y"]))
                           for pt in line["Geometry"]["Polygon"]]
                    draw.polygon(xys, outline=c_outline, fill=c_fill)
            x_thresh = draw.im.size[0] * thresh
            draw.line([(x_thresh, 0), (x_thresh, draw.im.size[1])], width=2, fill=c_threshold)
            draw.text((x_thresh, 0), "col threshold", fill=c_threshold)
            img.save(run_dir / "markup.png", "PNG")

        records = main.textract_to_records(response["Blocks"])
        csv_rows = main.normalize_to_csv_format(records)
        logger.info(f"{len(response['Blocks'])=}, {len(records)=}, {len(csv_rows)=}")
        main.write_csv_to_file(csv_rows, run_dir / "output.csv")

