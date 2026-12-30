import csv
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

from ismr_downloader.auth import AuthManager
from ismr_downloader.client import create_session
from ismr_downloader.config import API_BASE, DATA_ENDPOINTS
from ismr_downloader.downloader import Downloader
from ismr_downloader.utils import daterange_chunks, normalize_datetime

STATION_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{3,45}$")


@dataclass(frozen=True)
class McpConfig:
    api_base: str
    login_url: str
    email: Optional[str]
    password: Optional[str]
    token_file: str
    output_dir: str
    logs_dir: str
    verify_ssl: bool
    max_days_per_call: int
    max_stations_per_call: int

    @classmethod
    def from_env(cls, env_file: Optional[str] = None) -> "McpConfig":
        if env_file:
            load_dotenv(env_file)
        else:
            load_dotenv(os.getenv("ISMR_ENV_FILE", ".env"))

        api_base = os.getenv("ISMR_API_BASE", API_BASE).rstrip("/")
        insecure = os.getenv("ISMR_INSECURE", "false").lower() in ("1", "true", "yes")
        return cls(
            api_base=api_base,
            login_url=f"{api_base}/user/token",
            email=os.getenv("ISMR_EMAIL"),
            password=os.getenv("ISMR_PASSWORD"),
            token_file=os.getenv("ISMR_TOKEN_FILE", ".token.json"),
            output_dir=os.getenv("ISMR_OUTPUT_DIR", "downloads"),
            logs_dir=os.getenv("ISMR_LOGS_DIR", "logs"),
            verify_ssl=not insecure,
            max_days_per_call=max(1, int(os.getenv("ISMR_MCP_MAX_DAYS", "31"))),
            max_stations_per_call=max(1, int(os.getenv("ISMR_MCP_MAX_STATIONS", "5"))),
        )


def _validate_stations(stations: List[str]) -> List[str]:
    cleaned = [s.strip().upper() for s in stations if s and s.strip()]
    if not cleaned:
        raise ValueError("At least one station code must be provided.")
    invalid = [s for s in cleaned if not STATION_CODE_RE.match(s)]
    if invalid:
        raise ValueError(f"Invalid station code(s): {', '.join(invalid)}")
    # Preserve order while deduplicating
    return list(dict.fromkeys(cleaned))


def _validate_data_type(data_type: str) -> str:
    dt = (data_type or "ismr").strip().lower()
    if dt not in DATA_ENDPOINTS:
        raise ValueError(
            f"Invalid data_type '{data_type}'. Valid options: {', '.join(DATA_ENDPOINTS.keys())}"
        )
    return dt


def _get_authenticated_session(cfg: McpConfig):
    if not cfg.email or not cfg.password:
        raise ValueError(
            "Missing ISMR_EMAIL or ISMR_PASSWORD in environment/.env. "
            "Configure credentials via environment variables (never pass passwords in prompts)."
        )
    session = create_session(verify_ssl=cfg.verify_ssl)
    auth = AuthManager(
        session, cfg.login_url, cfg.email, cfg.password, token_file=cfg.token_file
    )
    auth.authenticate(force=False)
    return session, auth


def list_stations_tool(
    active_only: bool = True,
    search: Optional[str] = None,
    cfg: Optional[McpConfig] = None,
) -> Dict[str, Any]:
    """List GNSS/ISMR stations from the public ISMR Query Tool API."""
    cfg = cfg or McpConfig.from_env()
    session = create_session(verify_ssl=cfg.verify_ssl)
    res = session.get(f"{cfg.api_base}/station/list-all", timeout=30)
    res.raise_for_status()
    payload = res.json()

    raw_stations = (
        payload
        if isinstance(payload, list)
        else payload.get("data", payload.get("stations", []))
    )

    q = search.strip().lower() if search else None
    results: List[Dict[str, Any]] = []
    for st in raw_stations:
        if not isinstance(st, dict):
            continue
        is_active = str(st.get("status", "")).lower() in ("t", "true", "1")
        if active_only and not is_active:
            continue
        if q:
            haystack = " ".join(
                str(st.get(k) or "") for k in ("name", "city", "uf", "partner", "type")
            ).lower()
            if q not in haystack:
                continue
        results.append(
            {
                "name": st.get("name"),
                "status": "active" if is_active else "inactive",
                "city": st.get("city"),
                "uf": st.get("uf"),
                "partner": st.get("partner"),
                "lat": st.get("lat_"),
                "lon": st.get("long_"),
                "first_data": st.get("first_data"),
                "last_data": st.get("last_data"),
            }
        )

    return {
        "count": len(results),
        "active_only": active_only,
        "search": search,
        "stations": results,
    }


def check_download_permissions_tool(
    cfg: Optional[McpConfig] = None,
) -> Dict[str, Any]:
    """Verify API authentication and inspect the user's download permissions and limits."""
    cfg = cfg or McpConfig.from_env()
    session, auth = _get_authenticated_session(cfg)
    headers = {"Authorization": f"Bearer {auth.token}"}

    permissions: Any = None
    limits: Any = None

    perm_res = session.get(
        f"{cfg.api_base}/user/token/permission/download", headers=headers, timeout=30
    )
    if perm_res.ok:
        permissions = perm_res.json()
    else:
        permissions = {"http_status": perm_res.status_code}

    lim_res = session.get(f"{cfg.api_base}/download/limit", headers=headers, timeout=30)
    if lim_res.ok:
        limits = lim_res.json()
    else:
        limits = {"http_status": lim_res.status_code}

    return {
        "authenticated": True,
        "token_expires_at": auth.expires_at.isoformat() if auth.expires_at else None,
        "permissions": permissions,
        "limits": limits,
    }


