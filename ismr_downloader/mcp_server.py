import logging
import os
import sys
from typing import Any, Dict, List, Optional

from ismr_downloader.mcp_tools import (
    check_download_permissions_tool,
    download_data_tool,
    get_calendar_s4_tool,
    list_stations_tool,
    plan_download_tool,
)


def create_mcp_server():
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise SystemExit(
            "The optional 'mcp' dependency is not installed. "
            "Install it with: pip install \"ismr-downloader[mcp]\""
        ) from exc

    # Ensure logs and tqdm never write to stdout (reserved for MCP JSON-RPC stdio)
    os.environ["TQDM_DISABLE"] = "1"
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s [%(levelname)s] %(message)s",
        force=True,
    )

    mcp = FastMCP("ismr-downloader")

    @mcp.tool()
    def list_stations(
        active_only: bool = True, search: Optional[str] = None
    ) -> Dict[str, Any]:
        """List available GNSS/ISMR stations from the ISMR Query Tool API."""
        return list_stations_tool(active_only=active_only, search=search)

    @mcp.tool()
    def check_download_permissions() -> Dict[str, Any]:
        """Check API authentication, download permissions, and limits using env/.env credentials."""
        return check_download_permissions_tool()

    @mcp.tool()
    def plan_download(
        stations: List[str],
        start: str,
        end: str,
        data_type: str = "ismr",
        max_days: int = 15,
    ) -> Dict[str, Any]:
        """Dry-run a GNSS/ISMR download to inspect chunks, request count, and guardrails."""
        return plan_download_tool(
            stations=stations,
            start=start,
            end=end,
            data_type=data_type,
            max_days=max_days,
        )

    @mcp.tool()
    def download_data(
        stations: List[str],
        start: str,
        end: str,
        data_type: str = "ismr",
        output_dir: Optional[str] = None,
        overwrite: bool = False,
        max_days: int = 15,
        max_workers: int = 3,
        max_req: int = 20,
    ) -> Dict[str, Any]:
        """Download ISMR, 1min-ISMR, SBF, or RINEX data to local disk and return a compact summary."""
        return download_data_tool(
            stations=stations,
            start=start,
            end=end,
            data_type=data_type,
            output_dir=output_dir,
            overwrite=overwrite,
            max_days=max_days,
            max_workers=max_workers,
            max_req=max_req,
        )

    @mcp.tool()
    def get_calendar_s4(
        station: str, year: int, month: Optional[int] = None
    ) -> Dict[str, Any]:
        """Fetch daily S4 scintillation calendar averages for a station to find high-activity days."""
        return get_calendar_s4_tool(station=station, year=year, month=month)

    return mcp


def main() -> None:
    server = create_mcp_server()
    server.run()


if __name__ == "__main__":
    main()
