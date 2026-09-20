from pathlib import Path

from fastapi import APIRouter, HTTPException, Response


# Assets are resolved relative to this module, never relative to the process
# working directory, so the application can be imported and served from anywhere.
WEB_ROOT = Path(__file__).resolve().parent
ROOT = WEB_ROOT / "assets"

ASSETS = {
    "index.html": "text/html",
    "style.css": "text/css",
    "app.js": "text/javascript",
    "api.js": "text/javascript",
    "ui.js": "text/javascript",
    "map.js": "text/javascript",
    "investigation.js": "text/javascript",
    "operations.js": "text/javascript",
}


ANALYST_ROOT = WEB_ROOT / "analyst"
ANALYST_ASSETS = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript",
                  "api.js": "text/javascript", "map.js": "text/javascript", "views.js": "text/javascript"}

CATALOG_ROOT = WEB_ROOT / "catalog"
CATALOG_ASSETS = {"index.html": "text/html", "style.css": "text/css", "app.js": "text/javascript"}

# Dashboard sources are stored with a .txt suffix and are always UTF-8. Reading
# them with the platform default encoding corrupts the analyst/catalog pages on
# Windows, so the encoding is pinned here and reused everywhere.
ENCODING = "utf-8"
BUNDLES = (("", ROOT, ASSETS), ("analyst/", ANALYST_ROOT, ANALYST_ASSETS), ("catalog/", CATALOG_ROOT, CATALOG_ASSETS))


def check_assets():
    missing = [prefix + name for prefix, root, declared in BUNDLES for name in declared
               if not (root / (name + ".txt")).is_file()]
    if missing:
        raise RuntimeError("Required dashboard assets are missing: " + ", ".join(missing))
    return {"assets": len(ASSETS), "analyst_assets": len(ANALYST_ASSETS), "catalog_assets": len(CATALOG_ASSETS), "status": "complete"}


def read_asset(root, name):
    """Read one declared asset as UTF-8; callers must validate the name first."""
    return (root / (name + ".txt")).read_text(encoding=ENCODING)


def asset(name):
    if name not in ASSETS:
        raise HTTPException(404, "Asset not found")
    return Response(read_asset(ROOT, name), media_type=ASSETS[name])


router = APIRouter(include_in_schema=False)


@router.get("/")
def index():
    return asset("index.html")


@router.get("/static/{name}")
def static(name: str):
    return asset(name)

@router.get("/analyst")
def analyst_index():
    return Response(read_asset(ANALYST_ROOT, "index.html"), media_type="text/html")


@router.get("/analyst-assets/{name}")
def analyst_asset(name: str):
    if name not in ANALYST_ASSETS or name == "index.html":
        raise HTTPException(404, "Analyst asset not found")
    return Response(read_asset(ANALYST_ROOT, name), media_type=ANALYST_ASSETS[name])


@router.get("/catalog")
def catalog_index():
    return Response(read_asset(CATALOG_ROOT, "index.html"), media_type="text/html")


@router.get("/catalog-assets/{name}")
def catalog_asset(name: str):
    if name not in CATALOG_ASSETS or name == "index.html":
        raise HTTPException(404, "Catalog asset not found")
    return Response(read_asset(CATALOG_ROOT, name), media_type=CATALOG_ASSETS[name])