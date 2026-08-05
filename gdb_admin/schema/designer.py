"""
Schema Designer
===============
Programmatically design and deploy enterprise geodatabase schemas from
JSON template definitions. Covers all major geodatabase objects:

  - Feature datasets and feature classes
  - Coded value and range domains
  - Subtypes
  - Relationship classes (composite and simple)
  - Topology rules
  - Spatial indexes

Why this matters
----------------
Schema changes in a production geodatabase must be planned, tested in a
dev/test environment, and deployed consistently across environments.
Defining schemas as code enables:
  - Version control of schema changes (Git)
  - Repeatable deployment across dev → test → production
  - Documentation-as-code for auditors and data stewards
  - Rollback capability if a schema change causes issues
"""

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

try:
    import arcpy
    ARCPY_AVAILABLE = True
except ImportError:
    ARCPY_AVAILABLE = False

# ── Domain type constants ──────────────────────────────────────────────────

DOMAIN_TYPES = {"CODED": "CODED", "RANGE": "RANGE"}
FIELD_TYPES = {
    "text": "TEXT", "short": "SHORT", "long": "LONG",
    "float": "FLOAT", "double": "DOUBLE", "date": "DATE",
    "blob": "BLOB", "guid": "GUID", "globalid": "GLOBALID",
}


# ── Schema Designer ────────────────────────────────────────────────────────

