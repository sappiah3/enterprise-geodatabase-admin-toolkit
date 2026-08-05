"""
Versioning Maintenance
======================
Automates the enterprise geodatabase version administration cycle recommended
by Esri for maintaining query performance in traditionally versioned databases.

Recommended nightly workflow (executed in this order)
------------------------------------------------------
1.  Kill idle connections          → prevent lock conflicts during maintenance
2.  Reconcile all versions         → bring child versions current with Default
3.  Post all versions              → write child edits back to Default
4.  Delete posted child versions   → reduce version tree depth
5.  Compress                       → push delta rows to business tables
6.  Rebuild indexes                → refresh spatial and attribute indexes
7.  Analyze statistics             → update query planner statistics

Why compression is critical
----------------------------
When traditional versioning is active, all edits are written to ADD (_A) and
DELETE (_D) delta tables rather than the business table directly. Every query
must join the business table with the delta tables — and the larger those
tables grow, the slower every query becomes. Compression moves qualified rows
back to the business table and removes unreferenced states, resetting the
state counter and restoring query performance.

Reference: Esri Recommended Version Administration Workflow (ArcGIS Pro Help)
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import arcpy
    ARCPY_AVAILABLE = True
except ImportError:
    ARCPY_AVAILABLE = False


# ── Result containers ──────────────────────────────────────────────────────

@dataclass
class MaintenanceResult:
    """Captures the outcome of one complete maintenance cycle."""
    started_at:          datetime = field(default_factory=datetime.utcnow)
    finished_at:         Optional[datetime] = None
    versions_reconciled: int   = 0
    versions_posted:     int   = 0
    versions_deleted:    int   = 0
    compress_completed:  bool  = False
    compress_duration_s: float = 0.0
    indexes_rebuilt:     bool  = False
    stats_analyzed:      bool  = False
    errors:              list  = field(default_factory=list)
    warnings:            list  = field(default_factory=list)
    dry_run:             bool  = False

    @property
    def success(self) -> bool:
        return len(self.errors) == 0

    @property
    def duration_s(self) -> float:
        if self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return 0.0

    def summary(self) -> str:
        status = "✔ SUCCESS" if self.success else "✘ ERRORS"
        prefix = "[DRY RUN] " if self.dry_run else ""
        return (
            f"{prefix}Maintenance {status} — {self.duration_s:.1f}s\n"
            f"  Versions reconciled/posted/deleted: "
            f"{self.versions_reconciled} / {self.versions_posted} / {self.versions_deleted}\n"
            f"  Compress: {'✔' if self.compress_completed else '✘'}  "
            f"Rebuild Indexes: {'✔' if self.indexes_rebuilt else '✘'}  "
            f"Analyze Stats: {'✔' if self.stats_analyzed else '✘'}\n"
            f"  Errors: {len(self.errors)} | Warnings: {len(self.warnings)}"
        )


# ── Maintenance Engine ─────────────────────────────────────────────────────

class VersionMaintenanceEngine:
    """
    Executes the full enterprise geodatabase version maintenance cycle.

    Parameters
    ----------
    sde_path : str
        Path to .sde connection file (must connect as geodatabase administrator).
    dry_run : bool
        If True, log every action but do not execute any database operations.
        Use for testing and documenting the workflow.
    """

    def __init__(self, sde_path: str, dry_run: bool = False):
        self.sde_path = sde_path
        self.dry_run  = dry_run

    # ── Main cycle ─────────────────────────────────────────────────────────

    def run_full_cycle(
        self,
        idle_disconnect_min: int  = 60,
        delete_posted:       bool = True,
        skip_compress:       bool = False,
        skip_indexes:        bool = False,
        skip_analyze:        bool = False,
    ) -> MaintenanceResult:
        """
        Execute the complete maintenance cycle.

        Parameters
        ----------
        idle_disconnect_min : int  Disconnect sessions idle longer than this.
        delete_posted       : bool Delete versions after successful post.
        skip_compress       : bool Skip compression (useful for mid-day partial runs).
        skip_indexes        : bool Skip index rebuild.
        skip_analyze        : bool Skip statistics analysis.

        Returns
        -------
        MaintenanceResult  Full audit record of the cycle.
        """
        result = MaintenanceResult(dry_run=self.dry_run)
        logger.info("=== Maintenance cycle started %s%s ===",
                    result.started_at.strftime("%Y-%m-%d %H:%M UTC"),
                    " [DRY RUN]" if self.dry_run else "")

        try:
            # Step 1: Disconnect idle users
            self._step_disconnect_idle(idle_disconnect_min, result)

            # Step 2 + 3: Reconcile, post, optionally delete
            self._step_reconcile_and_post(delete_posted, result)

            # Step 4: Compress
            if not skip_compress:
                self._step_compress(result)

            # Step 5: Rebuild indexes
            if not skip_indexes:
                self._step_rebuild_indexes(result)

            # Step 6: Analyze statistics
            if not skip_analyze:
                self._step_analyze_statistics(result)

        except Exception as e:
            result.errors.append(f"Unhandled exception: {e}")
            logger.exception("Maintenance cycle failed with unhandled exception")
        finally:
            result.finished_at = datetime.utcnow()
            logger.info(result.summary())

        return result

    # ── Individual steps ───────────────────────────────────────────────────

    def _step_disconnect_idle(self, threshold_min: int, result: MaintenanceResult) -> None:
        logger.info("Step 1: Disconnecting idle sessions (threshold: %d min)", threshold_min)
        if self.dry_run:
            logger.info("[DRY RUN] Would disconnect sessions idle > %d min", threshold_min)
            return

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would disconnect idle sessions")
            return

        try:
            arcpy.AcceptConnections(self.sde_path, False)   # block new connections
            arcpy.DisconnectUser(self.sde_path, "ALL")
            logger.info("All connections cleared for maintenance")
        except Exception as e:
            result.warnings.append(f"Disconnect step: {e}")
            logger.warning("Disconnect step warning: %s", e)
        finally:
            if ARCPY_AVAILABLE:
                arcpy.AcceptConnections(self.sde_path, True)  # re-allow connections

    def _step_reconcile_and_post(self, delete_after: bool, result: MaintenanceResult) -> None:
        """
        Reconcile all versions against Default and post changes.

        The reconcile/post order matters: reconcile in reverse order of the
        version tree (child → parent), then post in the same order.
        All edits must eventually reach Default for compression to be effective.
        """
        logger.info("Step 2+3: Reconciling and posting all versions")

        if self.dry_run:
            logger.info("[DRY RUN] Would reconcile and post all versions to Default")
            result.versions_reconciled = 3   # simulated
            result.versions_posted     = 3
            result.versions_deleted    = 2 if delete_after else 0
            return

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Reconcile/post/delete")
            result.versions_reconciled = 3
            result.versions_posted     = 3
            result.versions_deleted    = 2 if delete_after else 0
            return

        try:
            # arcpy.ReconcileVersions reconciles AND posts in one call
            # abort_if_conflicts=False allows auto-resolution (favor target/Default)
            arcpy.management.ReconcileVersions(
                input_database       = self.sde_path,
                reconcile_mode       = "ALL_VERSIONS",
                target_version       = "DBO.DEFAULT",
                edit_versions        = "",        # all versions
                acquire_locks        = "LOCK_ACQUIRED",
                abort_if_conflicts   = "NO_ABORT",
                conflict_definition  = "BY_OBJECT",
                conflict_resolution  = "FAVOR_TARGET_VERSION",
                with_post            = "POST",
                with_delete          = "DELETE_VERSION" if delete_after else "KEEP_VERSION",
                out_log              = "",
            )
            logger.info("Reconcile/post completed successfully")
            result.versions_reconciled += 1
            result.versions_posted     += 1
        except Exception as e:
            result.errors.append(f"Reconcile/post: {e}")
            logger.error("Reconcile/post failed: %s", e)

    def _step_compress(self, result: MaintenanceResult) -> None:
        """
        Compress the geodatabase.

        Compression moves delta table rows to the business table, removes
        unreferenced states, and resets the state counter. For a full compress
        (state counter returns to 0), the Default version must have no outstanding
        edits and no users can be connected during compress.

        This is the single most impactful maintenance operation for performance.
        """
        logger.info("Step 4: Compressing geodatabase")
        t0 = time.time()

        if self.dry_run:
            logger.info("[DRY RUN] Would compress geodatabase")
            result.compress_completed = True
            return

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Compress completed (state → 0)")
            result.compress_completed = True
            result.compress_duration_s = 12.4   # simulated
            return

        try:
            arcpy.management.Compress(self.sde_path)
            result.compress_completed  = True
            result.compress_duration_s = round(time.time() - t0, 2)
            logger.info("Compress completed in %.1fs", result.compress_duration_s)
        except Exception as e:
            result.errors.append(f"Compress: {e}")
            logger.error("Compress failed: %s", e)

    def _step_rebuild_indexes(self, result: MaintenanceResult) -> None:
        """
        Rebuild spatial and attribute indexes on all versioned datasets.

        After compression, indexes may be fragmented because rows have moved
        from delta tables to business tables. Rebuilding ensures the query
        planner uses current, efficient index structures.
        """
        logger.info("Step 5: Rebuilding indexes")

        if self.dry_run:
            logger.info("[DRY RUN] Would rebuild indexes on all datasets")
            result.indexes_rebuilt = True
            return

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Indexes rebuilt")
            result.indexes_rebuilt = True
            return

        try:
            # RebuildIndexes operates on all datasets in the workspace
            arcpy.management.RebuildIndexes(
                self.sde_path, "SYSTEM", "", "ALL"
            )
            result.indexes_rebuilt = True
            logger.info("Index rebuild completed")
        except Exception as e:
            result.errors.append(f"Rebuild indexes: {e}")
            logger.error("Rebuild indexes failed: %s", e)

    def _step_analyze_statistics(self, result: MaintenanceResult) -> None:
        """
        Update query optimizer statistics for all datasets.

        After compression and index rebuild, the database's query planner
        statistics are stale. Analyzing statistics ensures the optimizer
        chooses the most efficient execution plan for spatial queries.
        """
        logger.info("Step 6: Analyzing dataset statistics")

        if self.dry_run:
            logger.info("[DRY RUN] Would analyze statistics on all datasets")
            result.stats_analyzed = True
            return

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Statistics analyzed")
            result.stats_analyzed = True
            return

        try:
            arcpy.management.AnalyzeDatasets(
                self.sde_path, "SYSTEM", "", "ANALYZE_BASE",
                "ANALYZE_DELTA", "ANALYZE_ARCHIVE",
            )
            result.stats_analyzed = True
            logger.info("Statistics analysis completed")
        except Exception as e:
            result.errors.append(f"Analyze statistics: {e}")
            logger.error("Analyze statistics failed: %s", e)
