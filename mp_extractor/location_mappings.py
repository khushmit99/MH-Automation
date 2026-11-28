"""
Maharashtra location mappings and 3-layer Marathi-to-English translator
for MH-Automation/mp_extractor.

Layers:
  1. Verified Maharashtra Marathi-to-English dictionary (districts, courts,
     common police station suffixes).
  2. Fallback to clean English district/police_station from MH SQLite DB.
  3. General Devanagari-to-Latin transliteration fallback so no Marathi
     Devanagari text leaks into English Excel columns.
"""
import re
from typing import Dict, Optional


DISTRICT_ALIASES: Dict[str, str] = {
    "agar malwa": "Agar Malwa",
    "agar": "Agar Malwa",
    # Maharashtra districts / units
    "अहिल्यानगर": "Ahilyanagar",
    "अहमदनगर": "Ahilyanagar",
    "ahilyanagar": "Ahilyanagar",
    "ahmednagar": "Ahilyanagar",
    "पुणे": "Pune",
    "मुंबई": "Mumbai",
    "बृहन्मुंबई": "Brihan Mumbai",
    "ठाणे": "Thane",
    "नाशिक": "Nashik",
    "नागपूर": "Nagpur",
    "छत्रपती संभाजीनगर": "Chhatrapati Sambhajinagar",
    "औरंगाबाद": "Chhatrapati Sambhajinagar",
    "सोलापूर": "Solapur",
    "कोल्हापूर": "Kolhapur",
    "सातारा": "Satara",
    "सांगली": "Sangli",
    "जळगाव": "Jalgaon",
    "धुळे": "Dhule",
    "नंदुरबार": "Nandurbar",
    "अकोला": "Akola",
    "अमरावती": "Amravati",
    "बुलढाणा": "Buldhana",
    "वाशिम": "Washim",
    "यवतमाळ": "Yavatmal",
    "वर्धा": "Wardha",
    "भंडारा": "Bhandara",
    "गोंदिया": "Gondia",
    "चंद्रपूर": "Chandrapur",
    "गडचिरोली": "Gadchiroli",
    "बीड": "Beed",
    "लातूर": "Latur",
    "नांदेड": "Nanded",
    "परभणी": "Parbhani",
    "हिंगोली": "Hingoli",
    "जालना": "Jalna",
    "धाराशिव": "Dharashiv",
    "उस्मानाबाद": "Dharashiv",
    "रायगड": "Raigad",
    "रत्नागिरी": "Ratnagiri",
    "सिंधुदुर्ग": "Sindhudurg",
    "पालघर": "Palghar",
    "मीरा भाईंदर": "Mira Bhayandar",
    "पिंपरी चिंचवड": "Pimpri Chinchwad",
    "नवी मुंबई": "Navi Mumbai",
}

THANA_ALIASES: Dict[str, str] = {
    "अहिल्यानगर कॅम्प": "Ahilyanagar Camp",
    "अहिल्यानगर केंम्प": "Ahilyanagar Camp",
    "अहमदनगर कॅम्प": "Ahilyanagar Camp",
    "ahilyanagar camp": "Ahilyanagar Camp",
    "ahilyanagar camp police station": "Ahilyanagar Camp",
    "अहिल्यानगर तालुका": "Ahilyanagar Taluka",
    "ahilyanagar taluka": "Ahilyanagar Taluka",
    "ahilyanagar taluka police station": "Ahilyanagar Taluka",
}

_STATION_WORD_MAP: Dict[str, str] = {
    "अहिल्यानगर": "Ahilyanagar",
    "अहमदनगर": "Ahilyanagar",
    "कॅम्प": "Camp",
    "केंम्प": "Camp",
    "शहर": "City",
    "ग्रामीण": "Rural",
    "तालुका": "Taluka",
    "मध्यवर्ती": "Central",
    "नाका": "Naka",
    "पेठ": "Peth",
    "चौक": "Chowk",
    "कोतवाली": "Kotwali",
    "एमआयडीसी": "MIDC",
    "तोफखाना": "Topkhana",
    "भिंगार": "Bhingar",
    "कोपरगाव": "Kopargaon",
    "श्रीरामपूर": "Shrirampur",
    "संगमनेर": "Sangamner",
    "राहुरी": "Rahuri",
    "नेवासा": "Newasa",
    "शेवगाव": "Shevgaon",
    "पाथर्डी": "Pathardi",
    "पारनेर": "Parner",
    "कर्जत": "Karjat",
    "जामखेड": "Jamkhed",
    "शिर्डी": "Shirdi",
    "राहाता": "Rahata",
}

