"""
progress.py – Progress tracking and resume support for MH-Automation.

Saves progress to data/scraper_progress.json.
Never deletes or resets existing progress automatically.
"""
import json
import logging
import os
from datetime import datetime

logger = logging.getLogger("mh_automation")


class ProgressTracker:
    def __init__(self, progress_file: str):
        self.progress_file = progress_file
        self._data: dict = {}
        self._load()

    def _load(self) -> None:
        """Load existing progress or initialise fresh."""
        os.makedirs(os.path.dirname(self.progress_file), exist_ok=True)
        if os.path.exists(self.progress_file):
            try:
                with open(self.progress_file, "r", encoding="utf-8") as f:
                    self._data = json.load(f)
                logger.info(
                    f"Existing progress loaded: {self.progress_file} "
                    f"({len(self._data.get('completed_searches', []))} completed searches)"
                )
            except (json.JSONDecodeError, IOError) as ex:
                logger.warning(f"Could not load progress file ({ex}). Starting fresh.")
                self._data = {}
        else:
            logger.info("No existing progress file. Starting fresh.")
            self._data = {}

        # Ensure structure
        self._data.setdefault("started_at",        datetime.now().isoformat())
        self._data.setdefault("last_updated",       datetime.now().isoformat())
        self._data.setdefault("completed_searches", [])
        self._data.setdefault("failed_searches",    [])
        self._data.setdefault("total_firs_found",   0)
        self._data.setdefault("districts_config",   {})

    def _save(self) -> None:
        """Persist progress to disk atomically (write then rename)."""
        self._data["last_updated"] = datetime.now().isoformat()
        tmp = self.progress_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.progress_file)
        logger.debug("Progress saved")

    # ------------------------------------------------------------------ #
    # Search completion tracking
    # ------------------------------------------------------------------ #

    def _search_key(self, district_id: str, ps_id: str, date_from: str, date_to: str) -> str:
        return f"{district_id}|{ps_id}|{date_from}|{date_to}"

    def is_completed(self, district_id: str, ps_id: str, date_from: str, date_to: str) -> bool:
        key = self._search_key(district_id, ps_id, date_from, date_to)
        return key in self._data["completed_searches"]

    def mark_completed(
        self,
        district_id: str, district_name: str,
        ps_id: str, ps_name: str,
        date_from: str, date_to: str,
        records_found: int, new_records: int
    ) -> None:
        key = self._search_key(district_id, ps_id, date_from, date_to)
        if key not in self._data["completed_searches"]:
            self._data["completed_searches"].append(key)
        self._data["total_firs_found"] = (
            self._data.get("total_firs_found", 0) + new_records
        )
        # Remove from failed if it was there
        self._data["failed_searches"] = [
            f for f in self._data["failed_searches"]
            if f.get("key") != key
        ]
        self._save()
        logger.info(
            f"Progress: completed {district_name}/{ps_name} "
            f"{date_from}–{date_to}  new={new_records}"
        )

    def mark_failed(
        self,
        district_id: str, district_name: str,
        ps_id: str, ps_name: str,
        date_from: str, date_to: str,
        error: str
    ) -> None:
        key = self._search_key(district_id, ps_id, date_from, date_to)
        entry = {
            "key":           key,
            "district_id":   district_id,
            "district_name": district_name,
            "ps_id":         ps_id,
            "ps_name":       ps_name,
            "date_from":     date_from,
            "date_to":       date_to,
            "error":         error,
            "failed_at":     datetime.now().isoformat(),
        }
        # Update or append
        self._data["failed_searches"] = [
            f for f in self._data["failed_searches"] if f.get("key") != key
        ]
        self._data["failed_searches"].append(entry)
        self._save()
        logger.warning(f"Progress: failed {district_name}/{ps_name} {date_from}–{date_to}: {error}")

    def get_stats(self) -> dict:
        return {
            "started_at":          self._data.get("started_at"),
            "last_updated":        self._data.get("last_updated"),
            "completed_searches":  len(self._data.get("completed_searches", [])),
            "failed_searches":     len(self._data.get("failed_searches", [])),
            "total_firs_found":    self._data.get("total_firs_found", 0),
        }
