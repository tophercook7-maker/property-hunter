import re
from hunter.distress import OWNER_PATTERNS

PAT = next(p for p, key, *_ in OWNER_PATTERNS if key == "estate_owner")


def test_real_estate_companies_are_not_estates():
    for name in ["AAA REAL ESTATE LLC", "BYRD REAL ESTATE INVESTMENTS LLC", "RIOS REAL ESTATE CORP INC",
                 "SMITH ESTATE HOLDINGS LLC", "DIAMOND ESTATES POA"]:
        assert not re.search(PAT, name), name


def test_real_estates_still_flag():
    for name in ["ESTATE OF JOHN SMITH", "SMITH JOHN ESTATE", "JONES HEIRS", "MARY JONES ESTATE C/O BOB", "DOE JANE DECD"]:
        assert re.search(PAT, name), name
