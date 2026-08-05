#!/usr/bin/env python
"""
Nightly Geodatabase Maintenance Script
=======================================
Schedulable entry point for the enterprise geodatabase nightly maintenance
cycle. Designed to be run via Windows Task Scheduler at 2:00 AM or
equivalent cron job on Linux ArcGIS Enterprise deployments.

Schedule this script to run every night when editor load is lowest.
The --dry-run flag lets you validate the workflow in a staging environment
before deploying to production.

Windows Task Scheduler setup
-----------------------------
  Program:   C:\\Python310\\python.exe
  Arguments: C:\\gdb_admin\\scripts\\nightly_maintenance.py --env production
  Start in:  C:\\gdb_admin

  Recommended trigger: Daily, 2:00 AM
  Run whether user is logged in or not: ✓
  Run with highest privileges: ✓

Cron setup (Linux ArcGIS Enterprise)
--------------------------------------
  0 2 * * * /path/to/arcgis/bin/python /opt/gdb_admin/scripts/nightly_maintenance.py --env production

Usage
-----
  python nightly_maintenance.py --env production
  python nightly_maintenance.py --env production --dry-run
  python nightly_maintenance.py --env staging   --skip-compress
  python nightly_maintenance.py --env production --email-report
"""

import argparse
import logging
import os
import smtplib
import sys
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import yaml
from jinja2 import Environment, BaseLoader

# Add project root to path so imports work when run as script
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gdb_admin.versioning.maintenance import VersionMaintenanceEngine, MaintenanceResult
from gdb_admin.versioning.monitor    import VersionMonitor, VersionHealthReport

logging.basicConfig(
    level   = logging.INFO,
    format  = "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            f"logs/maintenance_{datetime.utcnow().strftime('%Y%m%d')}.log",
            mode="a",
        ) if Path("logs").exists() else logging.StreamHandler(),
    ],
)
logger = logging.getLogger("nightly_maintenance")


# ── HTML report template ───────────────────────────────────────────────────

