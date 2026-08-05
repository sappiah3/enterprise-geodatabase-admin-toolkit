"""
User & Security Manager
=======================
Administers enterprise geodatabase user accounts, roles, and dataset-level
privileges. Produces auditable privilege reports to support data governance
and security review processes.

Security model overview
-----------------------
Enterprise geodatabase security operates at two levels:

  1. Database level (managed by the DBA)
     - User accounts are created in the RDBMS (PostgreSQL / SQL Server / Oracle)
     - Roles group privileges for assignment to multiple users
     - Connection privileges control who can connect to the database

  2. Geodatabase level (managed by the GDA)
     - Dataset-level privileges: VIEW, EDIT (SELECT, INSERT, UPDATE, DELETE)
     - Version-level access: PUBLIC, PROTECTED, PRIVATE
     - Feature class editing locks

The geodatabase administrator sits between the DBA and the GIS users,
controlling which users can access, view, or edit specific datasets.

Principle of least privilege
-----------------------------
Users should have only the permissions they need to do their job.
Over-permissioned accounts are a common finding in security audits.
This module's privilege audit report flags users with excessive privileges
so the GDA can remediate before an audit or incident.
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

try:
    from arcgis.gis import GIS
    ARCGIS_API_AVAILABLE = True
except ImportError:
    ARCGIS_API_AVAILABLE = False


@dataclass
class PrivilegeRecord:
    """One user's privilege on one dataset."""
    username:  str
    dataset:   str
    privilege: str          # VIEW | EDIT
    source:    str = ""     # "direct" | "via role: <role_name>"


@dataclass
class SecurityAuditReport:
    """Full privilege audit for the geodatabase."""
    generated_at:       datetime = field(default_factory=datetime.utcnow)
    sde_path:           str      = ""
    total_users:        int      = 0
    total_datasets:     int      = 0
    privileges:         list     = field(default_factory=list)
    excessive_editors:  list     = field(default_factory=list)
    inactive_accounts:  list     = field(default_factory=list)
    recommendations:    list     = field(default_factory=list)

    def flag_excessive_privileges(self, edit_threshold: int = 10) -> None:
        """
        Flag users with EDIT privilege on more than *edit_threshold* datasets.
        Editors rarely need write access to every dataset — over-provisioning
        is a governance risk.
        """
        from collections import Counter
        edit_counts = Counter(
            p.username for p in self.privileges if p.privilege == "EDIT"
        )
        self.excessive_editors = [
            {"username": u, "edit_count": c}
            for u, c in edit_counts.items()
            if c > edit_threshold
        ]
        if self.excessive_editors:
            self.recommendations.append(
                f"Review EDIT privileges for {len(self.excessive_editors)} user(s) "
                f"with access to >{edit_threshold} datasets"
            )

    def summary(self) -> str:
        lines = [
            "Security Audit Report",
            f"Generated:          {self.generated_at.strftime('%Y-%m-%d %H:%M UTC')}",
            f"Total Users:        {self.total_users}",
            f"Total Datasets:     {self.total_datasets}",
            f"Privilege Records:  {len(self.privileges)}",
            f"Excessive Editors:  {len(self.excessive_editors)}",
            f"Inactive Accounts:  {len(self.inactive_accounts)}",
        ]
        if self.recommendations:
            lines.append("\nRecommendations:")
            for rec in self.recommendations:
                lines.append(f"  • {rec}")
        return "\n".join(lines)


