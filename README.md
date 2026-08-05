# Enterprise Geodatabase Administration Toolkit

![ArcGIS Enterprise](https://img.shields.io/badge/ArcGIS%20Enterprise-11.x-blue)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![ArcPy](https://img.shields.io/badge/ArcPy-3.x-orange)
![License](https://img.shields.io/badge/License-MIT-green)

A production-grade Python toolkit for administering ArcGIS Enterprise geodatabases — covering all eight core responsibilities of a competent geodatabase administrator.

Built on **ArcPy** and the **ArcGIS API for Python**, this toolkit automates the maintenance, monitoring, schema management, versioning, replica synchronization, security auditing, and data governance workflows that keep an enterprise geodatabase healthy and performant.

---

## Why This Exists

Enterprise geodatabases are foundational to GIS infrastructure — but they are often under-administered. A geodatabase that hasn't been compressed in weeks degrades in performance. Delta tables grow silently until queries time out. Orphaned versions accumulate. Replica synchronization falls behind. User privileges sprawl.

This toolkit converts those manual, error-prone tasks into scripted, auditable, logged workflows that can be scheduled and monitored — the same approach used to reduce data validation errors by 14% and improve pipeline throughput by over 80% in production environments.

---

## Core Capabilities

| Module | Responsibility |
|---|---|
| `gdb_admin.schema` | Feature class schema design, domain management, topology, relationship classes |
| `gdb_admin.versioning` | Nightly compress/reconcile/post/rebuild cycle; version tree health monitoring |
| `gdb_admin.replicas` | Replica creation, synchronization, conflict detection, health reporting |
| `gdb_admin.security` | User management, role assignment, privilege auditing, connection monitoring |
| `gdb_admin.performance` | Delta table analysis, index health, state tree depth, storage metrics |
| `gdb_admin.quality` | Automated QA/QC, metadata validation, domain compliance, topology error detection |
| `gdb_admin.upgrade` | Pre-upgrade health checks, compatibility validation, upgrade sequencing |
| `scripts/` | Schedulable entry points: nightly maintenance, weekly audit, schema deployment |

---

## Quick Start

### Requirements

- ArcGIS Pro 3.x or ArcGIS Enterprise 11.x (ArcPy required for geodatabase operations)
- Python 3.10+ (via ArcGIS Pro conda environment or standalone ArcPy)
- ArcGIS API for Python (`arcgis` package)

```bash
git clone https://github.com/sappiah3/enterprise-geodatabase-admin-toolkit.git
cd enterprise-geodatabase-admin-toolkit
pip install -r requirements.txt
```

### Configure

```bash
cp config/settings.example.yaml config/settings.yaml
# Edit settings.yaml with your geodatabase connection details
```

### Run nightly maintenance

```bash
# Schedule this via Windows Task Scheduler or cron
python scripts/nightly_maintenance.py --env production

# Dry run (log what would happen without executing)
python scripts/nightly_maintenance.py --env production --dry-run
```

### Run weekly audit

```bash
python scripts/weekly_audit.py --output reports/audit_$(date +%Y%m%d).html
```

### Deploy a schema from template

```bash
python scripts/schema_deploy.py \
  --template config/schema_templates/utilities_schema.json \
  --connection config/connections/production.sde
```

---

## Nightly Maintenance Workflow

The `scripts/nightly_maintenance.py` script implements the recommended Esri enterprise geodatabase maintenance cycle:

```
1. Pre-flight checks       → Confirm geodatabase is accessible, note current state
2. Kill idle connections   → Disconnect users inactive > N minutes
3. Reconcile & Post        → Walk version tree bottom-up; reconcile then post to Default
4. Delete child versions   → Remove versions that have been posted and are no longer needed
5. Compress                → Push delta table rows to business tables; reset state counter
6. Rebuild indexes         → Rebuild spatial and attribute indexes on all versioned datasets
7. Analyze statistics      → Update query planner statistics for all datasets
8. Post-flight report      → Log metrics, delta table sizes, compress results
9. Email notification      → Send HTML health report to GIS admin team
```

---

## Example: Schema Deployment

```python
from gdb_admin.schema.designer import SchemaDesigner

# Connect to enterprise geodatabase
designer = SchemaDesigner("config/connections/production.sde")

# Define and deploy a feature dataset with domains, subtypes, and topology
designer.deploy_from_template("config/schema_templates/utilities_schema.json")
```

## Example: Version Health Check

```python
from gdb_admin.versioning.monitor import VersionMonitor

monitor = VersionMonitor("config/connections/production.sde")
report = monitor.health_report()

print(f"State tree depth:    {report.state_tree_depth}")
print(f"Oldest version age:  {report.oldest_version_days} days")
print(f"Delta table rows:    {report.total_delta_rows:,}")
print(f"Recommendation:      {report.recommendation}")
```

## Example: Replica Sync

```python
from gdb_admin.replicas.manager import ReplicaManager

mgr = ReplicaManager("config/connections/production.sde")
results = mgr.sync_all(direction="from_replica")
mgr.report(results)
```

## Example: Security Audit

```python
from gdb_admin.security.user_manager import UserManager

mgr = UserManager("config/connections/production.sde")
audit = mgr.audit_privileges()
audit.flag_excessive_privileges()
audit.save_html("reports/security_audit.html")
```

---

## Project Structure

```
enterprise-geodatabase-admin-toolkit/
├── gdb_admin/
│   ├── connection.py          # Connection manager + SDE connection context
│   ├── schema/
│   │   ├── designer.py        # Schema design: feature classes, domains, topology
│   │   └── validator.py       # Schema compliance validation
│   ├── versioning/
│   │   ├── maintenance.py     # Compress, reconcile/post, rebuild, analyze
│   │   └── monitor.py         # Version tree health, delta table metrics
│   ├── replicas/
│   │   └── manager.py         # Replica lifecycle: create, sync, monitor, remove
│   ├── security/
│   │   └── user_manager.py    # User admin, role management, privilege audit
│   ├── performance/
│   │   └── monitor.py         # Health dashboard, storage metrics, index fragmentation
│   ├── quality/
│   │   └── governance.py      # QA/QC rules, metadata audit, domain compliance
│   └── upgrade/
│       └── checker.py         # Pre-upgrade health check, compatibility report
├── scripts/
│   ├── nightly_maintenance.py # Schedulable nightly maintenance workflow
│   ├── weekly_audit.py        # Weekly health and governance report
│   └── schema_deploy.py       # Deploy schema from JSON template
├── config/
│   ├── settings.example.yaml
│   └── schema_templates/
│       └── utilities_schema.json
├── tests/
│   ├── test_schema.py
│   ├── test_versioning.py
│   └── test_quality.py
└── reports/                   # Generated HTML reports land here
```

---

## Tech Stack

| Component | Technology |
|---|---|
| Geodatabase operations | ArcPy (ArcGIS Pro / ArcGIS Enterprise) |
| Portal/AGOL operations | ArcGIS API for Python 2.x |
| Scheduling | Windows Task Scheduler / cron |
| Reporting | Jinja2 HTML templates |
| Configuration | PyYAML |
| Logging | Python logging (rotating file + console) |

---

## Author

**Sam Appiah, GISP** — github.com/sappiah3 · GISP Certification No. 162740

---

## License

MIT
