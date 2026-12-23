"""Statement-link controls; disabled for all companies by default."""
import os

_early_company_id = os.getenv("EARLY_LINK_COMPANY_ID", "")
EARLY_LINK_COMPANY_IDS = (
    frozenset({int(_early_company_id)})
    if _early_company_id.isascii() and _early_company_id.isdecimal()
    and 0 < len(_early_company_id) <= 9 and int(_early_company_id) > 0
    else frozenset()
)

def early_link_enabled(company_id):
    return type(company_id) is int and company_id > 0 and company_id in EARLY_LINK_COMPANY_IDS
