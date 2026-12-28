import os
from pathlib import Path

from impact.api import create_app
from impact.runtime_notify import partner_webhooks


database_url = (
    os.environ.get("API_IMPACT_DATABASE_URL")
    or os.environ.get("DATABASE_URL")
    or os.environ.get("POSTGRES_URL")
)
if os.environ.get("VERCEL") == "1" and not database_url:
    raise RuntimeError("Configure a persistent PostgreSQL database before serving this app on Vercel.")

bundled_binary = Path(__file__).resolve().parent / "bin" / "oasdiff"
app = create_app(
    database_url=database_url,
    partner_destinations=partner_webhooks(os.environ.get('SPECFERRY_NOTICE_ROUTES', '[]')),
    oasdiff_path=str(bundled_binary) if bundled_binary.is_file() else None,
)
