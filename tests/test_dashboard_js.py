import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js to parse the page's script")
def test_dashboard_script_parses(tmp_path):
    """A single typo in the page's script breaks every button, so check it parses."""
    s = (Path(__file__).resolve().parent.parent / "tradingbot" / "dashboard.html").read_text(encoding="utf-8")
    i = s.index("<script>")
    js = s[i + 8:s.index("</script>", i)]
    f = tmp_path / "page.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[:800]
