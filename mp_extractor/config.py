"""
Configuration for copied MP PDF Extractor inside MH-Automation.
Keeps original MP Excel columns and extraction settings intact while
pointing paths to MH-Automation's output/ and logs/ directories.
"""
from pathlib import Path

MH_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = MH_ROOT / "output"
LOG_DIR = MH_ROOT / "logs"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)

EXCEL_OUTPUT_FILE = OUTPUT_DIR / "MH_FIR_Master_Report.xlsx"
LOG_FILE = LOG_DIR / "fir_processing.log"

# Original MP Excel columns — unchanged
EXCEL_COLUMNS = [
    "No.",
    "Court Name",
    "Police Station Name",
    "FIR No.",
    "Vehicle Number",
    "Vehicle Number 2",
    "Vehicle Number 3",
    "IPC Under Section",
    "FIR Date",
    "accident date",
    "Delay Day",
    "Hyper Link",
    "PDF Name (auto)",
    "thana",
    "dist",
    "First Information Contents",
    "IO Name",
    "IO Rank",
    "IO Badge No",
]
