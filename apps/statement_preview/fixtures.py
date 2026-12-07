"""Fixed fictitious samples. No banks, real accounts, files or user input."""
from types import MappingProxyType
from uuid import UUID

PROJECT = UUID("00000000-0000-4000-8000-000000000011")  # DEMO-A fixture ID.
_HEADER = "statement_id,project_id,currency,from_date,to_date,opening,declared_closing"
_MOVEMENTS = "date,row_id,direction,amount,currency"

SAMPLES = MappingProxyType({
    "SYN-STMT-OK": (
        f"{_HEADER}\nSYN-STMT-OK,{PROJECT},EGP,2026-01-01,2026-01-31,1000.20,1029.95\n"
        f"{_MOVEMENTS}\n2026-01-03,SYN-ROW-02,CREDIT,40.00,EGP\n2026-01-02,SYN-ROW-01,DEBIT,10.25,EGP\n"
    ),
    "SYN-STMT-MISMATCH": (
        f"{_HEADER}\nSYN-STMT-MISMATCH,{PROJECT},EGP,2026-01-01,2026-01-31,1000.20,1029.96\n"
        f"{_MOVEMENTS}\n2026-01-03,SYN-ROW-12,CREDIT,40.00,EGP\n2026-01-02,SYN-ROW-11,DEBIT,10.25,EGP\n"
    ),
})
