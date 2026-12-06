import threading
import urllib.error
import urllib.request
from datetime import timedelta

import pytest

from finops import db, rules, web
from tests.test_trends_report_db import run


def _seed(path, now):
    conn = db.connect(path)
    db.save_run(conn, run("r_old", now - timedelta(days=40), 999), [], [])
    db.save_run(conn, run("r1", now - timedelta(days=2), 20.0), [], [])
    cf = rules.ComputeFlag("databricks", "c1", "<script>x</script>", "RUNNING", [rules.NO_AUTO_TERM, rules.IDLE_TIMEOUT],
                           True, 2.7, 5, 5, False, 0, 4, False, 64.8)
    sf = rules.StorageFlag("lakehouse.silver.events", 3000, 30, 10.0, 1, 1.0, "BOTH", True, ["OPTIMIZE t;"])
    db.save_run(conn, run("r2", now - timedelta(hours=1), 150.0), [cf], [sf])
    conn.close()


def test_load_latest_run_and_window(cfg, now, tmp_path):
    path = tmp_path / "a.db"
    _seed(path, now)
    d = web.load(db.connect_readonly(path), cfg, now)
    assert [r.run_id for r in d.runs] == ["r1", "r2"]
    assert len(d.compute) == 1 and d.compute[0].violations.count(",") == 1
    assert d.storage[0].recommended_action == "BOTH"
    assert d.trend.baseline_usd == 20.0 and d.trend.over_budget


def test_page_escapes_and_flags_alert(cfg, now, tmp_path):
    path = tmp_path / "a.db"
    _seed(path, now)
    text = web.page(cfg, path, "prapon@gmail.com", now)
    assert "<script>x</script>" not in text and "&lt;script&gt;" in text
    assert 'class="tile alert"' in text and 'class="bar alert"' in text
    assert "signed in as <!--email_off-->prapon@gmail.com<!--/email_off-->" in text
    assert "Wed 14 Oct 07:00" in text  # latest run shown in Bangkok time
    assert "No successful audit" not in text
    assert "No successful audit for 5 days" in web.page(cfg, path, None, now + timedelta(days=5))


def test_zero_waste_baseline_and_ticks(cfg, now, tmp_path):
    conn = db.connect(tmp_path / "a.db")
    for i in range(3):
        db.save_run(conn, run(f"r{i}", now - timedelta(days=i), 0.0), [], [])
    conn.close()
    text = web.page(cfg, tmp_path / "a.db", None, now)
    assert "7-day avg $0.00" in text and "$0.50</text>" in text


def test_page_without_db_or_runs(cfg, now, tmp_path):
    assert "No audit runs" in web.page(cfg, tmp_path / "missing.db", None, now)
    db.connect(tmp_path / "empty.db").close()
    assert "No audit runs" in web.page(cfg, tmp_path / "empty.db", None, now)
    assert not (tmp_path / "missing.db").exists()


def test_readonly_connection_cannot_write(tmp_path):
    db.connect(tmp_path / "a.db").close()
    conn = db.connect_readonly(tmp_path / "a.db")
    with pytest.raises(Exception, match="readonly"):
        conn.execute("DELETE FROM audit_runs")


def test_http_routes(cfg, tmp_path):
    server = web.make_server(cfg, tmp_path / "missing.db", "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/") as r:
            assert r.status == 200 and "no-store" in r.headers["Cache-Control"]
            assert "Lakehouse FinOps" in r.read().decode()
        with urllib.request.urlopen(base + "/healthz") as r:
            assert r.read() == b"ok\n"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/etc/passwd")
        assert e.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_healthy_inventory_renders_on_all_clear_run(cfg, now, tmp_path):
    path = tmp_path / "inv.db"
    conn = db.connect(path)
    comp_inv = [
        rules.ComputeInventory(
            "databricks-sql", "warehouse", "wh1", "Serverless Starter Warehouse",
            "STOPPED", "Small · Serverless", 10, "HEALTHY", [],
        ),
    ]
    tbl_inv = [
        rules.TableInventory("lakehouse.bronze.stripe_events", 3, 0.00012, 0.04, 0, 0.0, "HEALTHY", "2026-10-13 05:00:00"),
        rules.TableInventory("lakehouse.gold.daily_revenue", 1, 0.00001, 0.01, 0, 0.0, "HEALTHY", None),
    ]
    db.save_run(conn, run("r_ok", now, 0.0), [], [], comp_inv, tbl_inv)
    conn.close()
    text = web.page(cfg, path, None, now)
    assert "All Clear" in text
    assert "Delta tables · 2 checked" in text
    assert "lakehouse.bronze.stripe_events" in text
    assert "Compute &amp; SQL warehouses · 1 checked" in text
    assert "Serverless Starter Warehouse" in text
    assert "10 min" in text
    assert "0 clusters · 1 warehouse checked" in text
    assert "0 of 2 tables" in text


def test_legacy_db_without_inventory_tables_still_loads(cfg, now, tmp_path):
    path = tmp_path / "legacy.db"
    conn = db.connect(path)
    db.save_run(conn, run("r1", now, 0.0), [], [])
    conn.execute("DROP TABLE compute_inventory")
    conn.execute("DROP TABLE table_inventory")
    conn.commit()
    conn.close()
    d = web.load(db.connect_readonly(path), cfg, now)
    assert len(d.runs) == 1
    assert d.compute_inventory == [] and d.table_inventory == []
