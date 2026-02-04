# AWS Lambda (Python) for OCR + parsing of 1860 agricultural census pages.
# Textract + S3, merges continuation lines, outputs standardized CSVs.
# CLEAN + LAMBDA-SAFE: no numpy/sklearn. Robust per-page column split.
# Order: LEFT column fully first, then RIGHT. page_line resets per column.

from dataclasses import dataclass
from typing import Optional
import os
import csv
import io
import time
import urllib.parse
import re
import logging
import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

S3 = boto3.client("s3")

BUCKET = os.environ.get("BUCKET", "westvirginia-farmdata")
RAW_PREFIX = os.environ.get("RAW_PREFIX", "rawfarmdata/")
OUT_PREFIX = os.environ.get("OUT_PREFIX", "processedfarmdata/")
ADD_NOTES_COLUMN = os.environ.get("ADD_NOTES_COLUMN", "1") == "1"


# ---------------------------
# Textract + S3 helpers
# ---------------------------

def get_bucket_region(bucket):
    resp = S3.get_bucket_location(Bucket=bucket)
    loc = resp.get("LocationConstraint")
    return loc or "us-east-1"

def textract_client_for_bucket(bucket):
    region = get_bucket_region(bucket)
    return boto3.client("textract", region_name=region)

def start_textract_ocr(bucket, key):
    textract = textract_client_for_bucket(bucket)
    resp = textract.start_document_text_detection(
        DocumentLocation={"S3Object": {"Bucket": bucket, "Name": key}}
    )
    return resp["JobId"], textract

def wait_for_job(textract, job_id, delay=2, max_wait=900):
    waited = 0
    while True:
        r = textract.get_document_text_detection(JobId=job_id)
        st = r["JobStatus"]
        if st in ("SUCCEEDED", "FAILED", "PARTIAL_SUCCESS"):
            return r
        time.sleep(delay)
        waited += delay
        if waited >= max_wait:
            raise TimeoutError(f"Textract job {job_id} timed out")

def fetch_all_blocks(textract, first_page, job_id):
    blocks = first_page.get("Blocks", [])
    token = first_page.get("NextToken")
    while token:
        r = textract.get_document_text_detection(JobId=job_id, NextToken=token)
        blocks.extend(r.get("Blocks", []))
        token = r.get("NextToken")
    return blocks

def get_bounding_box_info(block):
    bbox = block.get("Geometry", {}).get("BoundingBox", {})
    return {
        "left": bbox.get("Left", 0),
        "top": bbox.get("Top", 0),
        "width": bbox.get("Width", 0),
        "height": bbox.get("Height", 0),
    }


# ---------------------------
# Text filters / detectors
# ---------------------------

def is_header_text(text):
    """True only for real schedule headers, never numeric data."""
    if not text:
        return False
    t = text.lower().strip()
    header_phrases = [
        "wayne county", "west virginia", "agricultural census", "1860",
        "name of owner", "acres of improved", "acres of unimproved",
        "cash value", "value of farming", "value of livestock",
        "columns 1, 2, 3", "university of north carolina",
        "some parts of this county", "the university of",
        "filmed the 1860", "represent the following",
        "pages were filmed out of sequence", "they were transcribed in the order",
        "in which they were filmed", "fayette county", "floyd county virginia",
        "hardy county"
    ]
    return any(p in t for p in header_phrases)

def is_numeric_token(token):
    if not token:
        return False
    if token.strip() in ["-", "—", "–"]:
        return True
    cleaned = token.replace(",", "").replace("$", "").replace("-", "").strip()
    if re.fullmatch(r"\d+(\.\d+)?", cleaned):
        return True
    if re.fullmatch(r"\$?\d[\d,]*([.]\d+)?", token.replace("-", "")):
        return True
    return False

