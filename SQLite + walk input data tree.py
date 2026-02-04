# ---
# jupyter:
#   jupytext:
#     formats: ipynb,py:light
#     text_representation:
#       extension: .py
#       format_name: light
#       format_version: '1.5'
#       jupytext_version: 1.19.0
#   kernelspec:
#     display_name: Python 3 (ipykernel)
#     language: python
#     name: python3
# ---

# +
import boto3
from functools import reduce
import hashlib
import io
import json
from loguru import logger
from operator import concat
import os
import pandas as pd
from pathlib import Path
import pypdf
import re
import sqlite3

import lambda_function as main
# -

DB_PATH = Path("virginia_textract_responses.db")
INPUT_ROOT_DIR = Path("Virginia")
OUTPUT_ROOT_DIR = Path("Virginia_csv_out")

con = sqlite3.connect(DB_PATH)

# ## If you need to rerun Textract on all the PDFs and re-create the database of responses

# You only need to do this if you are changing the input PDFs themselves; you
# don't need to do this if all you've changed is the code for processing the
# Textract responses.

# If you're sure you want to recreate the database, then delete or move the
# file at location `DB_PATH` (defined above) and then change the value of this
# flag to True:
recreate_database_of_textract_responses = True

# ### Create an empty database

if recreate_database_of_textract_responses:
    with con:
        con.execute("""
        CREATE TABLE "textract_responses" (
            "full_doc_path" TEXT NOT NULL,
            "full_doc_md5sum" TEXT NOT NULL,
            "full_doc_num_pages" INTEGER NOT NULL,
            "current_page" INTEGER NOT NULL,
            "response" TEXT NOT NULL,
            "timestamp" TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        ) STRICT;
        """)

# ### Populate the database

# #### Put the directory containing the input PDFs in the right place

# Unpack the huge zip so that the directory tree looks like this example:
# ```
# [Top of repo]/
# ├─ [This notebook]
# ├─ Endowments versus Institutions_ Avani Work-20251215T153348Z-3-003/
# │  ├─ Endowments versus Institutions_ Avani Work/
# │  │  ├─ Maryland/
# │  │  │  ├─ archive/
# │  │  │  │  ├─ montgomery(2).pdf
# │  │  ├─ [...various other subdirectories...]/
# ```
# (The `full_doc_path` field in the db I created assumes that form of directory
# tree; if you wanted to change it you'd have to change the database
# accordingly.)

# #### Collect the paths of all PDFs in the input tree

# I'm currently on Python 3.10, so I don't have Path.walk
# and I don't have the `case_sensitive` kwarg to Path.rglob.
# So here's some duct tape.
input_paths = [Path(parentdir) / filename
               for (parentdir, _, filenames) in os.walk(INPUT_ROOT_DIR)
               for filename in filenames
               if re.search(r"(?i)\.pdf$", filename)]

# #### Verify that the directory tree looks like the one pictured above

assert len(input_paths) > 0
str(input_paths[0])

# ### Run each page of each PDF through the synchronous `DetectedDocumentText` API method and insert the response into the database

session = boto3.Session(profile_name="singireddy")
client = session.client("textract")

if recreate_database_of_textract_responses:
    for p in input_paths:
        with open(p, "rb") as f:
            checksum = hashlib.md5(f.read()).hexdigest()
            r = pypdf.PdfReader(f)
            for page in r.pages:
                if page.page_number == 0:
                    logger.info(f"Now working on document {p}")
                logger.info(f"Page {page.page_number} of {len(r.pages)} (zero-indexed)...")
                w = pypdf.PdfWriter()
                w.insert_page(page)
                out = io.BytesIO()
                w.write(out)
                img_bytes = out.getvalue()
                
                resp = client.detect_document_text(Document={'Bytes': img_bytes})
                with con:
                    con.execute("""
                    INSERT INTO "textract_responses"(
                        "full_doc_path", "full_doc_md5sum", "full_doc_num_pages", "current_page", "response"
                    ) VALUES (
                        :full_doc_path, :full_doc_md5sum, :full_doc_num_pages, :current_page, :response
                    )
                    """, {
                        "full_doc_path": str(p),
                        "full_doc_md5sum": checksum,
                        "full_doc_num_pages": len(r.pages),
                        "current_page": page.page_number,
                        "response": json.dumps(resp),
                    })

# +

import sqlite3
from pathlib import Path

DB_PATH = Path("virginia_textract_responses.db")
conn = sqlite3.connect(DB_PATH)

cursor = conn.cursor()
cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
cursor.fetchall()
# -

cursor.execute("SELECT COUNT(*) FROM textract_responses;")
cursor.fetchone()

# +
import pandas as pd

pd.set_option("display.max_colwidth", None)
pd.set_option("display.max_rows", 50)

pd.read_sql(
    "SELECT DISTINCT full_doc_path FROM textract_responses LIMIT 10;",
    con
)

# +
rows = pd.read_sql(
    "SELECT DISTINCT full_doc_path FROM textract_responses LIMIT 10;",
    con
)

for r in rows["full_doc_path"]:
    print(r)
# -

pd.read_sql(
    """
    SELECT full_doc_path
    FROM textract_responses
    WHERE full_doc_path LIKE '%wood.pdf';
    """,
    con
)

# ## Great, the Textract responses are saved.  Now create the CSVs

for p in input_paths:
    outpath = OUTPUT_ROOT_DIR / p.parent / f"{p.name.removesuffix('.pdf')}.csv"
    logger.info(f"Creating {outpath}...")
    outpath.parent.mkdir(parents=True, exist_ok=True)
    
    db_rows = pd.read_sql(
    """
    SELECT current_page, response
    FROM textract_responses
    WHERE full_doc_path LIKE '%' || :filename || '%'
    ORDER BY current_page ASC;
    """,
    con,
    params={"filename": p.name}
)
    
    if db_rows.empty:
        logger.warning(f"No Textract data found for {p.name}")
        continue
    
    csv_rows = []
    for row in db_rows.itertuples():
        response = json.loads(row.response)
        records = main.textract_to_records(
            response["Blocks"],
            override_page_num_for_output=row.current_page + 1)
        
        i_start = (0 if row.current_page == 0 else 1)
        csv_rows.extend(main.normalize_to_csv_format(records)[i_start:])
    
    main.write_csv_to_file(csv_rows, outpath)
    logger.info(f"Wrote {len(csv_rows)} rows.")












