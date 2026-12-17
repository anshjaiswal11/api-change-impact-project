"""Exercise the actual sample shipped to the browser against the normal analyzer."""

import base64
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from test_api import client


@pytest.mark.skipif(not shutil.which("node"), reason="Requires Node to load the browser module")
def test_console_example_produces_a_saved_breaking_change(client):
    source = Path(__file__).resolve().parents[1] / "impact" / "console" / "sandbox.js"
    encoded = base64.b64encode(source.read_bytes()).decode()
    result = subprocess.run(
        ["node", "--input-type=module", "-"],
        input=f"""import {{spec}} from 'data:text/javascript;base64,{encoded}';
                  console.log(JSON.stringify({{baseline:spec(false), candidate:spec(true)}}));""",
        capture_output=True, text=True, check=True, timeout=10,
    )
    request = dict(json.loads(result.stdout), field_level=True, environment="sandbox")
    response = client.post("/v2/services/orders/impact-reports", json=request)
    assert response.status_code == 201, response.text
    report = response.json()
    assert report["environment"] == "sandbox"
    change = report["findings"][0]["change"]
    assert change["field_path"] == "/tracking_code" and change["breaking"]