_REPORT_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>GDB Maintenance Report — {{ run_date }}</title>
<style>
  body{font-family:Arial,sans-serif;max-width:720px;margin:24px auto;color:#333;}
  h1{color:#0079c1;font-size:18px;border-bottom:2px solid #0079c1;padding-bottom:6px;}
  h2{color:#444;font-size:14px;margin-top:24px;}
  .status-ok   {color:#27ae60;font-weight:700;}
  .status-warn {color:#d4ac0d;font-weight:700;}
  .status-fail {color:#c0392b;font-weight:700;}
  table{width:100%;border-collapse:collapse;margin:10px 0;}
  th{background:#0079c1;color:#fff;padding:8px;text-align:left;font-size:12px;}
  td{padding:7px 8px;border-bottom:1px solid #eee;font-size:12px;}
  .health-bar-track{background:#eee;border-radius:4px;height:10px;width:200px;display:inline-block;}
  .health-bar-fill{height:100%;border-radius:4px;background:{{ health_color }};}
  .step-ok   {color:#27ae60;}
  .step-fail {color:#c0392b;}
  pre{background:#f5f5f5;padding:10px;font-size:11px;border-radius:4px;overflow:auto;}
</style>
</head>
<body>
<h1>Enterprise Geodatabase Maintenance Report</h1>
<p>
  Environment: <strong>{{ environment }}</strong> &nbsp;·&nbsp;
  Run date: <strong>{{ run_date }}</strong> &nbsp;·&nbsp;
  Duration: <strong>{{ duration }}</strong>s
  {% if dry_run %}<span style="color:#d4ac0d;font-weight:700;"> [DRY RUN]</span>{% endif %}
</p>

<h2>Overall Status</h2>
<table>
  <tr><th>Step</th><th>Result</th><th>Notes</th></tr>
  <tr><td>Reconcile &amp; Post</td>
      <td class="{{ 'step-ok' if result.versions_posted > 0 else 'step-fail' }}">
        {{ result.versions_reconciled }} reconciled, {{ result.versions_posted }} posted,
        {{ result.versions_deleted }} deleted</td>
      <td></td></tr>
  <tr><td>Compress</td>
      <td class="{{ 'step-ok' if result.compress_completed else 'step-fail' }}">
        {{ '✔ Complete' if result.compress_completed else '✘ Not run' }}
        ({{ result.compress_duration_s }}s)</td>
      <td></td></tr>
  <tr><td>Rebuild Indexes</td>
      <td class="{{ 'step-ok' if result.indexes_rebuilt else 'step-fail' }}">
        {{ '✔ Complete' if result.indexes_rebuilt else '✘ Not run' }}</td>
      <td></td></tr>
  <tr><td>Analyze Statistics</td>
      <td class="{{ 'step-ok' if result.stats_analyzed else 'step-fail' }}">
        {{ '✔ Complete' if result.stats_analyzed else '✘ Not run' }}</td>
      <td></td></tr>
</table>

{% if result.errors %}
<h2 style="color:#c0392b;">Errors ({{ result.errors|length }})</h2>
<ul>{% for e in result.errors %}<li>{{ e }}</li>{% endfor %}</ul>
{% endif %}

<h2>Version Health (Pre-Maintenance)</h2>
<table>
  <tr><th>Metric</th><th>Value</th></tr>
  <tr><td>Health Score</td>
      <td>
        <div class="health-bar-track">
          <div class="health-bar-fill" style="width:{{ health.health_score }}%;"></div>
        </div>
        &nbsp;{{ health.health_score }}/100
      </td></tr>
  <tr><td>Total Versions</td>     <td>{{ health.total_versions }}</td></tr>
  <tr><td>Oldest Version Age</td> <td>{{ health.oldest_version_days | round(1) }} days</td></tr>
  <tr><td>State Tree Depth</td>   <td>{{ health.state_tree_depth }}</td></tr>
  <tr><td>Total Delta Rows</td>   <td>{{ "{:,}".format(health.total_delta_rows) }}</td></tr>
  <tr><td>Orphaned Versions</td>  <td>{{ health.orphaned_versions|length }}</td></tr>
</table>

{% if health.recommendation %}
<p><strong>Recommendation:</strong> {{ health.recommendation }}</p>
{% endif %}

<h2>Version Tree</h2>
<pre>{{ version_tree }}</pre>

<hr>
<p style="font-size:11px;color:#999;">
  Generated by enterprise-geodatabase-admin-toolkit &nbsp;·&nbsp;
  github.com/sappiah3 &nbsp;·&nbsp; Sam Appiah, GISP #162740
</p>
</body>
</html>
"""


# ── Main workflow ──────────────────────────────────────────────────────────

def main():
    args = parse_args()

    logger.info("═══ Nightly GDB Maintenance — %s %s═══",
                args.env.upper(),
                "[DRY RUN] " if args.dry_run else "")

    # Load configuration
    config = load_config(args.config, args.env)
    sde_path = config["sde_path"]

    # Pre-maintenance health snapshot
    logger.info("Capturing pre-maintenance health snapshot...")
    monitor = VersionMonitor(sde_path)
    health  = monitor.health_report()
    version_tree = monitor.version_tree()
    logger.info("\n%s", health.summary())

    # Run maintenance cycle
    engine = VersionMaintenanceEngine(sde_path, dry_run=args.dry_run)
    result = engine.run_full_cycle(
        idle_disconnect_min = config.get("idle_disconnect_min", 60),
        delete_posted       = config.get("delete_posted_versions", True),
        skip_compress       = args.skip_compress,
        skip_indexes        = args.skip_indexes,
        skip_analyze        = args.skip_analyze,
    )

    # Generate HTML report
    report_html = generate_html_report(result, health, version_tree, args)
    report_path = save_report(report_html, args.env)
    logger.info("HTML report saved: %s", report_path)

    # Send email if configured
    if args.email_report and config.get("email"):
        send_email_report(report_html, result, config["email"], args.env)

    # Exit code: non-zero if maintenance had errors
    sys.exit(0 if result.success else 1)


def parse_args():
    p = argparse.ArgumentParser(description="Nightly GDB Maintenance")
    p.add_argument("--env",           default="production",
                   help="Environment name (must match config key)")
    p.add_argument("--config",        default="config/settings.yaml",
                   help="Path to settings.yaml")
    p.add_argument("--dry-run",       action="store_true",
                   help="Log all actions without executing database operations")
    p.add_argument("--skip-compress", action="store_true")
    p.add_argument("--skip-indexes",  action="store_true")
    p.add_argument("--skip-analyze",  action="store_true")
    p.add_argument("--email-report",  action="store_true",
                   help="Send HTML report via email after maintenance")
    return p.parse_args()


def load_config(config_path: str, env: str) -> dict:
    path = Path(config_path)
    if not path.exists():
        logger.warning("Config not found at %s — using defaults", config_path)
        return {
            "sde_path":               "connections/production.sde",
            "idle_disconnect_min":    60,
            "delete_posted_versions": True,
        }
    with open(path) as f:
        all_config = yaml.safe_load(f)
    env_config = all_config.get("environments", {}).get(env, {})
    global_cfg = all_config.get("global", {})
    return {**global_cfg, **env_config}


def generate_html_report(
    result: MaintenanceResult,
    health: VersionHealthReport,
    version_tree: str,
    args,
) -> str:
    health_color = (
        "#27ae60" if health.health_score >= 75
        else "#d4ac0d" if health.health_score >= 50
        else "#c0392b"
    )
    env = Environment(loader=BaseLoader())
    tmpl = env.from_string(_REPORT_TEMPLATE)
    return tmpl.render(
        environment  = args.env,
        run_date     = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        duration     = round(result.duration_s, 1),
        dry_run      = args.dry_run,
        result       = result,
        health       = health,
        version_tree = version_tree,
        health_color = health_color,
    )


def save_report(html: str, env: str) -> str:
    reports_dir = Path("reports")
    reports_dir.mkdir(exist_ok=True)
    filename = reports_dir / f"maintenance_{env}_{datetime.utcnow().strftime('%Y%m%d_%H%M')}.html"
    filename.write_text(html, encoding="utf-8")
    return str(filename)


def send_email_report(html: str, result: MaintenanceResult, email_config: dict, env: str) -> None:
    status = "✔ SUCCESS" if result.success else "✘ ERRORS"
    subject = f"[GDB Maintenance] {env.upper()} — {status} — {datetime.utcnow().strftime('%Y-%m-%d')}"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = email_config.get("from_address", "gdb_admin@example.com")
    msg["To"]      = ", ".join(email_config.get("to_addresses", []))
    msg.attach(MIMEText(html, "html"))

    try:
        with smtplib.SMTP(email_config.get("smtp_host", "localhost"),
                          email_config.get("smtp_port", 25)) as server:
            server.sendmail(msg["From"], email_config["to_addresses"], msg.as_string())
        logger.info("Email report sent to: %s", msg["To"])
    except Exception as e:
        logger.error("Failed to send email report: %s", e)


if __name__ == "__main__":
    main()
