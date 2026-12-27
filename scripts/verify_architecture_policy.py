"""Run mandatory JavaScript syntax and prohibited global declaration checks."""
import re
import subprocess
import tempfile
from pathlib import Path

def main():
    html=Path(__file__).resolve().parents[1]/"jarvis"/"ui.html"
    scripts=re.findall(r"<script>(.*?)</script>",html.read_text(encoding="utf-8"),re.S)
    if not scripts:
        raise RuntimeError("Missing HUD script")
    body="\n".join(scripts)
    if re.search(r"\b(?:var|let|const|function|class)\s+(?:confirm|alert|open)\b",body):
        raise RuntimeError("Forbidden browser global name declared")
    with tempfile.TemporaryDirectory() as root:
        target=Path(root)/"hud.js"
        target.write_text(body,encoding="utf-8")
        subprocess.run(["node","--check",str(target)],check=True)

if __name__=="__main__":
    main()
