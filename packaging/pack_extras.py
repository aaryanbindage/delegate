"""Release extras: delegate.mcpb (Claude Desktop extension) and delegate-skill.zip (Agensi). Writes to dist/."""
import json
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"


def mcpb():
    out = DIST / "delegate.mcpb"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(ROOT / "manifest.json", "manifest.json")
        z.write(ROOT / "icon.png", "icon.png")
        z.write(ROOT / "packaging" / "mcpb" / "main.py", "server/main.py")
        for f in sorted((ROOT / "delegate").iterdir()):
            if f.suffix in (".py", ".html"):
                z.write(f, f"server/delegate/{f.name}")
    return out


def skill():
    out = DIST / "delegate-skill.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in (ROOT / "agensi" / "delegate").rglob("*"):
            z.write(f, f"delegate/{f.relative_to(ROOT / 'agensi' / 'delegate')}")
    return out


if __name__ == "__main__":
    DIST.mkdir(exist_ok=True)
    v = json.loads((ROOT / "manifest.json").read_text())["version"]
    __version__ = re.search(r'"(.+)"', (ROOT / "delegate" / "__init__.py").read_text()).group(1)
    assert v == __version__, f"manifest.json version {v} != package {__version__}"
    for p in (mcpb(), skill()):
        print(f"{p}  ({p.stat().st_size // 1024} KB)")