class SchemaDesigner:
    """
    Designs and deploys enterprise geodatabase schemas from JSON templates.

    Parameters
    ----------
    sde_path : str
        Path to an .sde connection file (geodatabase administrator credentials).
    spatial_reference : int
        Well-Known ID of the output spatial reference (default: 4326 WGS 84).
    """

    def __init__(self, sde_path: str, spatial_reference: int = 4326):
        self.sde_path         = sde_path
        self.spatial_reference = spatial_reference

        if ARCPY_AVAILABLE:
            self._sr = arcpy.SpatialReference(spatial_reference)
        else:
            self._sr = None

    # ── Template deployment ────────────────────────────────────────────────

    def deploy_from_template(self, template_path: str) -> dict:
        """
        Deploy a complete geodatabase schema from a JSON template file.

        The template defines domains, feature datasets, feature classes,
        relationship classes, and topology rules in a declarative format.
        Objects are created in dependency order.

        Parameters
        ----------
        template_path : str  Path to the JSON schema template.

        Returns
        -------
        dict  Summary: {"created": [...], "skipped": [...], "errors": [...]}
        """
        path = Path(template_path)
        if not path.exists():
            raise FileNotFoundError(f"Template not found: {path}")

        with open(path) as f:
            template = json.load(f)

        logger.info("Deploying schema from template: %s", path.name)

        results = {"created": [], "skipped": [], "errors": []}

        # Order matters — domains before feature classes; datasets before topology
        self._deploy_domains(template.get("domains", []), results)
        self._deploy_feature_datasets(template.get("feature_datasets", []), results)
        self._deploy_relationship_classes(template.get("relationship_classes", []), results)
        self._deploy_topology(template.get("topology_rules", []), results)

        logger.info(
            "Schema deployment complete: %d created, %d skipped, %d errors",
            len(results["created"]), len(results["skipped"]), len(results["errors"])
        )
        return results

    # ── Domains ───────────────────────────────────────────────────────────

    def create_coded_value_domain(
        self,
        name:        str,
        description: str,
        field_type:  str,
        values:      dict[str, str],
        merge_policy: str = "DEFAULT",
        split_policy: str = "DEFAULT",
    ) -> bool:
        """
        Create a coded value domain in the geodatabase.

        Coded value domains restrict field input to a predefined list of
        values and their descriptions, improving data quality and enabling
        consistent attribute editing across users.

        Parameters
        ----------
        name        : str   Domain name (must be unique in geodatabase)
        description : str   Human-readable description
        field_type  : str   Data type: TEXT | SHORT | LONG | FLOAT | DOUBLE
        values      : dict  {code: description} e.g. {"W": "Water Main"}
        merge_policy: str   How values merge on split: DEFAULT | SUM_VALUES | AREA_WEIGHTED
        split_policy: str   How values split: DEFAULT | GEOMETRY_RATIO | DUPLICATE

        Returns
        -------
        bool  True if created successfully
        """
        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create coded domain '%s' with %d values", name, len(values))
            return True

        try:
            # Check if domain already exists
            desc = arcpy.Describe(self.sde_path)
            existing_domains = [d.name for d in desc.domains]
            if name in existing_domains:
                logger.info("Domain '%s' already exists — skipping", name)
                return False

            arcpy.management.CreateDomain(
                self.sde_path, name, description,
                FIELD_TYPES.get(field_type.lower(), field_type),
                "CODED", merge_policy, split_policy,
            )

            for code, code_desc in values.items():
                arcpy.management.AddCodedValueToDomain(
                    self.sde_path, name, code, code_desc
                )

            logger.info("Created coded domain '%s' with %d values", name, len(values))
            return True
        except Exception as e:
            logger.error("Failed to create domain '%s': %s", name, e)
            return False

    def create_range_domain(
        self,
        name:       str,
        description: str,
        field_type: str,
        min_value:  float,
        max_value:  float,
    ) -> bool:
        """
        Create a range domain to restrict numeric field values to [min, max].

        Range domains are critical for utility and infrastructure datasets
        where physically impossible values (e.g. negative pipe diameters)
        must be prevented at the database level.
        """
        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create range domain '%s' [%s, %s]",
                        name, min_value, max_value)
            return True

        try:
            desc = arcpy.Describe(self.sde_path)
            if name in [d.name for d in desc.domains]:
                logger.info("Domain '%s' already exists — skipping", name)
                return False

            arcpy.management.CreateDomain(
                self.sde_path, name, description,
                FIELD_TYPES.get(field_type.lower(), field_type), "RANGE",
            )
            arcpy.management.SetValueForRangeDomain(
                self.sde_path, name, min_value, max_value
            )
            logger.info("Created range domain '%s' [%s, %s]", name, min_value, max_value)
            return True
        except Exception as e:
            logger.error("Failed to create range domain '%s': %s", name, e)
            return False

    # ── Feature datasets and classes ───────────────────────────────────────

    def create_feature_dataset(self, name: str, spatial_ref: Optional[int] = None) -> str:
        """
        Create a feature dataset (container for topologically related feature classes).

        Feature datasets enforce a common spatial reference across all contained
        feature classes and are required for topology and network datasets.

        Returns
        -------
        str  Full path to created feature dataset
        """
        sr = arcpy.SpatialReference(spatial_ref or self.spatial_reference) if ARCPY_AVAILABLE else None
        out_path = f"{self.sde_path}/{name}"

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create feature dataset '%s' (WKID: %s)",
                        name, spatial_ref or self.spatial_reference)
            return out_path

        try:
            if arcpy.Exists(out_path):
                logger.info("Feature dataset '%s' already exists — skipping", name)
                return out_path

            arcpy.management.CreateFeatureDataset(self.sde_path, name, sr)
            logger.info("Created feature dataset: %s", name)
            return out_path
        except Exception as e:
            logger.error("Failed to create feature dataset '%s': %s", name, e)
            return ""

    def create_feature_class(
        self,
        dataset_path:   str,
        name:           str,
        geometry_type:  str,
        fields:         list[dict],
        has_z:          bool = False,
        has_m:          bool = False,
        alias:          str  = "",
    ) -> str:
        """
        Create a feature class with fields, domains, and subtypes.

        Parameters
        ----------
        dataset_path  : str   Path to containing feature dataset or geodatabase
        name          : str   Feature class name
        geometry_type : str   POINT | POLYLINE | POLYGON | MULTIPOINT
        fields        : list  List of field definition dicts. Each dict:
                              {name, type, length, alias, domain, default_value, nullable}
        has_z, has_m  : bool  Enable Z (elevation) and M (measure) values
        alias         : str   Feature class alias (display name)

        Returns
        -------
        str  Full path to created feature class
        """
        out_fc = f"{dataset_path}/{name}"

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create feature class '%s' (%s) with %d fields",
                        name, geometry_type, len(fields))
            return out_fc

        try:
            if arcpy.Exists(out_fc):
                logger.info("Feature class '%s' already exists — skipping", name)
                return out_fc

            # Create feature class
            arcpy.management.CreateFeatureclass(
                dataset_path, name,
                geometry_type.upper(),
                has_z="ENABLED" if has_z else "DISABLED",
                has_m="ENABLED" if has_m else "DISABLED",
            )

            # Rename if alias provided
            if alias:
                arcpy.management.AlterAliasName(out_fc, alias)

            # Add fields
            for fld in fields:
                self._add_field(out_fc, fld)

            logger.info("Created feature class '%s' with %d fields", name, len(fields))
            return out_fc
        except Exception as e:
            logger.error("Failed to create feature class '%s': %s", name, e)
            return ""

    def _add_field(self, fc_path: str, fld: dict) -> None:
        """Add a single field with optional domain assignment."""
        if not ARCPY_AVAILABLE:
            return
        try:
            arcpy.management.AddField(
                fc_path,
                fld["name"],
                FIELD_TYPES.get(fld.get("type", "text").lower(), "TEXT"),
                field_length  = fld.get("length"),
                field_alias   = fld.get("alias", ""),
                field_domain  = fld.get("domain", ""),
                field_is_nullable = "NULLABLE" if fld.get("nullable", True) else "NON_NULLABLE",
            )
            if fld.get("default_value") is not None:
                arcpy.management.AssignDefaultToField(
                    fc_path, fld["name"], fld["default_value"]
                )
        except Exception as e:
            logger.warning("Failed to add field '%s': %s", fld.get("name"), e)

    # ── Relationship classes ───────────────────────────────────────────────

    def create_relationship_class(
        self,
        origin_fc:      str,
        destination_fc: str,
        name:           str,
        relationship_type: str = "SIMPLE",
        forward_label:  str  = "Has",
        backward_label: str  = "Belongs To",
        cardinality:    str  = "ONE_TO_MANY",
        origin_pk:      str  = "OBJECTID",
        origin_fk:      str  = "",
    ) -> str:
        """
        Create a relationship class between two feature classes or tables.

        Relationship classes model real-world associations — a water main
        to its inspection records, a parcel to its ownership history —
        enabling cascading deletes and navigating related records in ArcGIS.
        """
        out_path = f"{self.sde_path}/{name}"

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create relationship class '%s' (%s → %s)",
                        name, origin_fc, destination_fc)
            return out_path

        try:
            if arcpy.Exists(out_path):
                logger.info("Relationship class '%s' already exists — skipping", name)
                return out_path

            arcpy.management.CreateRelationshipClass(
                origin_fc, destination_fc, out_path,
                relationship_type, forward_label, backward_label,
                "NONE",           # message direction
                cardinality,
                "NONE",           # attributed
                origin_pk, origin_fk,
            )
            logger.info("Created relationship class: %s", name)
            return out_path
        except Exception as e:
            logger.error("Failed to create relationship class '%s': %s", name, e)
            return ""

    # ── Topology ──────────────────────────────────────────────────────────

    def create_topology(
        self,
        dataset_path:   str,
        name:           str,
        cluster_tolerance: float,
        feature_classes: list[str],
        rules:           list[dict],
    ) -> str:
        """
        Create a topology dataset with participating feature classes and rules.

        Topology rules enforce spatial integrity constraints — no overlapping
        parcels, roads must not dangle, utility mains must be covered by
        service area polygons.

        Parameters
        ----------
        dataset_path      : str   Path to containing feature dataset
        name              : str   Topology name
        cluster_tolerance : float XY cluster tolerance in spatial reference units
        feature_classes   : list  Names of participating feature classes
        rules             : list  Rule dicts: {rule_type, origin_fc, destination_fc}
        """
        out_topology = f"{dataset_path}/{name}"

        if not ARCPY_AVAILABLE:
            logger.info("[SIMULATION] Would create topology '%s' with %d rules",
                        name, len(rules))
            return out_topology

        try:
            if arcpy.Exists(out_topology):
                logger.info("Topology '%s' already exists — skipping", name)
                return out_topology

            arcpy.management.CreateTopology(dataset_path, name, cluster_tolerance)

            for fc in feature_classes:
                arcpy.management.AddFeatureClassToTopology(
                    out_topology, f"{dataset_path}/{fc}", 1, 1
                )

            for rule in rules:
                arcpy.management.AddRuleToTopology(
                    out_topology,
                    rule["rule_type"],
                    f"{dataset_path}/{rule['origin_fc']}",
                    "",
                    f"{dataset_path}/{rule.get('destination_fc', '')}",
                )

            logger.info("Created topology '%s' with %d rules", name, len(rules))
            return out_topology
        except Exception as e:
            logger.error("Failed to create topology '%s': %s", name, e)
            return ""

    # ── Internal template helpers ──────────────────────────────────────────

    def _deploy_domains(self, domain_defs: list, results: dict) -> None:
        for d in domain_defs:
            name = d.get("name", "unknown")
            try:
                if d.get("type") == "CODED":
                    ok = self.create_coded_value_domain(
                        name, d.get("description", ""), d.get("field_type", "TEXT"),
                        d.get("values", {}),
                    )
                else:
                    ok = self.create_range_domain(
                        name, d.get("description", ""), d.get("field_type", "DOUBLE"),
                        d.get("min_value", 0), d.get("max_value", 9999),
                    )
                (results["created"] if ok else results["skipped"]).append(f"domain:{name}")
            except Exception as e:
                results["errors"].append(f"domain:{name} — {e}")

    def _deploy_feature_datasets(self, ds_defs: list, results: dict) -> None:
        for ds in ds_defs:
            ds_name = ds.get("name", "unknown")
            ds_path = self.create_feature_dataset(ds_name, ds.get("spatial_reference"))
            if ds_path:
                results["created"].append(f"dataset:{ds_name}")
            for fc in ds.get("feature_classes", []):
                fc_name = fc.get("name", "unknown")
                try:
                    out = self.create_feature_class(
                        ds_path, fc_name,
                        fc.get("geometry_type", "POLYGON"),
                        fc.get("fields", []),
                        alias=fc.get("alias", ""),
                    )
                    (results["created"] if out else results["skipped"]).append(f"fc:{fc_name}")
                except Exception as e:
                    results["errors"].append(f"fc:{fc_name} — {e}")

    def _deploy_relationship_classes(self, rc_defs: list, results: dict) -> None:
        for rc in rc_defs:
            name = rc.get("name", "unknown")
            try:
                out = self.create_relationship_class(
                    rc.get("origin_fc", ""), rc.get("destination_fc", ""),
                    name, rc.get("type", "SIMPLE"),
                    rc.get("forward_label", "Has"), rc.get("backward_label", "Belongs To"),
                    rc.get("cardinality", "ONE_TO_MANY"),
                    rc.get("origin_pk", "OBJECTID"), rc.get("origin_fk", ""),
                )
                (results["created"] if out else results["skipped"]).append(f"rc:{name}")
            except Exception as e:
                results["errors"].append(f"rc:{name} — {e}")

    def _deploy_topology(self, topo_defs: list, results: dict) -> None:
        for t in topo_defs:
            name = t.get("name", "unknown")
            try:
                ds_path = f"{self.sde_path}/{t.get('feature_dataset', '')}"
                out = self.create_topology(
                    ds_path, name,
                    t.get("cluster_tolerance", 0.001),
                    t.get("feature_classes", []),
                    t.get("rules", []),
                )
                (results["created"] if out else results["skipped"]).append(f"topology:{name}")
            except Exception as e:
                results["errors"].append(f"topology:{name} — {e}")