def plan_download_tool(
    stations: List[str],
    start: str,
    end: str,
    data_type: str = "ismr",
    max_days: int = 15,
    cfg: Optional[McpConfig] = None,
) -> Dict[str, Any]:
    """Dry-run a download request: validates parameters, guardrails, and chunk counts."""
    cfg = cfg or McpConfig.from_env()
    cleaned_stations = _validate_stations(stations)
    dt_type = _validate_data_type(data_type)
    if max_days < 1:
        raise ValueError("max_days must be >= 1.")

    start_dt = normalize_datetime(start, is_start=True)
    end_dt = normalize_datetime(end, is_start=False)
    if end_dt < start_dt:
        raise ValueError(
            f"end ({end}) must be greater than or equal to start ({start})."
        )

    total_days = (end_dt.date() - start_dt.date()).days + 1
    chunks = list(daterange_chunks(start_dt, end_dt, max_days=max_days))

    warnings: List[str] = []
    if len(cleaned_stations) > cfg.max_stations_per_call:
        warnings.append(
            f"Requested {len(cleaned_stations)} stations exceeds guardrail "
            f"ISMR_MCP_MAX_STATIONS={cfg.max_stations_per_call}."
        )
    if total_days > cfg.max_days_per_call:
        warnings.append(
            f"Requested {total_days} days exceeds guardrail "
            f"ISMR_MCP_MAX_DAYS={cfg.max_days_per_call}."
        )

    return {
        "data_type": dt_type,
        "stations": cleaned_stations,
        "start_utc": start_dt.isoformat(),
        "end_utc": end_dt.isoformat(),
        "total_days": total_days,
        "max_days_per_chunk": max_days,
        "chunks_per_station": len(chunks),
        "total_requests": len(chunks) * len(cleaned_stations),
        "within_guardrails": len(warnings) == 0,
        "warnings": warnings,
    }


def _read_no_data_csv(path: Path) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    rows: List[Dict[str, str]] = []
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(dict(row))
    return rows


def download_data_tool(
    stations: List[str],
    start: str,
    end: str,
    data_type: str = "ismr",
    output_dir: Optional[str] = None,
    overwrite: bool = False,
    max_days: int = 15,
    max_workers: int = 3,
    max_req: int = 20,
    cfg: Optional[McpConfig] = None,
) -> Dict[str, Any]:
    """Download GNSS/ISMR files to local disk using guardrails and return a compact summary."""
    cfg = cfg or McpConfig.from_env()
    plan = plan_download_tool(
        stations=stations,
        start=start,
        end=end,
        data_type=data_type,
        max_days=max_days,
        cfg=cfg,
    )
    if not plan["within_guardrails"]:
        return {
            "status": "rejected_by_guardrail",
            "warnings": plan["warnings"],
            "plan": plan,
        }

    session, auth = _get_authenticated_session(cfg)
    target_dir = output_dir or cfg.output_dir
    download_url = f"{cfg.api_base}/{DATA_ENDPOINTS[plan['data_type']]}"

    # Disable tqdm stdout/stderr noise inside MCP tool execution
    os.environ.setdefault("TQDM_DISABLE", "1")

    downloader = Downloader(
        session=session,
        auth=auth,
        download_url=download_url,
        max_requests_per_minute=max(1, min(max_req, 60)),
        max_workers=max(1, min(max_workers, 5)),
        logs_dir=cfg.logs_dir,
        max_days=max_days,
        overwrite=overwrite,
    )

    try:
        files = downloader.download(plan["stations"], start, end, save_dir=target_dir)
    except SystemExit as exc:
        return {
            "status": "aborted",
            "reason": str(exc),
            "no_data_intervals": _read_no_data_csv(downloader.no_data_file),
            "log_file": str(downloader.run_log_file),
        }

    total_bytes = sum(f.stat().st_size for f in files if f.exists())
    return {
        "status": "completed",
        "data_type": plan["data_type"],
        "stations": plan["stations"],
        "start_utc": plan["start_utc"],
        "end_utc": plan["end_utc"],
        "output_dir": str(Path(target_dir).resolve()),
        "files_count": len(files),
        "total_size_mb": round(total_bytes / (1024 * 1024), 3),
        "files": [str(f) for f in files],
        "no_data_intervals": _read_no_data_csv(downloader.no_data_file),
        "log_file": str(downloader.run_log_file),
    }


def get_calendar_s4_tool(
    station: str,
    year: int,
    month: Optional[int] = None,
    cfg: Optional[McpConfig] = None,
) -> Dict[str, Any]:
    """Query daily S4 scintillation calendar averages for a station to identify high-activity dates."""
    cfg = cfg or McpConfig.from_env()
    cleaned = _validate_stations([station])[0]
    if year < 2000 or year > 2100:
        raise ValueError("year must be between 2000 and 2100.")
    if month is not None and (month < 1 or month > 12):
        raise ValueError("month must be between 1 and 12.")

    params: Dict[str, Any] = {"station": cleaned, "year": year}
    if month is not None:
        params["month"] = month

    session = create_session(verify_ssl=cfg.verify_ssl)
    res = session.get(f"{cfg.api_base}/calendar/view", params=params, timeout=30)
    res.raise_for_status()
    return {
        "station": cleaned,
        "year": year,
        "month": month,
        "data": res.json(),
    }
