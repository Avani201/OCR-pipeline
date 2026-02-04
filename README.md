# OCR pipeline

## How to use
* Open a terminal and change directory (`cd`) to the root of this repo.
*Create and activate a Python virtual environment. Instructions for how to do this
  vary by operating system, and for Windows can be found
  [here](https://stackoverflow.com/a/74966888).
Once activated, install the required dependencies:
  ```shell
  pip3 install -r requirements.txt
  ```
* This project uses AWS Textract through the boto3 Python package.
Before running the notebook, AWS credentials must be configured locally.
Instructions are available here: (https://boto3.amazonaws.com/v1/documentation/api/latest/guide/quickstart.html#configuration)
  instructions.
* Start a Jupyter notebook:
  ```shell
  jupyter notebook
  ```
* In the Jupyter file browser, right-click the file `SQLite + walk input data
  tree.py` and click `Open with -> Notebook`.  
* Read through the instructions in that notebook, running the code cells as you
  go.
* Near the top of the notebook, update the following variables:
  + DB_PATH = Path("textract_responses.db")
  + INPUT_ROOT_DIR = Path("Your_Input_PDF_Folder")
  + OUTPUT_ROOT_DIR = Path("csv_out")
    - INPUT_ROOT_DIR should point to the folder containing the PDFs you want to process.
    - OUTPUT_ROOT_DIR is where the resulting CSV files will be written
* The notebook includes a flag:
  + recreate_database_of_textract_responses = False
  + Set this to False if you want to reuse an existing Textract database.
  + Set this to True if you are processing a new set of PDFs and want to rerun Textract.
* Run all cells in the notebook fro top to bottom
  - When the notebook finishes the Textract responses will be stored in the SQLite database
  - The final CSV output will appear in the output directory
 
## Notes on Design Choice
Originally, this pipeline used an AWS Lambda function that processed PDFs immediately when uploaded to S3. That approach made iteration slow and expensive, since Textract had to be rerun every time.

The current design stores Textract results locally in a database. This allows the parsing and CSV-generation logic to be rerun quickly without repeating OCR. On my machine, rerunning the downstream logic takes under a minute, compared to over an hour for reprocessing all PDFs with Textract.
