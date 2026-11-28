"""
models.py – Data model helpers for MH-Automation.
Lightweight dataclass definitions for FIR records and search state.
"""
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional


@dataclass
class FIRRecord:
    district:          str
    police_station:    str
    fir_number:        str
    state:             str             = "Maharashtra"
    year:              str             = ""
    registration_date: str             = ""
    sections:          str             = ""
    download_info:     dict            = field(default_factory=dict)
    discovered_at:     str             = field(default_factory=lambda: datetime.now().isoformat())
    sr_no:             str             = ""  # positional, not used for ID

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchTask:
    district_id:   str
    district_name: str
    ps_id:         str
    ps_name:       str
    date_from:     str
    date_to:       str
    completed:     bool = False
    failed:        bool = False
    error:         str  = ""
    records_found: int  = 0
    new_records:   int  = 0
