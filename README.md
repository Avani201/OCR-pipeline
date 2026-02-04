# OCR pipeline

## How to use
* Open a terminal and change directory (`cd`) to the root of this repo.
* Create and activate a Python virtualenv.  Instructions for how to do this
  vary by operating system, and for Windows can be found e.g.
  [here](https://stackoverflow.com/a/74966888).
* Install this repo's Python dependencies in your virtualenv:
  ```shell
  pip3 install -r requirements.txt
  ```
* Set up AWS authentication for the AWS Python SDK (`boto3`), as described in
  [these](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/quickstart.html#configuration)
  instructions.
* Start a Jupyter notebook:
  ```shell
  jupyter notebook
  ```
  This will start a Jupyter server and open a browser tab at the server's
  landing page.  A link with embedded auth token will also be printed to
  console.
* In the Jupyter file browser, right-click the file `SQLite + walk input data
  tree.py` and click `Open with -> Notebook`.  (Don't double-click.)
* Read through the instructions in that notebook, running the code cells as you
  go.
  + You can either use the copy of the database that I sent you, or you can
    optionally follow the instructions to re-create the database by re-running
    Textract on all the input PDFs (takes a while).
  + Afterwards, you will be guided to re-run the downstream logic on the
    Textract responses, writing the results to a directory tree rooted at
    `csv_out/`.

## Appendix: Notes on re-architect
Previously, a Lambda job listened for the Object Create event in your S3 bucket
(triggered whenever you upload a file), and that Lambda job would run the new
file through Textract, receive the response, run a certain bunch of logic on
the response in-memory, and write a CSV file elsewhere in S3.  The Textract
response itself was not saved, and the way to rerun the pipeline was to
re-upload the files.

After reworking the code, everything except Textract runs locally, and the
Textract responses are saved in a local database.  This makes the pipeline
simpler to configure (no need for event-based programming, or to pay for Lambda
and friends) and rerun, and makes changing the logic much faster: the Textract
responses are reused and only the downstream logic is rerun; this takes about
25 seconds on my machine, whereas calling on Textract on all input PDFs took 96
minutes and cost AWS credits.
