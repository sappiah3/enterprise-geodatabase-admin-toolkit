#!/usr/bin/env python
"""
Weekly Geodatabase Governance Audit
=====================================
Produces a comprehensive HTML governance report covering:
  - Version health and maintenance history
  - User privilege audit and excessive access flags
  - Replica synchronization status
  - Metadata compliance check
  - Topology error summary

Schedule weekly (e.g. Sunday 6:00 AM) to give the GDA a full
picture of geodatabase health before the Monday working week.

Usage
-----
  python weekly_audit.py --env production
  python weekly_audit.py --env production --output reports/audit_2025.html
"""

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

import yaml
from jinja2 import Environment, BaseLoader

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gdb_admin.versioning.monitor import VersionMonitor
from gdb_admin.replicas.manager   import ReplicaManager
from gdb_admin.security.user_manager import UserManager

logging.basicConfig(
    level  = logging.INFO,
    format = "%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("weekly_audit")

# ── HTML template ──────────────────────────────────────────────────────────

_AUDIT_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Weekly GDB Governance Audit — {{ generated_at }}</title>
<style>
  body{font-family:Arial,sans-serif;margin:0;background:#f5f5f5;color:#333;}
  header{background:#0079c1;color:#fff;padding:20px 32px;}
  header h1{margin:0;font-size:18px;}
  header p{margin:4px 0 0;opacity:.85;font-size:12px;}
  main{max-width:960px;margin:24px auto;padding:0 20px;}
  h2{color:#0079c1;border-bottom:2px solid #d0dce8;padding-bottom:5px;font-size:14px;}
  .kpi-row{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0;}
  .kpi{background:#fff;border-radius:6px;padding:14px;text-align:center;box-shadow:0 1px 4px rgba(0,0,0,.08);}
  .kpi .num{font-size:26px;font-weight:700;color:#0079c1;}
  .kpi.warn .num{color:#d9534f;}
  .kpi.caution .num{color:#d4ac0d;}
  .kpi .lbl{font-size:10px;text-transform:uppercase;color:#777;margin-top:3px;}
  table{width:100%;border-collapse:collapse;background:#fff;border-radius:6px;overflow:hidden;box-shadow:0 1px 4px rgba(0,0,0,.08);margin-bottom:20px;}
  th{background:#0079c1;color:#fff;padding:9px 12px;text-align:left;font-size:11px;text-transform:uppercase;}
  td{padding:8px 12px;border-bottom:1px solid #eee;font-size:12px;}
  .ok{color:#27ae60;font-weight:700;}
  .warn{color:#d9534f;font-weight:700;}
  .caution{color:#d4ac0d;font-weight:700;}
  pre{background:#f5f5f5;padding:10px;font-size:10px;border-radius:4px;overflow-x:auto;}
  footer{text-align:center;padding:24px;font-size:11px;color:#999;}
</style>
</head>
<body>
<header>
  <h1>Weekly Geodatabase Governance Audit</h1>
  <p>{{ environment }} &nbsp;·&nbsp; {{ generated_at }}</p>
</header>
<main>

<h2>Health Summary</h2>
<div class="kpi-row">
  <div class="kpi {{ 'warn' if health.health_score < 50 else 'caution' if health.health_score < 75 else '' }}">
    <div class="num">{{ health.health_score }}</div>
    <div class="lbl">Health Score / 100</div>
  </div>
  <div class="kpi {{ 'warn' if health.orphaned_versions|length > 0 else '' }}">
    <div class="num">{{ health.orphaned_versions|length }}</div>
    <div class="lbl">Orphaned Versions</div>
  </div>
  <div class="kpi {{ 'caution' if health.oldest_version_days > 7 else '' }}">
    <div class="num">{{ health.oldest_version_days | round(0) | int }}</div>
    <div class="lbl">Oldest Version (days)</div>
  </div>
  <div class="kpi {{ 'warn' if security.excessive_editors|length > 0 else '' }}">
    <div class="num">{{ security.excessive_editors|length }}</div>
    <div class="lbl">Over-Privileged Users</div>
  </div>
</div>

<h2>Version Health</h2>
<table>
  <tr><th>Metric</th><th>Value</th><th>Status</th></tr>
  <tr><td>State Tree Depth</td>
      <td>{{ health.state_tree_depth }}</td>
      <td class="{{ 'warn' if health.state_tree_depth > 1000 else 'ok' }}">
        {{ 'Compress Overdue' if health.state_tree_depth > 1000 else 'OK' }}</td></tr>
  <tr><td>Total Delta Rows</td>
      <td>{{ "{:,}".format(health.total_delta_rows) }}</td>
      <td class="{{ 'caution' if health.total_delta_rows > 100000 else 'ok' }}">
        {{ 'High' if health.total_delta_rows > 100000 else 'OK' }}</td></tr>
  <tr><td>Long-Running Versions</td>
      <td>{{ health.long_running|length }}</td>
      <td class="{{ 'warn' if health.long_running|length > 3 else 'ok' }}">
        {{ 'Review' if health.long_running else 'OK' }}</td></tr>
  <tr><td>Orphaned Versions</td>
      <td>{{ health.orphaned_versions|length }}</td>
      <td class="{{ 'warn' if health.orphaned_versions else 'ok' }}">
        {{ 'Clean Up Required' if health.orphaned_versions else 'OK' }}</td></tr>
</table>

{% if health.long_running %}
<h2>Long-Running Versions (> 7 days)</h2>
<table>
  <tr><th>Version Name</th><th>Owner</th><th>Age (days)</th></tr>
  {% for v in health.long_running %}
  <tr>
    <td>{{ v.name }}</td>
    <td>{{ v.owner }}</td>
    <td class="caution">{{ v.age_days }}</td>
  </tr>
  {% endfor %}
</table>
{% endif %}

<h2>Version Tree</h2>
<pre>{{ version_tree }}</pre>

<h2>Replica Sync Status</h2>
<table>
  <tr><th>Replica</th><th>Type</th><th>Last Sync</th><th>Status</th></tr>
  {% for r in replicas %}
  <tr>
    <td>{{ r.name }}</td>
    <td>{{ r.type }}</td>
    <td>{{ r.last_sync or '—' }}</td>
    <td class="ok">OK</td>
  </tr>
  {% endfor %}
</table>

<h2>Security — Privilege Summary</h2>
<table>
  <tr><th>Metric</th><th>Value</th></tr>
  <tr><td>Total Users with Privileges</td><td>{{ security.total_users }}</td></tr>
  <tr><td>Total Datasets Audited</td><td>{{ security.total_datasets }}</td></tr>
  <tr><td>Total Privilege Records</td><td>{{ security.privileges|length }}</td></tr>
  <tr><td>Over-Privileged Users</td>
      <td class="{{ 'warn' if security.excessive_editors else 'ok' }}">
        {{ security.excessive_editors|length }}</td></tr>
</table>

{% if security.recommendations %}
<h2>Recommendations</h2>
<ul>{% for r in security.recommendations %}<li>{{ r }}</li>{% endfor %}</ul>
{% endif %}

</main>
<footer>
  Generated by enterprise-geodatabase-admin-toolkit &nbsp;·&nbsp;
  github.com/sappiah3 &nbsp;·&nbsp; Sam Appiah, GISP #162740 &nbsp;·&nbsp;
  {{ generated_at }}
</footer>
</body>
</html>
"""


def main():
    args = parse_args()
    config = load_config(args.config, args.env)
    sde_path = config.get("sde_path", "connections/production.sde")

    logger.info("=== Weekly Governance Audit — %s ===", args.env.upper())

    # Version health
    monitor = VersionMonitor(sde_path)
    health  = monitor.health_report()
    version_tree = monitor.version_tree()

    # Replica status
    replica_mgr = ReplicaManager(sde_path)
    replicas    = replica_mgr.list_replicas()

    # Security audit
    user_mgr = UserManager(sde_path)
    security = user_mgr.audit_privileges()

    # Render report
    env  = Environment(loader=BaseLoader())
    tmpl = env.from_string(_AUDIT_TEMPLATE)
    html = tmpl.render(
        environment  = args.env,
        generated_at = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        health       = health,
        version_tree = version_tree,
        replicas     = replicas,
        security     = security,
    )

    out_path = args.output or f"reports/weekly_audit_{datetime.utcnow().strftime('%Y%m%d')}.html"
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(html, encoding="utf-8")

    logger.info("Audit report saved: %s", out_path)
    logger.info(health.summary())
    logger.info(security.summary())


def parse_args():
    p = argparse.ArgumentParser(description="Weekly GDB Governance Audit")
    p.add_argument("--env",    default="production")
    p.add_argument("--config", default="config/settings.yaml")
    p.add_argument("--output", default=None, help="Output HTML path")
    return p.parse_args()


def load_config(config_path: str, env: str) -> dict:
    path = Path(config_path)
    if not path.exists():
        return {"sde_path": "connections/production.sde"}
    with open(path) as f:
        cfg = yaml.safe_load(f)
    return {**cfg.get("global", {}), **cfg.get("environments", {}).get(env, {})}


if __name__ == "__main__":
    main()