def starts_with_name(text):
    if not text:
        return False

    head = text.split(",", 1)[0].strip()
    if not head:
        return False

    tokens = head.split()
    if not tokens:
        return False

    # Skip leading junk tokens
    start_index = 0
    for i, token in enumerate(tokens):
        if re.match(r"^[_\-]+$", token):
            start_index = i + 1
        else:
            break
    if start_index >= len(tokens):
        return False

    # Initial/proper-name-like structure
    for i in range(start_index, len(tokens)):
        token = tokens[i]
        if re.match(r"^[A-Z]\.?$", token):
            continue
        if re.match(r"^[A-Z][a-z]*\.?$", token):
            return True
        break

    first_token = tokens[start_index]
    if not first_token[0].isupper():
        return False
    if re.fullmatch(r"\d+", first_token):
        return False
    if not re.search(r"[A-Za-z]", first_token):
        return False
    return True

def is_continuation_line(text):
    """Continuation line = numeric/dash only, no name."""
    if not text or not text.strip():
        return False
    text = text.strip()

    if starts_with_name(text):
        return False

    cleaned = re.sub(r"\d+", "", text)
    cleaned = re.sub(r"[,\s\-—–$\.]", "", cleaned)

    if len(cleaned.strip()) <= 1:
        return True

    alpha_chars = re.findall(r"[A-Za-z]", text)
    if len(alpha_chars) <= 2:
        return True

    return False


# ---------------------------
# Parsing & continuation merge
# ---------------------------

def parse_structured_line_with_positions(text: str) -> tuple[str, list[str]]:
    """
    Try to parse `text` as a name followed by a comma-delimited list of numbers.

    Returns the pair `(name, nums)` where `nums` is a list of strings of length
    `len(text.split(','))`, the `i`th element of which is:
    - A hyphen (`-`) if the `i`th substring is a dash of any kind
    - A hyphen if the `i`th substring does not look like a number
    - The `i`th substring itself, if that substring looks like a number (via a
      crude check)
    - Else, the first number-like subsubstring (according to a different crude
      check) contained in the `i`th substring, if such a subsubstring exists
    """
    text = re.sub(r"\s+", " ", text.strip())
    parts = [p.strip() for p in text.split(",")]

    name_parts = []
    numeric_start = None

    for i, part in enumerate(parts):
        if (part in ["-", "—", "–", ""] or is_numeric_token(part) or re.search(r"\d", part)):
            numeric_start = i
            break

        tokens = part.split()
        found_numeric = False
        for j, token in enumerate(tokens):
            if (token in ["-", "—", "–"] or is_numeric_token(token) or re.search(r"\d", token)):
                name_parts.extend(tokens[:j])
                numeric_start = i
                found_numeric = True
                break
        if found_numeric:
            break

        name_parts.append(part)

    name = " ".join(name_parts).strip()
    result = ["-"] * 5

    if numeric_start is not None:
        pos = 0
        for i in range(numeric_start, len(parts)):
            if pos >= 5:
                break
            part = parts[i]

            if part in ["-", "—", "–", ""]:
                result[pos] = "-"
                pos += 1
                continue

            if is_numeric_token(part) and part not in ["-", "—", "–"]:
                cleaned = part.replace(",", "").replace("$", "").strip()
                result[pos] = cleaned if cleaned.isdigit() else "-"
                pos += 1
                continue

            for token in part.split():
                if pos >= 5:
                    break
                if token in ["-", "—", "–"]:
                    result[pos] = "-"
                    pos += 1
                elif is_numeric_token(token) and token not in ["-", "—", "–"]:
                    cleaned = token.replace(",", "").replace("$", "").strip()
                    result[pos] = cleaned if cleaned.isdigit() else "-"
                    pos += 1

    # Smart placement if only one numeric value
    numeric_values = [x for x in result if x != "-" and x.isdigit()]
    if len(numeric_values) == 1:
        v = int(numeric_values[0])
        comma_count = text.count(",")

        result = ["-"] * 5
        if comma_count == 1 or comma_count >= 4:
            result[4] = str(v)
        elif v >= 1000:
            result[2] = str(v)
        else:
            result[4] = str(v)

    return name, result