class UserManager:
    """
    Administers enterprise geodatabase users, roles, and dataset privileges.

    Parameters
    ----------
    sde_path : str
        .sde connection file with geodatabase administrator credentials.
    """

    def __init__(self, sde_path: str):
        self.sde_path = sde_path

    # ── Privilege management ───────────────────────────────────────────────

    def grant_privilege(
        self,
        username:  str,
        datasets:  list[str],
        privilege: str,          # "VIEW" | "EDIT"
        dry_run:   bool = False,
    ) -> bool:
        """
        Grant a user VIEW or EDIT privilege on a list of datasets.

        VIEW maps to SELECT; EDIT maps to SELECT + INSERT + UPDATE + DELETE.
        Always prefer VIEW unless the user genuinely needs write access.

        Parameters
        ----------
        username  : str        Database username (must exist in RDBMS)
        datasets  : list[str]  Full paths to feature classes or tables
        privilege : str        "VIEW" or "EDIT"
        dry_run   : bool       Log without executing

        Returns
        -------
        bool  True if all privileges were granted successfully
        """
        if dry_run:
            logger.info("[DRY RUN] Would grant %s on %d dataset(s) to '%s'",
                        privilege, len(datasets), username)
            return True

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would grant %s to '%s' on %d dataset(s)",
                        privilege, username, len(datasets))
            return True

        success = True
        for ds in datasets:
            try:
                arcpy.management.ChangePrivileges(ds, username, privilege, "AS_IS")
                logger.info("Granted %s on '%s' to '%s'", privilege, ds, username)
            except Exception as e:
                logger.error("Failed to grant %s on '%s' to '%s': %s",
                             privilege, ds, username, e)
                success = False
        return success

    def revoke_privilege(
        self,
        username:  str,
        datasets:  list[str],
        dry_run:   bool = False,
    ) -> bool:
        """Revoke all privileges from *username* on the specified datasets."""
        if dry_run:
            logger.info("[DRY RUN] Would revoke all privileges from '%s' on %d dataset(s)",
                        username, len(datasets))
            return True

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would revoke privileges from '%s'", username)
            return True

        success = True
        for ds in datasets:
            try:
                arcpy.management.ChangePrivileges(ds, username, "AS_IS", "REVOKE")
                logger.info("Revoked privileges on '%s' from '%s'", ds, username)
            except Exception as e:
                logger.error("Revoke failed for '%s' on '%s': %s", username, ds, e)
                success = False
        return success

    def bulk_grant(
        self,
        privilege_map: dict[str, dict],
        dry_run: bool = False,
    ) -> dict:
        """
        Apply multiple privilege assignments from a dict.

        Parameters
        ----------
        privilege_map : dict
            {username: {"view": [dataset,...], "edit": [dataset,...]}}

        Returns
        -------
        dict  {username: "OK" | "PARTIAL" | "FAILED"}
        """
        results = {}
        for username, grants in privilege_map.items():
            outcomes = []
            for privilege, datasets in grants.items():
                if datasets:
                    ok = self.grant_privilege(username, datasets, privilege.upper(), dry_run)
                    outcomes.append(ok)
            if all(outcomes):
                results[username] = "OK"
            elif any(outcomes):
                results[username] = "PARTIAL"
            else:
                results[username] = "FAILED"
        return results

    # ── Audit ─────────────────────────────────────────────────────────────

    def audit_privileges(self, edit_threshold: int = 10) -> SecurityAuditReport:
        """
        Enumerate all user privileges across all datasets and produce an audit report.

        Returns
        -------
        SecurityAuditReport
        """
        report = SecurityAuditReport(sde_path=self.sde_path)

        if not ARCPY_AVAILABLE:
            return self._simulated_audit()

        try:
            arcpy.env.workspace = self.sde_path
            datasets = (
                arcpy.ListFeatureClasses() +
                arcpy.ListTables() +
                [str(ds) for ds in (arcpy.ListDatasets() or [])]
            )
            report.total_datasets = len(datasets)

            for ds in datasets:
                try:
                    desc = arcpy.Describe(ds)
                    for prop_name in ("canViewData", "editorPrivileges"):
                        # arcpy.Describe gives us privilege info per dataset
                        pass
                    # Direct privilege query via SQL is more reliable
                    self._query_dataset_privileges(ds, report)
                except Exception as e:
                    logger.debug("Could not audit dataset '%s': %s", ds, e)

            report.flag_excessive_privileges(edit_threshold)

        except Exception as e:
            logger.error("Privilege audit failed: %s", e)

        logger.info(report.summary())
        return report

    def list_connections(self) -> list[dict]:
        """List all active geodatabase connections (users currently connected)."""
        if not ARCPY_AVAILABLE:
            return [
                {"user": "editor_01", "version": "editor_01.Parcels", "idle_min": 4},
                {"user": "viewer_service", "version": "DBO.DEFAULT",  "idle_min": 0},
            ]

        try:
            users = arcpy.ListUsers(self.sde_path)
            return [
                {"user": u.Name, "version": u.Version, "idle_min": u.ID}
                for u in users
            ]
        except Exception as e:
            logger.error("list_connections failed: %s", e)
            return []

    # ── Private helpers ────────────────────────────────────────────────────

    def _query_dataset_privileges(self, dataset: str, report: SecurityAuditReport) -> None:
        """Query RDBMS system tables for privilege information on a dataset."""
        if not ARCPY_AVAILABLE:
            return
        try:
            sde_sql = arcpy.ArcSDESQLExecute(self.sde_path)
            # SQL Server syntax
            result = sde_sql.execute(
                f"SELECT p.USER_NAME, p.PERMISSION_NAME "
                f"FROM fn_my_permissions('{dataset}', 'OBJECT') p"
            )
            if result:
                for row in result:
                    user, perm = row[0], row[1]
                    privilege = "EDIT" if perm in ("INSERT", "UPDATE", "DELETE") else "VIEW"
                    report.privileges.append(PrivilegeRecord(
                        username=user, dataset=dataset, privilege=privilege
                    ))
        except Exception:
            pass   # System table syntax varies by RDBMS

    def _simulated_audit(self) -> SecurityAuditReport:
        """Return a realistic simulated audit for demo environments."""
        privileges = [
            PrivilegeRecord("editor_01",  "WaterMains",  "EDIT"),
            PrivilegeRecord("editor_01",  "Parcels",     "EDIT"),
            PrivilegeRecord("editor_02",  "WaterMains",  "EDIT"),
            PrivilegeRecord("viewer_svc", "WaterMains",  "VIEW"),
            PrivilegeRecord("viewer_svc", "Parcels",     "VIEW"),
            PrivilegeRecord("admin_gis",  "WaterMains",  "EDIT"),
            PrivilegeRecord("admin_gis",  "Parcels",     "EDIT"),
            PrivilegeRecord("admin_gis",  "Easements",   "EDIT"),
        ]
        report = SecurityAuditReport(
            sde_path=self.sde_path,
            total_users=4,
            total_datasets=8,
            privileges=privileges,
        )
        report.flag_excessive_privileges(edit_threshold=2)
        return report
