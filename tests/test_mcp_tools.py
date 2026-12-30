import csv
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from ismr_downloader.mcp_tools import (
    McpConfig,
    check_download_permissions_tool,
    download_data_tool,
    get_calendar_s4_tool,
    list_stations_tool,
    plan_download_tool,
)


def make_cfg(
    tmpdir: str,
    email="user@example.com",
    password="secret",
    max_days=31,
    max_stations=5,
) -> McpConfig:
    return McpConfig(
        api_base="https://api.example.test/api/v1",
        login_url="https://api.example.test/api/v1/user/token",
        email=email,
        password=password,
        token_file=str(Path(tmpdir) / ".token.json"),
        output_dir=str(Path(tmpdir) / "downloads"),
        logs_dir=str(Path(tmpdir) / "logs"),
        verify_ssl=True,
        max_days_per_call=max_days,
        max_stations_per_call=max_stations,
    )


class TestMcpTools(unittest.TestCase):
    def test_plan_download_valid_and_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, max_days=31, max_stations=5)
            plan = plan_download_tool(
                stations=["pru2", "MOR3", "PRU2"],
                start="2025-11-01",
                end="2025-11-20",
                data_type="ismr",
                max_days=10,
                cfg=cfg,
            )
            self.assertEqual(plan["stations"], ["PRU2", "MOR3"])
            self.assertEqual(plan["total_days"], 20)
            self.assertEqual(plan["chunks_per_station"], 2)
            self.assertEqual(plan["total_requests"], 4)
            self.assertTrue(plan["within_guardrails"])
            self.assertEqual(plan["warnings"], [])

    def test_plan_download_guardrail_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, max_days=10, max_stations=2)
            plan = plan_download_tool(
                stations=["PRU2", "MOR3", "SJCE"],
                start="2025-11-01",
                end="2025-11-30",
                data_type="rinex",
                cfg=cfg,
            )
            self.assertFalse(plan["within_guardrails"])
            self.assertEqual(len(plan["warnings"]), 2)

    def test_plan_download_rejects_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            with self.assertRaises(ValueError):
                plan_download_tool(["PRU2;rm -rf"], "2025-11-01", "2025-11-02", cfg=cfg)
            with self.assertRaises(ValueError):
                plan_download_tool(
                    ["PRU2"], "2025-11-01", "2025-11-02", data_type="invalid", cfg=cfg
                )
            with self.assertRaises(ValueError):
                plan_download_tool(["PRU2"], "2025-11-10", "2025-11-01", cfg=cfg)

    @patch("ismr_downloader.mcp_tools.create_session")
    def test_list_stations_filters(self, mock_create_session):
        mock_resp = MagicMock()
        mock_resp.json.return_value = [
            {
                "name": "PRU2",
                "status": "t",
                "city": "Presidente Prudente",
                "uf": "SP",
                "partner": "UNESP",
                "lat_": -22.1,
                "long_": -51.4,
            },
            {
                "name": "OLD1",
                "status": "f",
                "city": "Old City",
                "uf": "SP",
                "partner": "UNESP",
            },
            {
                "name": "MOR3",
                "status": "t",
                "city": "Manaus",
                "uf": "AM",
                "partner": "INCT",
            },
        ]
        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp
        mock_create_session.return_value = mock_session

        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            res = list_stations_tool(active_only=True, search="prudente", cfg=cfg)
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["stations"][0]["name"], "PRU2")

            res_all = list_stations_tool(active_only=False, cfg=cfg)
            self.assertEqual(res_all["count"], 3)

    def test_check_permissions_requires_env_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, email=None, password=None)
            with self.assertRaises(ValueError):
                check_download_permissions_tool(cfg=cfg)

    @patch("ismr_downloader.mcp_tools._get_authenticated_session")
    def test_check_permissions_success(self, mock_get_auth):
        mock_session = MagicMock()
        perm_resp = MagicMock(ok=True)
        perm_resp.json.return_value = {"allowed": ["ismr", "rinex"]}
        lim_resp = MagicMock(ok=True)
        lim_resp.json.return_value = {"limits": []}
        mock_session.get.side_effect = [perm_resp, lim_resp]

        mock_auth = MagicMock()
        mock_auth.token = "tok123"
        mock_auth.expires_at = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        mock_get_auth.return_value = (mock_session, mock_auth)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            res = check_download_permissions_tool(cfg=cfg)
            self.assertTrue(res["authenticated"])
            self.assertEqual(res["permissions"], {"allowed": ["ismr", "rinex"]})

    def test_download_data_rejected_by_guardrail(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, max_days=5)
            res = download_data_tool(
                stations=["PRU2"],
                start="2025-11-01",
                end="2025-11-20",
                cfg=cfg,
            )
            self.assertEqual(res["status"], "rejected_by_guardrail")
            self.assertTrue(len(res["warnings"]) > 0)

    @patch("ismr_downloader.mcp_tools.Downloader")
    @patch("ismr_downloader.mcp_tools._get_authenticated_session")
    def test_download_data_success_and_no_data_csv(self, mock_get_auth, mock_dl_cls):
        mock_get_auth.return_value = (MagicMock(), MagicMock())
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            dl_dir = Path(tmp) / "downloads"
            dl_dir.mkdir(parents=True, exist_ok=True)
            fake_file = dl_dir / "PRU2_test.ismr.gz"
            fake_file.write_bytes(b"0" * 1024)

            no_data_csv = Path(tmp) / "no_data.csv"
            with open(no_data_csv, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["dataset", "station", "start", "end", "message"])
                w.writerow(
                    ["ISMR", "MOR3", "2025-11-01", "2025-11-02", "No data available"]
                )

            mock_dl = MagicMock()
            mock_dl.download.return_value = [fake_file]
            mock_dl.no_data_file = no_data_csv
            mock_dl.run_log_file = Path(tmp) / "run.log"
            mock_dl_cls.return_value = mock_dl

            res = download_data_tool(
                stations=["PRU2", "MOR3"],
                start="2025-11-01",
                end="2025-11-02",
                cfg=cfg,
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["files_count"], 1)
            self.assertEqual(len(res["no_data_intervals"]), 1)
            self.assertEqual(res["no_data_intervals"][0]["station"], "MOR3")

    @patch("ismr_downloader.mcp_tools.Downloader")
    @patch("ismr_downloader.mcp_tools._get_authenticated_session")
    def test_download_data_handles_system_exit_gracefully(
        self, mock_get_auth, mock_dl_cls
    ):
        mock_get_auth.return_value = (MagicMock(), MagicMock())
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            mock_dl = MagicMock()
            mock_dl.download.side_effect = SystemExit("503 Service Unavailable")
            mock_dl.no_data_file = Path(tmp) / "missing.csv"
            mock_dl.run_log_file = Path(tmp) / "run.log"
            mock_dl_cls.return_value = mock_dl

            res = download_data_tool(
                stations=["PRU2"],
                start="2025-11-01",
                end="2025-11-02",
                cfg=cfg,
            )
            self.assertEqual(res["status"], "aborted")
            self.assertIn("503", res["reason"])

    @patch("ismr_downloader.mcp_tools.create_session")
    def test_get_calendar_s4(self, mock_create_session):
        mock_resp = MagicMock()
        mock_resp.json.return_value = [{"date": "2025-11-01", "avg_s4": 0.65}]
        mock_session = MagicMock()
        mock_session.get.return_value = mock_resp
        mock_create_session.return_value = mock_session

        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            res = get_calendar_s4_tool("pru2", 2025, 11, cfg=cfg)
            self.assertEqual(res["station"], "PRU2")
            self.assertEqual(res["data"][0]["avg_s4"], 0.65)
            with self.assertRaises(ValueError):
                get_calendar_s4_tool("PRU2", 2025, 13, cfg=cfg)


if __name__ == "__main__":
    unittest.main()
