import os

DEFAULT_API_BASE = "https://api-ismrquerytool.fct.unesp.br/api/v1"
API_BASE = os.getenv("ISMR_API_BASE", DEFAULT_API_BASE).rstrip("/")
LOGIN_URL = f"{API_BASE}/user/token"

DATA_ENDPOINTS = {
    "ismr": "data/download/ismr",
    "sbf": "data/download/sbf",
    "rinex": "data/download/rinex",
    "ismr1min": "products/download/1min-ismr",
}
