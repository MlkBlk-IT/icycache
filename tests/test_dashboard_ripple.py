"""Test du dashboard ECharts (static/dashboard.html).

Le dashboard utilise ECharts, theme clair, navigation dynamique.
Ce test verifie que le dashboard existe et contient les elements cles.
"""
import re
from pathlib import Path

DASH = Path(__file__).resolve().parent.parent / "static" / "dashboard.html"
SRC = DASH.read_text(encoding="utf-8")


def test_dashboard_exists():
    assert DASH.exists(), "static/dashboard.html introuvable"


def test_dashboard_has_echarts():
    """Le dashboard utilise ECharts."""
    assert "echarts" in SRC.lower(), "ECharts doit etre present"


def test_dashboard_has_navigation():
    """Navigation definie dans l'array NAV (genere dynamiquement)."""
    nav_views = [
        "overview", "cache", "models", "savings",
        "latency", "mcp", "ledger", "routing", "quickstart", "help", "about"
    ]
    for view in nav_views:
        assert f"'{view}'" in SRC, f"Vue {view} manquante dans NAV"


def test_dashboard_has_kpi_grid():
    """Grille KPI 4 colonnes (classe .k4) et cartes KPI (.kpi)."""
    assert "k4" in SRC, "Grille 4 colonnes (.k4) manquante"
    assert ".kpi" in SRC, "Cartes KPI (.kpi) manquantes"


def test_dashboard_has_charts():
    """Conteneurs de graphiques ECharts presents (crees dynamiquement via cc())."""
    assert "echarts" in SRC.lower()
    assert "cc(" in SRC, "Fonction cc() pour creer les charts manquante"


def test_dashboard_has_sidebar():
    """Sidebar (classe .side) avec logo IcyCache."""
    assert "IcyCache" in SRC, "Logo IcyCache manquant"
    assert ".side" in SRC, "Sidebar (.side) manquante"


def test_dashboard_has_light_theme():
    """Theme clair avec variables CSS et gradient de fond."""
    assert "--tx:" in SRC or "--ac:" in SRC, "Variables de couleur (theme) manquantes"
    assert "linear-gradient(135deg" in SRC, "Gradient de fond manquant"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  {fn.__name__}: PASS")
    print(f"=== {len(fns)} tests passed ===")
