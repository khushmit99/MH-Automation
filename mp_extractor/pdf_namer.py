"""
PDF Naming System for MH-Automation.
Generates standardized English MH_ PDF names based on FIR data:
  MH_<DISTRICT>_<POLICE_STATION>_<FIR_NUMBER>_<YEAR>
"""
import logging
import re
from typing import Dict

from mp_extractor.location_mappings import translate_mh_location

logger = logging.getLogger(__name__)


class PDFNamer:
    """Generates standardized English MH_ PDF names for FIRs."""

    @staticmethod
    def _sanitize_part(val: str, title_case: bool = False) -> str:
        if not val:
            return ""
        val = re.sub(r'[<>:"/\\|?*]', "", str(val)).strip()
        val = re.sub(r"[\s\-.]+", "_", val)
        val = re.sub(r"_+", "_", val).strip("_")
        if title_case:
            return "_".join(p.capitalize() for p in val.split("_") if p)
        return val

    @staticmethod
    def generate_pdf_name(fir_data: Dict) -> str:
        """
        Generate standardized PDF Auto Name using English MH location names.
        Example: MH_Ahilyanagar_Ahilyanagar_Camp_0658_2024
        """
        try:
            district_raw = (
                fir_data.get("district")
                or fir_data.get("court_name")
                or fir_data.get("dist")
                or ""
            )
            district_en = translate_mh_location(
                district_raw,
                kind="district",
                db_fallback=fir_data.get("db_district", ""),
            )
            district = PDFNamer._sanitize_part(district_en, title_case=True) or "Unknown"

            ps_raw = (
                fir_data.get("police_station_name")
                or fir_data.get("thana")
                or ""
            )
            ps_en = translate_mh_location(
                ps_raw,
                kind="station",
                db_fallback=fir_data.get("db_police_station", ""),
            )
            ps = PDFNamer._sanitize_part(ps_en, title_case=True) or "Unknown"

            fir_no_raw = (fir_data.get("fir_no") or "").strip()
            fir_number_raw = (fir_data.get("fir_number") or "").strip()
            year_raw = (fir_data.get("year") or "").strip()

            if "/" in fir_no_raw:
                parts = fir_no_raw.split("/", 1)
                fir_num = parts[0].strip()
                if len(parts) > 1 and not year_raw:
                    year_raw = parts[1].strip()
            else:
                fir_num = fir_no_raw or fir_number_raw

            fir_num = PDFNamer._sanitize_part(fir_num) or "000000"
            year = PDFNamer._sanitize_part(year_raw) or "2024"

            auto_name = f"MH_{district}_{ps}_{fir_num}_{year}"
            logger.info(f"Generated PDF Auto Name: {auto_name}")
            return auto_name
        except Exception as e:
            logger.error(f"Error generating PDF name: {e}")
            return "MH_Unknown_Unknown_000000_2024"

    @staticmethod
    def _sanitize_filename(filename: str) -> str:
        return PDFNamer._sanitize_part(filename)

    @staticmethod
    def get_short_pdf_name(fir_data: Dict) -> str:
        fir_no = (fir_data.get("fir_no") or "").strip()
        return fir_no if fir_no else "UNKNOWN"


def generate_pdf_name(fir_data: Dict) -> str:
    return PDFNamer.generate_pdf_name(fir_data)


def sanitize_filename(filename: str) -> str:
    return PDFNamer._sanitize_filename(filename)
