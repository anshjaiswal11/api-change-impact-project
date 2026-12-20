import argparse
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "README.md": "onboarding/customer-guide.md",
    "onboard_customer.py": "onboard_customer.py",
    ".github/workflows/api-change-impact.yml": ".github/workflows/api-change-impact.yml",
    "integrations/github/pr_impact.py": "integrations/github/pr_impact.py",
    "integrations/github/public-repo/integrations/github/pr_impact.py": (
        "integrations/github/public-repo/integrations/github/pr_impact.py"
    ),
    "collector/pyproject.toml": "onboarding/collector-pyproject.toml",
    "collector/api_impact_collector/__init__.py": "impact/__init__.py",
    "collector/api_impact_collector/collector.py": "impact/collector.py",
    "collector/api_impact_collector/shadow.py": "impact/shadow.py",
    "collector/api_impact_collector/models.py": "impact/models.py",
}


def collector_archive() -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for destination, source in SOURCES.items():
            if destination.startswith("collector/"):
                archive.writestr(destination, (ROOT / source).read_bytes())
        archive.writestr("express/apiImpact.js", (ROOT / "integrations/express/apiImpact.js").read_bytes())
    return output.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the shareable API impact onboarding kit.")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with ZipFile(args.output, "w", ZIP_DEFLATED) as archive:
        for destination, source in SOURCES.items():
            archive.writestr(destination, (ROOT / source).read_bytes().replace(b"\r\n", b"\n"))


if __name__ == "__main__":
    main()
