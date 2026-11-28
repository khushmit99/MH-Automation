"""
FIR Calculations Module
Handles delay day calculation and other computations
"""
import logging
from typing import Optional, Tuple
from datetime import datetime
import re

logger = logging.getLogger(__name__)


class DateCalculator:
    """Handles date parsing and calculations"""
    
    # Common date formats in Indian FIRs
    DATE_FORMATS = [
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%d.%m.%Y",
        "%Y/%m/%d",
        "%Y-%m-%d",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M",
        "%d.%m.%Y %H:%M",
    ]
    
    @staticmethod
    def parse_date(date_str: str) -> Optional[datetime]:
        """
        Parse date string to datetime object
        
        Args:
            date_str: Date string in various formats
        
        Returns:
            datetime object or None if parsing fails
        """
        if not date_str:
            return None
        
        # Clean the date string
        date_str = date_str.strip()
        
        # Try each format
        for fmt in DateCalculator.DATE_FORMATS:
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                continue
        
        # Try more flexible parsing
        try:
            # Extract numbers from the string
            numbers = re.findall(r'\d+', date_str)
            if len(numbers) >= 3:
                day, month, year = int(numbers[0]), int(numbers[1]), int(numbers[2])
                # Handle 2-digit years
                if year < 100:
                    year = 2000 + year if year < 50 else 1900 + year
                return datetime(year, month, day)
        except Exception as e:
            logger.debug(f"Could not parse date '{date_str}': {e}")
        
        return None
    
    @staticmethod
    def calculate_delay_days(fir_date: str, accident_date: str) -> Optional[int]:
        """
        Calculate delay days between accident date and FIR date
        
        Args:
            fir_date: FIR filing date (string)
            accident_date: Accident date (string)
        
        Returns:
            Number of days delay or None if calculation fails
        """
        if not fir_date or not accident_date:
            logger.debug(f"Missing dates for calculation: FIR={fir_date}, Accident={accident_date}")
            return None
        
        try:
            # Parse both dates
            fir_dt = DateCalculator.parse_date(fir_date)
            accident_dt = DateCalculator.parse_date(accident_date)
            
            if not fir_dt or not accident_dt:
                logger.warning(f"Could not parse dates: FIR={fir_date}, Accident={accident_date}")
                return None
            
            # Calculate difference
            delay = (fir_dt - accident_dt).days
            
            # Ensure delay is not negative
            if delay < 0:
                logger.warning(f"Negative delay calculated: {delay} days. Accident date may be after FIR date.")
                return 0
            
            return delay
            
        except Exception as e:
            logger.error(f"Error calculating delay days: {e}")
            return None
    
    @staticmethod
    def format_date_for_excel(date_str: str) -> str:
        """
        Format date for Excel output
        
        Args:
            date_str: Raw date string
        
        Returns:
            Formatted date string (DD-Mon)
        """
        if not date_str:
            return ""
        
        try:
            dt = DateCalculator.parse_date(date_str)
            if dt:
                return dt.strftime("%d-%b-%y")
        except Exception as e:
            logger.debug(f"Could not format date: {e}")
        
        return date_str


def calculate_delay_days(fir_date: str, accident_date: str) -> Optional[int]:
    """
    Helper function to calculate delay days
    
    Args:
        fir_date: FIR filing date
        accident_date: Accident date
    
    Returns:
        Number of delay days or None
    """
    return DateCalculator.calculate_delay_days(fir_date, accident_date)


def parse_date(date_str: str) -> Optional[datetime]:
    """
    Helper function to parse date
    
    Args:
        date_str: Date string
    
    Returns:
        datetime object or None
    """
    return DateCalculator.parse_date(date_str)


def format_date_for_excel(date_str: str) -> str:
    """
    Helper function to format date for Excel
    
    Args:
        date_str: Date string
    
    Returns:
        Formatted date string
    """
    return DateCalculator.format_date_for_excel(date_str)
