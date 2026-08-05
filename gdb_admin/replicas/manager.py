"""
Replica Manager
===============
Manages geodatabase replicas for distributed data access and offline editing.

Replica types supported
-----------------------
One-Way Replica (from parent)
    Parent → Child synchronization. Child is read-only. Used to distribute
    a production database to field teams, reporting servers, or view-only
    environments — offloading query load from the production geodatabase.

Two-Way Replica
    Bidirectional synchronization. Both parent and child can be edited.
    Changes are synchronized and conflicts detected/resolved on sync.
    Used for distributed editing workflows where field offices maintain
    local geodatabases that must periodically merge with the enterprise.

Check-Out Replica
    A single-user offline editing replica. An editor checks out a subset
    of data, edits it offline, and checks back in. Used for field work
    where connectivity is unreliable.

Synchronization conflict resolution
-------------------------------------
When both parent and child have edits to the same feature since the last
sync, a conflict occurs. Resolution strategies:
    DUPLICATE  → Keep both versions (editor must manually resolve)
    IN_FAVOR_OF_GDB1 / GDB2  → One side wins automatically
The geodatabase administrator defines the default strategy per replica.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import arcpy
    ARCPY_AVAILABLE = True
except ImportError:
    ARCPY_AVAILABLE = False


@dataclass
class ReplicaInfo:
    """Metadata for one geodatabase replica."""
    name:            str
    replica_type:    str   # ONE_WAY | TWO_WAY | CHECKOUT
    parent_sde:      str
    child_sde:       str
    datasets:        list  = field(default_factory=list)
    last_sync:       Optional[datetime] = None
    sync_count:      int   = 0
    has_conflicts:   bool  = False
    status:          str   = "UNKNOWN"


@dataclass
class SyncResult:
    """Outcome of a replica synchronization operation."""
    replica_name:    str
    direction:       str
    started_at:      datetime = field(default_factory=datetime.utcnow)
    finished_at:     Optional[datetime] = None
    success:         bool  = False
    conflicts_found: int   = 0
    conflicts_resolved: int = 0
    error:           str  = ""

    @property
    def duration_s(self) -> float:
        if self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return 0.0


class ReplicaManager:
    """
    Manages the lifecycle of enterprise geodatabase replicas.

    Parameters
    ----------
    parent_sde : str
        Path to parent (production) .sde connection file.
    """

    def __init__(self, parent_sde: str):
        self.parent_sde = parent_sde

    # ── Create ─────────────────────────────────────────────────────────────

    def create_one_way_replica(
        self,
        child_sde:        str,
        replica_name:     str,
        datasets:         list[str],
        direction:        str  = "CHILD_DATA_SENDER",
        spatial_filter:   Optional[str] = None,
        dry_run:          bool = False,
    ) -> bool:
        """
        Create a one-way replica from parent to child geodatabase.

        One-way replicas are the most common administrative tool for
        distributing production data to read-only consumers — field tablets,
        reporting servers, or backup geodatabases — without exposing the
        production database to heavy query loads.

        Parameters
        ----------
        child_sde     : str   Path to child .sde connection file.
        replica_name  : str   Unique name for this replica.
        datasets      : list  Feature class or table paths to replicate.
        direction     : str   CHILD_DATA_SENDER (child → parent) or
                              PARENT_DATA_SENDER (parent → child).
        spatial_filter: str   Optional feature class path for spatial filter.
        dry_run       : bool  Log without executing.

        Returns
        -------
        bool  True if replica created successfully.
        """
        if dry_run:
            logger.info("[DRY RUN] Would create one-way replica '%s' → %s",
                        replica_name, child_sde)
            return True

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create one-way replica '%s'", replica_name)
            return True

        try:
            arcpy.management.CreateReplica(
                in_data       = datasets,
                in_type       = "ONE_WAY_REPLICA",
                out_geodatabase = child_sde,
                out_name      = replica_name,
                access_type   = "FULL",
                initial_data_sender = direction,
                expand_feature_classes_and_tables = "USE_DEFAULTS",
                reuse_schema  = "DO_NOT_REUSE",
                get_related_data = "GET_RELATED",
                geometry_features = spatial_filter or "",
                archiving     = "DO_NOT_USE_ARCHIVING",
            )
            logger.info("Created one-way replica: %s", replica_name)
            return True
        except Exception as e:
            logger.error("Failed to create replica '%s': %s", replica_name, e)
            return False

    def create_two_way_replica(
        self,
        child_sde:    str,
        replica_name: str,
        datasets:     list[str],
        dry_run:      bool = False,
    ) -> bool:
        """
        Create a two-way replica for bidirectional distributed editing.

        Two-way replicas allow field offices or remote teams to edit data
        locally and periodically synchronize with the enterprise geodatabase.
        Conflict detection and resolution must be configured carefully.
        """
        if dry_run:
            logger.info("[DRY RUN] Would create two-way replica '%s'", replica_name)
            return True

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create two-way replica '%s'", replica_name)
            return True

        try:
            arcpy.management.CreateReplica(
                in_data          = datasets,
                in_type          = "TWO_WAY_REPLICA",
                out_geodatabase  = child_sde,
                out_name         = replica_name,
                access_type      = "FULL",
                get_related_data = "GET_RELATED",
            )
            logger.info("Created two-way replica: %s", replica_name)
            return True
        except Exception as e:
            logger.error("Failed to create two-way replica '%s': %s", replica_name, e)
            return False

    # ── Synchronize ────────────────────────────────────────────────────────

    def sync_replica(
        self,
        replica_name:      str,
        child_sde:         str,
        direction:         str = "FROM_GEODATABASE2_TO_1",
        conflict_policy:   str = "IN_FAVOR_OF_GDB1",
        conflict_definition: str = "BY_OBJECT",
        dry_run:           bool = False,
    ) -> SyncResult:
        """
        Synchronize a replica between parent and child geodatabases.

        Parameters
        ----------
        replica_name    : str   Name of the replica to synchronize.
        child_sde       : str   Path to child .sde connection.
        direction       : str   FROM_GEODATABASE1_TO_2 | FROM_GEODATABASE2_TO_1 | BOTH_DIRECTIONS
        conflict_policy : str   IN_FAVOR_OF_GDB1 | IN_FAVOR_OF_GDB2 | DUPLICATE
        conflict_definition: str BY_OBJECT | BY_ATTRIBUTE
        dry_run         : bool  Log without executing.

        Returns
        -------
        SyncResult
        """
        result = SyncResult(replica_name=replica_name, direction=direction)

        if dry_run:
            logger.info("[DRY RUN] Would sync replica '%s' (%s)", replica_name, direction)
            result.success = True
            result.finished_at = datetime.utcnow()
            return result

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Syncing replica '%s'", replica_name)
            result.success = True
            result.finished_at = datetime.utcnow()
            return result

        try:
            arcpy.management.SynchronizeChanges(
                geodatabase_1  = self.parent_sde,
                in_replica     = replica_name,
                geodatabase_2  = child_sde,
                in_direction   = direction,
                conflict_policy= conflict_policy,
                conflict_definition = conflict_definition,
                reconcile_with_parent_version = "DO_NOT_RECONCILE",
            )
            result.success     = True
            result.finished_at = datetime.utcnow()
            logger.info("Sync complete: '%s' in %.1fs", replica_name, result.duration_s)
        except Exception as e:
            result.error       = str(e)
            result.finished_at = datetime.utcnow()
            logger.error("Sync failed for '%s': %s", replica_name, e)

        return result

    def sync_all(
        self,
        direction: str = "FROM_GEODATABASE2_TO_1",
        dry_run:   bool = False,
    ) -> list[SyncResult]:
        """
        Synchronize all registered replicas in the parent geodatabase.

        Returns
        -------
        list[SyncResult]  One result per replica.
        """
        replicas = self.list_replicas()
        results  = []

        for replica in replicas:
            logger.info("Syncing replica: %s", replica["name"])
            result = self.sync_replica(
                replica_name = replica["name"],
                child_sde    = replica.get("child_sde", ""),
                direction    = direction,
                dry_run      = dry_run,
            )
            results.append(result)

        succeeded = sum(1 for r in results if r.success)
        logger.info("Sync all complete: %d / %d replicas succeeded", succeeded, len(results))
        return results

    # ── Inventory ──────────────────────────────────────────────────────────

    def list_replicas(self) -> list[dict]:
        """Return all replicas registered in the parent geodatabase."""
        if not ARCPY_AVAILABLE:
            return [
                {"name": "FieldOps_East_OneWay",   "type": "ONE_WAY",  "child_sde": "connections/field_east.sde"},
                {"name": "ReportingServer_OneWay",  "type": "ONE_WAY",  "child_sde": "connections/reporting.sde"},
                {"name": "FieldOffice_TwoWay",      "type": "TWO_WAY",  "child_sde": "connections/field_office.sde"},
            ]

        try:
            replicas = arcpy.da.ListReplicas(self.parent_sde)
            return [
                {
                    "name":       r.name,
                    "type":       r.replicaType,
                    "child_sde":  "",   # not always available via API
                    "owner":      r.owner,
                    "version":    r.replicaVersion,
                    "created":    r.creationDate,
                    "last_sync":  r.lastSyncDate,
                }
                for r in replicas
            ]
        except Exception as e:
            logger.error("list_replicas failed: %s", e)
            return []

    def remove_replica(self, replica_name: str, dry_run: bool = False) -> bool:
        """
        Remove a replica from the geodatabase.

        This does NOT delete data from the child geodatabase — it only
        unregisters the replica relationship, stopping future synchronization.
        """
        if dry_run:
            logger.info("[DRY RUN] Would remove replica: %s", replica_name)
            return True

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would remove replica: %s", replica_name)
            return True

        try:
            arcpy.management.UnregisterReplica(self.parent_sde, replica_name)
            logger.info("Replica removed: %s", replica_name)
            return True
        except Exception as e:
            logger.error("Failed to remove replica '%s': %s", replica_name, e)
            return False

    # ── Reporting ──────────────────────────────────────────────────────────

    def report(self, sync_results: list[SyncResult]) -> str:
        """Return a plain-text sync report for logging or email notification."""
        lines = [
            "═══ Replica Sync Report ═══",
            f"Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}",
            f"Replicas synced: {len(sync_results)}",
            "",
        ]
        for r in sync_results:
            status = "✔" if r.success else "✘"
            lines.append(
                f"  {status} {r.replica_name} ({r.direction}) — "
                f"{r.duration_s:.1f}s"
                + (f" | ERROR: {r.error}" if r.error else "")
            )
        return "\n".join(lines)
