"""
Version Health Monitor
======================
Queries enterprise geodatabase system tables to produce quantitative
health metrics for the versioning subsystem. Provides early warning of
conditions that degrade performance before they become critical.

Key metrics tracked
-------------------
- State tree depth     : How many states exist since last full compress
- Oldest version age   : Days since oldest version was created
- Delta table row counts: Current backlog in ADD and DELETE tables
- Orphaned versions    : Versions whose owners no longer exist as DB users
- Version tree diagram : ASCII representation for log and report output

Interpreting the metrics
------------------------
State tree depth > 1000   → Compress is overdue; queries will be slow
Delta rows > 100,000      → Heavy editing without compress; check for
                            long-running edits blocking reconcile/post
Oldest version > 14 days  → Editors may have abandoned versions;
                            these block effective compression
Orphaned versions         → Immediate cleanup required; they accumulate
                            delta rows indefinitely
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import arcpy
    ARCPY_AVAILABLE = True
except ImportError:
    ARCPY_AVAILABLE = False


# ── Health report ──────────────────────────────────────────────────────────

@dataclass
class VersionHealthReport:
    """Snapshot of geodatabase versioning health at a point in time."""
    generated_at:       datetime = field(default_factory=datetime.utcnow)
    sde_path:           str      = ""

    # Version inventory
    total_versions:     int      = 0
    default_state_id:   int      = 0
    oldest_version_days: float   = 0.0
    orphaned_versions:  list     = field(default_factory=list)
    long_running:       list     = field(default_factory=list)  # > 7 days

    # Delta table metrics
    total_delta_rows:   int      = 0
    largest_delta_fc:   str      = ""
    largest_delta_rows: int      = 0

    # State tree
    state_tree_depth:   int      = 0
    unreferenced_states: int     = 0

    # Computed recommendation
    recommendation:     str      = ""
    health_score:       int      = 100    # 0 (critical) → 100 (healthy)

    def __post_init__(self):
        self._compute_health()

    def _compute_health(self) -> None:
        score  = 100
        issues = []

        if self.state_tree_depth > 5000:
            score -= 40
            issues.append("CRITICAL: State tree depth > 5000 — compress immediately")
        elif self.state_tree_depth > 1000:
            score -= 20
            issues.append("WARNING: State tree depth > 1000 — compress tonight")

        if self.oldest_version_days > 30:
            score -= 25
            issues.append(f"CRITICAL: Version age {self.oldest_version_days:.0f} days — investigate abandoned versions")
        elif self.oldest_version_days > 14:
            score -= 15
            issues.append(f"WARNING: Version age {self.oldest_version_days:.0f} days — remind editors to post")

        if self.orphaned_versions:
            score -= 20
            issues.append(f"CRITICAL: {len(self.orphaned_versions)} orphaned version(s) — clean up immediately")

        if self.total_delta_rows > 500_000:
            score -= 15
            issues.append(f"WARNING: {self.total_delta_rows:,} delta rows — large editing backlog")

        self.health_score = max(0, score)
        if not issues:
            self.recommendation = "✔ Geodatabase versioning health is good. No immediate action required."
        else:
            self.recommendation = " | ".join(issues)

    def summary(self) -> str:
        bars = "█" * (self.health_score // 10) + "░" * (10 - self.health_score // 10)
        return (
            f"Version Health Report — {self.generated_at.strftime('%Y-%m-%d %H:%M UTC')}\n"
            f"Health Score:        [{bars}] {self.health_score}/100\n"
            f"Total Versions:      {self.total_versions}\n"
            f"Orphaned Versions:   {len(self.orphaned_versions)}\n"
            f"Oldest Version:      {self.oldest_version_days:.1f} days\n"
            f"State Tree Depth:    {self.state_tree_depth:,}\n"
            f"Total Delta Rows:    {self.total_delta_rows:,}\n"
            f"Largest Delta FC:    {self.largest_delta_fc} ({self.largest_delta_rows:,} rows)\n"
            f"Recommendation:      {self.recommendation}"
        )


# ── Version Monitor ────────────────────────────────────────────────────────

class VersionMonitor:
    """
    Queries enterprise geodatabase system tables to produce version health metrics.

    Uses arcpy.da.ListVersions() and direct SQL queries via
    arcpy.ArcSDESQLExecute for low-level metrics not exposed through the
    ArcPy API.

    Parameters
    ----------
    sde_path : str
        .sde connection file (geodatabase administrator credentials).
    """

    def __init__(self, sde_path: str):
        self.sde_path = sde_path

    # ── Public interface ───────────────────────────────────────────────────

    def health_report(self) -> VersionHealthReport:
        """Generate a complete version health snapshot."""
        report = VersionHealthReport(sde_path=self.sde_path)

        if not ARCPY_AVAILABLE:
            return self._simulated_report()

        try:
            self._populate_version_inventory(report)
            self._populate_delta_metrics(report)
            self._populate_state_tree(report)
        except Exception as e:
            logger.error("Health report generation failed: %s", e)

        return report

    def list_versions(self) -> list[dict]:
        """
        Return all geodatabase versions with metadata.

        Returns
        -------
        list[dict]  One dict per version with keys:
                    name, owner, description, created, modified,
                    parent, access, state_id
        """
        if not ARCPY_AVAILABLE:
            return self._simulated_versions()

        try:
            versions = []
            for v in arcpy.da.ListVersions(self.sde_path):
                versions.append({
                    "name":        v.name,
                    "owner":       v.name.split(".")[0] if "." in v.name else "sde",
                    "description": v.description,
                    "created":     v.created,
                    "modified":    v.modified,
                    "parent":      v.parentVersionName,
                    "access":      v.access,
                    "state_id":    v.stateId,
                })
            return versions
        except Exception as e:
            logger.error("list_versions failed: %s", e)
            return []

    def find_orphaned_versions(self) -> list[dict]:
        """
        Identify versions whose owner no longer exists as a database user.

        Orphaned versions accumulate delta rows indefinitely because their
        owner can never log in to post or delete them. They must be deleted
        by the geodatabase administrator.
        """
        versions = self.list_versions()
        if not ARCPY_AVAILABLE:
            return []

        try:
            sde_sql = arcpy.ArcSDESQLExecute(self.sde_path)
            result  = sde_sql.execute(
                "SELECT login_name FROM sde.sde_users"
            )
            db_users = {r[0].lower() for r in (result or [])}
        except Exception:
            db_users = set()

        orphans = []
        for v in versions:
            if v["name"].upper() in ("SDE.DEFAULT", "DBO.DEFAULT"):
                continue
            owner = v["owner"].lower()
            if owner not in db_users:
                orphans.append(v)

        if orphans:
            logger.warning("Found %d orphaned version(s): %s",
                           len(orphans), [o["name"] for o in orphans])
        return orphans

    def delete_version(self, version_name: str, dry_run: bool = False) -> bool:
        """
        Delete a geodatabase version by name.

        Only the version owner or the geodatabase administrator can delete
        a version. This is typically used to clean up orphaned versions or
        versions that have been posted and are no longer needed.
        """
        if dry_run:
            logger.info("[DRY RUN] Would delete version: %s", version_name)
            return True

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would delete version: %s", version_name)
            return True

        try:
            arcpy.management.DeleteVersion(self.sde_path, version_name)
            logger.info("Deleted version: %s", version_name)
            return True
        except Exception as e:
            logger.error("Failed to delete version '%s': %s", version_name, e)
            return False

    def version_tree(self) -> str:
        """
        Return an ASCII diagram of the version tree (parent → child relationships).

        Useful for log files and HTML reports to visualize version depth.
        """
        versions = self.list_versions()
        if not versions:
            return "(no versions)"

        children: dict[str, list] = {}
        for v in versions:
            parent = v.get("parent") or ""
            children.setdefault(parent, []).append(v["name"])

        lines: list[str] = []
        default_name = next(
            (v["name"] for v in versions if v["name"].upper() in ("SDE.DEFAULT", "DBO.DEFAULT")), ""
        )

        def _draw(name: str, prefix: str, is_last: bool) -> None:
            connector = "└── " if is_last else "├── "
            lines.append(f"{prefix}{connector}{name}")
            sub_prefix = prefix + ("    " if is_last else "│   ")
            kids = children.get(name, [])
            for i, kid in enumerate(kids):
                _draw(kid, sub_prefix, i == len(kids) - 1)

        lines.append(default_name or "DEFAULT")
        for i, child in enumerate(children.get(default_name, [])):
            _draw(child, "", i == len(children.get(default_name, [])) - 1)

        return "\n".join(lines)

    # ── Private helpers ────────────────────────────────────────────────────

    def _populate_version_inventory(self, report: VersionHealthReport) -> None:
        versions = self.list_versions()
        report.total_versions = len(versions)
        report.orphaned_versions = self.find_orphaned_versions()

        now = datetime.utcnow()
        ages = []
        long_running = []
        for v in versions:
            if v["name"].upper() in ("SDE.DEFAULT", "DBO.DEFAULT"):
                continue
            if v.get("created"):
                try:
                    age = (now - v["created"].replace(tzinfo=None)).days
                    ages.append(age)
                    if age > 7:
                        long_running.append({**v, "age_days": age})
                except Exception:
                    pass

        report.oldest_version_days = max(ages) if ages else 0
        report.long_running        = long_running

    def _populate_delta_metrics(self, report: VersionHealthReport) -> None:
        """Query delta table sizes via direct SQL (SQL Server syntax shown)."""
        if not ARCPY_AVAILABLE:
            return
        try:
            sde_sql = arcpy.ArcSDESQLExecute(self.sde_path)
            # Get total row count across all delta tables
            result = sde_sql.execute(
                "SELECT SUM(row_count) FROM ("
                "  SELECT SUM(1) AS row_count FROM sde.sde_table_registry tr "
                "  INNER JOIN sys.tables t ON t.name = tr.table_name + '_A' "
                "  UNION ALL "
                "  SELECT SUM(1) FROM sde.sde_table_registry tr "
                "  INNER JOIN sys.tables t ON t.name = tr.table_name + '_D'"
                ") delta_counts"
            )
            if result and result[0][0]:
                report.total_delta_rows = int(result[0][0])
        except Exception as e:
            logger.debug("Delta metric query failed (expected on some RDBMS): %s", e)

    def _populate_state_tree(self, report: VersionHealthReport) -> None:
        """Get current state ID (proxy for state tree depth since last compress)."""
        if not ARCPY_AVAILABLE:
            return
        try:
            sde_sql = arcpy.ArcSDESQLExecute(self.sde_path)
            result  = sde_sql.execute(
                "SELECT state_id FROM sde.sde_versions "
                "WHERE name = 'DEFAULT' AND owner = 'SDE'"
            )
            if result and result[0][0]:
                report.default_state_id = int(result[0][0])
                report.state_tree_depth = report.default_state_id
        except Exception as e:
            logger.debug("State tree query failed: %s", e)

    def _simulated_report(self) -> VersionHealthReport:
        """Return a realistic simulated health report for demo/test environments."""
        return VersionHealthReport(
            sde_path            = self.sde_path,
            total_versions      = 7,
            default_state_id    = 842,
            oldest_version_days = 9.3,
            orphaned_versions   = [],
            long_running        = [
                {"name": "editor_02.WaterMains_Nov",
                 "owner": "editor_02", "age_days": 9}
            ],
            total_delta_rows    = 24_817,
            largest_delta_fc    = "WaterMains",
            largest_delta_rows  = 18_442,
            state_tree_depth    = 842,
            unreferenced_states = 12,
        )

    def _simulated_versions(self) -> list[dict]:
        now = datetime.utcnow()
        return [
            {"name": "DBO.DEFAULT",            "owner": "dbo",       "parent": "",
             "access": "Protected", "created": now - timedelta(days=365), "state_id": 842},
            {"name": "editor_01.Parcels_Edit",  "owner": "editor_01", "parent": "DBO.DEFAULT",
             "access": "Private",   "created": now - timedelta(days=3),   "state_id": 839},
            {"name": "editor_02.WaterMains_Nov","owner": "editor_02", "parent": "DBO.DEFAULT",
             "access": "Private",   "created": now - timedelta(days=9),   "state_id": 801},
        ]