def extract_continuation_numbers_with_positions(text):
    if not text or not text.strip():
        return []

    text = text.strip()

    if re.match(r"^\s*\d+\s*$", text):
        return [text.strip()]

    parts = [p.strip() for p in text.split(",")]
    out = []

    for part in parts:
        if part in ["-", "—", "–", ""]:
            out.append("-")
        elif is_numeric_token(part) and part not in ["-", "—", "–"]:
            cleaned = part.replace(",", "").replace("$", "").strip()
            out.append(cleaned if cleaned.replace(".", "").isdigit() else "-")
        else:
            nums = re.findall(r"\b\d{1,6}\b", part)
            out.append(nums[0] if nums else "-")

    return out

def merge_positional_data(base_data: list[str],
                          continuation_data: list[str]) -> list[str]:
    """
    Returns a modified copy of `base_data` that has exactly 5 elements
    (truncating or padding with hyphens if necessary) and in which, for each
    `j`, the `j`th occurrence of '-' has been replaced by the `j`th element of
    `continuation_data` (which may itself be a hyphen, in which case there is
    no net change for that entry).

    Example:
    ```
    >>> base_data = ['32', '-', '184', '9']
    >>> continuation_data = ['33', '4', '185', '-', '-']
    >>> merge_positional_data(base_data, continuation_data)
    ['32', '4', '184', '9', '-']
    ```
    """
    if not continuation_data:
        return base_data

    base_data = (base_data + ["-"] * 5)[:5]
    result = base_data[:]

    ci = 0
    for i in range(5):
        if result[i] == "-" and ci < len(continuation_data):
            cont_val = continuation_data[ci]
            if cont_val != "-":
                result[i] = cont_val
            ci += 1

    return result


@dataclass
class Line:
    id: str
    text: str
    page: int
    top: float
    left: float
    width: float
    height: float
    page_line: Optional[int] = None


@dataclass
class Record:
    name: str
    numbers: list[str]
    page: int
    page_line: int


def process_column_text_to_records(lines: list[Line]):
    records = []
    current = None

    for line in lines:
        text = line.text.strip()

        if is_continuation_line(text):
            if current:
                cont = extract_continuation_numbers_with_positions(text)
                if cont:
                    current.numbers = merge_positional_data(current.numbers, cont)
            continue

        if starts_with_name(text):
            if current and current.name:
                current.numbers = (current.numbers + ["-"] * 5)[:5]
                records.append(current)

            name, nums = parse_structured_line_with_positions(text)
            current = Record(name=name,
                             numbers=nums,
                             page=line.page,
                             page_line=line.page_line)
            continue

        if current:
            cont = extract_continuation_numbers_with_positions(text)
            if cont and any(x != "-" for x in cont):
                current.numbers = merge_positional_data(current.numbers, cont)

    if current and current.name:
        current.numbers = (current.numbers + ["-"] * 5)[:5]
        records.append(current)

    return records


# ---------------------------
# Column classification
# ---------------------------


def json_to_lines(blocks):
    pages = {}
    for b in blocks:
        if b.get("BlockType") != "LINE":
            continue
        text = b.get("Text", "").strip()
        if not text or is_header_text(text):
            continue
        bbox = get_bounding_box_info(b)
        page = b.get("Page", 1)

        pages.setdefault(page, []).append(
                Line(id=b.get("Id"),
                    text=text,
                    page=page,
                    left=bbox["left"],
                    top=bbox["top"],
                    width=bbox["width"],
                    height=bbox["height"]))
    return pages


def compute_column_threshold(lines):
    left_extreme = min(ln.left for ln in lines)
    right_extreme = max(ln.left + ln.width for ln in lines)
    a = 0.3
    return (1.0 - a) * left_extreme + a * right_extreme


