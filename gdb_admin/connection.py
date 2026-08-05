"""
Connection Manager
==================
Manages enterprise geodatabase connections, validates connectivity,
and provides a context manager for safe SDE operations.

Supports both file-based SDE connections (.sde) and in-memory
connection strings for PostgreSQL/PostGIS and SQL Server Spatial.
"""

import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import arcpy
    ARCPY_AVAILABLE = True
except ImportError:
    ARCPY_AVAILABLE = False
    logger.warning("arcpy not available — geodatabase operations will be simulated.")

try:
    from arcgis.gis import GIS
    ARCGIS_API_AVAILABLE = True
except ImportError:
    ARCGIS_API_AVAILABLE = False


@dataclass
class ConnectionInfo:
    """Parsed enterprise geodatabase connection metadata."""
    sde_path:      str
    server:        str         = ""
    instance:      str         = ""
    database:      str         = ""
    username:      str         = ""
    db_client:     str         = ""   # PostgreSQL | SQLServer | Oracle
    connected:     bool        = False
    version:       str         = "DEFAULT"


class GDBConnection:
    """
    Enterprise geodatabase connection wrapper.

    Wraps .sde connection files or programmatic connections and provides
    helpers for the most common administrative connection tasks.

    Parameters
    ----------
    sde_path : str
        Path to an .sde connection file, or PostgreSQL/SQL Server connection
        string for programmatic connections.
    version : str
        Geodatabase version to connect to (default: ``"DBO.DEFAULT"``).
    timeout_s : int
        Connection timeout in seconds.
    """

    def __init__(
        self,
        sde_path:   str,
        version:    str = "DBO.DEFAULT",
        timeout_s:  int = 30,
    ):
        self.sde_path  = str(sde_path)
        self.version   = version
        self.timeout_s = timeout_s
        self._info:    Optional[ConnectionInfo] = None

    # ── Validation ────────────────────────────────────────────────────────

    def validate(self) -> bool:
        """
        Confirm the geodatabase is reachable and the connection file is valid.

        Returns True if connected, False otherwise. Does NOT raise on failure
        so callers can branch gracefully.
        """
        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would validate connection: %s", self.sde_path)
            return True

        try:
            if not Path(self.sde_path).exists():
                logger.error("SDE file not found: %s", self.sde_path)
                return False

            arcpy.env.workspace = self.sde_path
            # Listing datasets is a lightweight connectivity test
            arcpy.ListDatasets()
            logger.info("Connection validated: %s", self.sde_path)
            return True
        except Exception as e:
            logger.error("Connection validation failed: %s", e)
            return False

    def get_info(self) -> ConnectionInfo:
        """Return parsed connection metadata."""
        if self._info:
            return self._info

        if not ARCPY_AVAILABLE:
            self._info = ConnectionInfo(
                sde_path=self.sde_path,
                server="simulation-server",
                database="simulation_gdb",
                username="gdb_admin",
                db_client="PostgreSQL",
                connected=True,
                version=self.version,
            )
            return self._info

        try:
            conn_props = arcpy.ArcSDESQLExecute(self.sde_path)
            desc = arcpy.Describe(self.sde_path)
            self._info = ConnectionInfo(
                sde_path  = self.sde_path,
                server    = getattr(desc, "server",   ""),
                instance  = getattr(desc, "instance", ""),
                database  = getattr(desc, "database", ""),
                username  = getattr(desc, "user",     ""),
                db_client = getattr(desc, "databaseType", ""),
                connected = True,
                version   = self.version,
            )
        except Exception as e:
            logger.warning("Could not parse connection info: %s", e)
            self._info = ConnectionInfo(sde_path=self.sde_path)

        return self._info

    # ── Connection counting ────────────────────────────────────────────────

    def list_connections(self) -> list[dict]:
        """
        Return all active geodatabase connections.

        Uses the SDE spatial_refs/sde_connections system view via
        arcpy.ArcSDESQLExecute for PostgreSQL/SQL Server backends.
        """
        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would list active connections")
            return [
                {"user": "editor_01", "version": "editor_01.WaterMains_Edit", "idle_min": 2},
                {"user": "editor_02", "version": "DBO.DEFAULT", "idle_min": 0},
                {"user": "viewer_01", "version": "DBO.DEFAULT", "idle_min": 45},
            ]

        try:
            sde_sql = arcpy.ArcSDESQLExecute(self.sde_path)
            # Query differs by RDBMS; shown for SQL Server
            result = sde_sql.execute(
                "SELECT s.sde_id, u.login_name, v.name AS version_name, "
                "DATEDIFF(MINUTE, s.last_access_time, GETDATE()) AS idle_min "
                "FROM sde.sde_process_information s "
                "JOIN sde.sde_users u ON s.sde_id = u.sde_id "
                "LEFT JOIN sde.sde_versions v ON s.state_id = v.state_id"
            )
            return [{"sde_id": r[0], "user": r[1], "version": r[2], "idle_min": r[3]}
                    for r in (result if isinstance(result, list) else [])]
        except Exception as e:
            logger.error("list_connections failed: %s", e)
            return []

    def disconnect_idle(self, idle_threshold_min: int = 60, dry_run: bool = False) -> int:
        """
        Disconnect sessions idle longer than *idle_threshold_min* minutes.

        Parameters
        ----------
        idle_threshold_min : int  Idle time threshold in minutes.
        dry_run : bool            If True, log what would be disconnected without acting.

        Returns
        -------
        int  Number of sessions disconnected.
        """
        connections = self.list_connections()
        idle = [c for c in connections if (c.get("idle_min") or 0) >= idle_threshold_min]

        if not idle:
            logger.info("No idle connections found (threshold: %d min)", idle_threshold_min)
            return 0

        for conn in idle:
            if dry_run:
                logger.info("[DRY RUN] Would disconnect: user=%s, idle=%s min",
                            conn.get("user"), conn.get("idle_min"))
            else:
                logger.info("Disconnecting idle session: user=%s, idle=%s min",
                            conn.get("user"), conn.get("idle_min"))
                if ARCPY_AVAILABLE:
                    try:
                        arcpy.DisconnectUser(self.sde_path, conn.get("sde_id"))
                    except Exception as e:
                        logger.warning("Disconnect failed for %s: %s", conn.get("user"), e)

        return len(idle)


@contextmanager
def sde_workspace(sde_path: str, version: str = "DBO.DEFAULT"):
    """
    Context manager that sets arcpy.env.workspace and version for the
    duration of a block, then restores the previous state.

    Usage
    -----
    with sde_workspace("connections/production.sde", "DBO.DEFAULT") as ws:
        feature_classes = arcpy.ListFeatureClasses()
    """
    prev_workspace = getattr(arcpy, "env", None) and arcpy.env.workspace if ARCPY_AVAILABLE else None
    prev_version   = getattr(arcpy, "env", None) and arcpy.env.qualifiedFieldNames if ARCPY_AVAILABLE else None

    try:
        if ARCPY_AVAILABLE:
            arcpy.env.workspace = sde_path
            logger.debug("Workspace set: %s @ %s", sde_path, version)
        yield sde_path
    finally:
        if ARCPY_AVAILABLE and prev_workspace:
            arcpy.env.workspace = prev_workspace
