"""Friendly unit names -> UN/ECE Recommendation 20 codes (D6).

The table is fixed on purpose; unknown units are rejected instead of being
passed through, so a typo cannot produce an invalid XML.
"""

UNIT_CODES = {
    "piece": "C62",
    "hour": "HUR",
    "day": "DAY",
    "kg": "KGM",
    "m": "MTR",
    "m2": "MTK",
    "lump_sum": "LS",
}