# Basic Devanagari-to-Latin transliteration table for unseen names
_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "ड़": "d", "ढ़": "dh", "फ़": "f",
}
_INDEP_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "अं": "am", "अः": "ah",
    "ॲ": "a", "ऑ": "o",
}
_MATRAS = {
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ॅ": "a", "ॉ": "o", "ं": "n", "ः": "h", "ँ": "n",
}
_VIRAMA = "्"


def transliterate_devanagari(text: str) -> str:
    """Fallback Devanagari-to-Latin transliteration returning Title Case ASCII."""
    if not text:
        return ""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _INDEP_VOWELS:
            out.append(_INDEP_VOWELS[ch])
        elif ch in _CONSONANTS:
            base = _CONSONANTS[ch]
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == _VIRAMA:
                out.append(base)
                i += 1
            elif nxt in _MATRAS:
                out.append(base + _MATRAS[nxt])
                i += 1
            else:
                # Inherent 'a' unless at word end
                is_word_end = (i + 1 == n) or not ("\u0900" <= nxt <= "\u097f")
                out.append(base if is_word_end else base + "a")
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
        elif "०" <= ch <= "९":
            out.append(chr(ord("0") + (ord(ch) - ord("०"))))
        else:
            out.append(ch)
        i += 1
    res = re.sub(r"\s+", " ", "".join(out)).strip()
    return res.title()


def _key(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().lower()


def lookup_location(value: str, aliases: Dict[str, str]) -> Optional[str]:
    """Return a mapped location name when the alias is configured."""
    key = _key(value)
    if not key:
        return None
    if key in aliases:
        return aliases[key]
    compact_key = re.sub(r"[^a-z0-9\u0900-\u097f]+", "", key)
    for alias, clean_name in aliases.items():
        compact_alias = re.sub(r"[^a-z0-9\u0900-\u097f]+", "", _key(alias))
        if compact_key and compact_key == compact_alias:
            return clean_name
    return None


def clean_english_station(name: str) -> str:
    """Format an English district/station name cleanly in Title Case without 'Police Station'."""
    s = re.sub(r"\s+", " ", (name or "")).strip()
    s = re.sub(r"(?i)\bpolice\s*station\b|\bp\.?\s*s\.?\b", "", s)
    s = re.sub(r"पोलीस\s*ठाणे|पो\.?\s*स्टे\.?", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.-")
    return s.title() if s else ""


def translate_mh_location(
    value: str,
    kind: str = "district",
    db_fallback: str = "",
) -> str:
    """
    3-layer translation of Maharashtra district/court/station into clean Title Case English:
      1. Dictionary lookup (exact / word-by-word MH Marathi->English)
      2. DB fallback (English dropdown name from mh_firs.db, if available & cleaner)
      3. Devanagari transliteration fallback
    """
    raw = re.sub(r"पोलीस\s*ठाणे|पो\.?\s*स्टे\.?|police\s*station", "", value or "", flags=re.IGNORECASE)
    raw = re.sub(r"\s+", " ", raw).strip(" :-,\t")

    db_clean = clean_english_station(db_fallback)

    aliases = DISTRICT_ALIASES if kind == "district" else THANA_ALIASES
    mapped = lookup_location(raw, aliases)
    if mapped:
        # If DB fallback is more specific (e.g. "Ahilyanagar Camp" vs "Ahilyanagar"), prefer DB
        if db_clean and mapped.lower() in db_clean.lower() and len(db_clean) > len(mapped):
            return db_clean
        return mapped

    # Check word-level MH station/district dictionary
    if raw:
        words = raw.split()
        translated_words = []
        all_known = True
        for w in words:
            w_clean = w.strip(".,-")
            w_map = _STATION_WORD_MAP.get(w_clean) or DISTRICT_ALIASES.get(w_clean.lower())
            if w_map:
                translated_words.append(w_map)
            elif re.fullmatch(r"[A-Za-z0-9.\-]+", w_clean):
                translated_words.append(w_clean.title())
            else:
                all_known = False
                translated_words.append(transliterate_devanagari(w_clean))
        if all_known and translated_words:
            res = " ".join(translated_words)
            if db_clean and res.lower() in db_clean.lower() and len(db_clean) > len(res):
                return db_clean
            return res

    # Layer 2: DB English fallback (especially when PDF text was truncated or garbled)
    if db_clean:
        return db_clean

    # Layer 3: General Devanagari transliteration fallback
    if raw and re.search(r"[\u0900-\u097f]", raw):
        return transliterate_devanagari(raw)

    return clean_english_station(raw)