def classify_columns_simple(blocks):
    pages = json_to_lines(blocks)

    assignments = {}
    for page, lines in pages.items():
        threshold = compute_column_threshold(lines)

        for ln in lines:
            assignments[ln.id] = "left" if ln.left < threshold else "right"

    return assignments


# ---------------------------
# Page-line numbering (Option A)
# ---------------------------

def assign_page_line_numbers(lines):
    """
    Assign page_line numbers independently per column:
    LEFT starts at 1, RIGHT starts at 1 on each page.
    """
    name_lines = [ln for ln in lines if starts_with_name(ln.text)]

    top_to_line = {}
    current_line = 1

    for i, ln in enumerate(name_lines):
        if i > 0 and abs(ln.top - name_lines[i - 1].top) > 0.01:
            current_line += 1
        top_to_line[ln.top] = current_line

    for ln in lines:
        ln.page_line = top_to_line.get(ln.top, 1)


# ---------------------------
# Textract → Records
# ---------------------------


def estimate_printable_width(blocks):
    """Estimate the width of the printable area in Textract image coordinates.

    Here `blocks` is a nonempty list of Textract "Block" json objects.  The
    estimated width is the difference between the rightmost right bound and the
    leftmost left bound among all the bounding boxes of the blocks.
    """
    def right(bbox):
        return bbox["left"] + bbox["width"]
    left_extreme = min(get_bounding_box_info(block)["left"] for block in blocks)
    right_extreme = max(right(get_bounding_box_info(block)) for block in blocks)
    return right_extreme - left_extreme


def is_header_line(block, printable_width):
    return (not block.get("Text", "").strip() or
            # If the line is wider than one column, then this part of the page
            # doesn't have columns, and we assume it is a header line.
            get_bounding_box_info(block)["width"] > 0.6 * printable_width)


def bottom_of_lowest_wide_line(blocks, minwidth):
    def bottom(bbox):
        return bbox["top"] + bbox["height"]
    return max([bottom(get_bounding_box_info(block)) for block in blocks
                if block["BlockType"] == "LINE"
                and get_bounding_box_info(block)["width"] > minwidth],
               default=0.0)


def textract_to_records(blocks, override_page_num_for_output=None):
    col_assign = classify_columns_simple(blocks)
    printable_width = estimate_printable_width(blocks)
    headers_bottom = bottom_of_lowest_wide_line(blocks, minwidth=0.6*printable_width)

    pages_data = {}
    for b in blocks:
        if b.get("BlockType") != "LINE":
            continue
        text = b.get("Text", "").strip()
        if (is_header_line(b, printable_width)
                or b["Geometry"]["BoundingBox"]["Top"] < headers_bottom):
            continue

        page = b.get("Page", 1)
        block_id = b.get("Id")
        bbox = get_bounding_box_info(b)
        if bbox["top"] < headers_bottom:
            # This line is above a header line, so we assume it is also a
            # header line.
            continue
        column = col_assign.get(block_id, "left")

        pages_data.setdefault(page, {"left": [], "right": []})
        pages_data[page][column].append(
                Line(id=block_id,
                     text=text,
                     page=(override_page_num_for_output or page),
                     top=bbox["top"],
                     left=bbox["left"],
                     width=bbox["width"],
                     height=bbox["height"]))

    all_records = []
    for page in sorted(pages_data.keys()):
        left_lines = sorted(pages_data[page]["left"], key=lambda x: x.top)
        right_lines = sorted(pages_data[page]["right"], key=lambda x: x.top)

        assign_page_line_numbers(left_lines)
        assign_page_line_numbers(right_lines)

        # LEFT column fully first
        if left_lines:
            all_records.extend(process_column_text_to_records(left_lines))

        # THEN RIGHT column
        if right_lines:
            all_records.extend(process_column_text_to_records(right_lines))

    logger.info(f"Total records processed: {len(all_records)}")
    return all_records


# ---------------------------
# Name splitting / CSV formatting
# ---------------------------

def split_name(full_name):
    if not full_name:
        return "", "", ""

    name_clean = re.sub(r"\([^)]+\)", "", full_name).strip()
    parts = name_clean.split()
    if not parts:
        return "", "", ""

    if len(parts) == 1:
        return parts[0], "", ""

    suffixes = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v", "2nd", "3rd", "4th", "5th"}
    suffix = ""
    working = parts[:]

    if working[-1].lower() in suffixes:
        suffix = working[-1]
        working = working[:-1]

    if len(working) == 1:
        return working[0], "", suffix

    surname = working[-1]
    given = " ".join(working[:-1])
    return surname, given, suffix

def extract_alternate_name(full_name):
    if not full_name:
        return ""
    m = re.search(r"\(([^)]+)\)", full_name)
    return m.group(1).strip() if m else ""

def normalize_to_csv_format(records):
    headers = [
        "Name", "Alternate Name", "Surname", "Given Names", "Suffix",
        "Acres of Improved Land", "Acres of Unimproved Land",
        "Cash Value of the Farm", "Value of Farming Implements and Machinery",
        "Value of Livestock", "Page", "Page Line"
    ]
    if ADD_NOTES_COLUMN:
        headers.append("Notes")

    rows = [headers]

    for r in records:
        name = r.name.strip()
        nums = r.numbers
        if not name:
            continue

        alt = extract_alternate_name(name)
        surname, given, suffix = split_name(name)

        row = [name, alt, surname, given, suffix]
        for i in range(5):
            val = nums[i] if i < len(nums) else "-"
            val = str(val).strip()
            row.append(val if val not in ["", "None"] else "-")

        row.extend([r.page, r.page_line])
        if ADD_NOTES_COLUMN:
            row.append("")

        rows.append(row)

    return rows

def write_csv_to_s3(bucket, key, table_rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in table_rows:
        w.writerow(row)
    S3.put_object(Bucket=bucket, Key=key, Body=buf.getvalue().encode("utf-8"))


def write_csv_to_file(table_rows, filepath):
    with open(filepath, "w", encoding="utf-8",
            newline="") as f: 
        csv.writer(f).writerows(table_rows)


# ---------------------------
# Lambda handler
# ---------------------------

def lambda_handler(event, context):
    records = event.get("Records", [])
    if not records:
        return {"ok": True, "message": "No Records in event."}

    for rec in records:
        s3info = rec.get("s3", {})
        bucket = (s3info.get("bucket", {}) or {}).get("name") or BUCKET
        raw_key = (s3info.get("object", {}) or {}).get("key", "")
        key = urllib.parse.unquote_plus(raw_key)

        if not key or not key.startswith(RAW_PREFIX):
            continue

        try:
            S3.head_object(Bucket=bucket, Key=key)

            logger.info(f"Starting Textract job for s3://{bucket}/{key}")
            job_id, textract = start_textract_ocr(bucket, key)
            first = wait_for_job(textract, job_id)

            if first["JobStatus"] != "SUCCEEDED":
                raise RuntimeError(f"Textract failed with status: {first['JobStatus']}")

            blocks = fetch_all_blocks(textract, first, job_id)
            logger.info(f"Textract returned {len(blocks)} blocks")

            people = textract_to_records(blocks)
            csv_rows = normalize_to_csv_format(people)

            base = key.split("/")[-1].rsplit(".", 1)[0] + ".csv"
            out_key = f"{OUT_PREFIX}{base}"
            write_csv_to_s3(bucket, out_key, csv_rows)

            logger.info(f"Successfully wrote CSV to s3://{bucket}/{out_key}")

        except Exception as e:
            logger.error(f"Error processing s3://{bucket}/{key}: {str(e)}", exc_info=True)
            continue

    return {"ok": True}




