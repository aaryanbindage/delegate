"""Packs a project directory into a tarball and safely syncs it into a workspace."""
import fnmatch
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath

DEFAULT_EXCLUDES = [
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    "target", "dist", "build", ".next", ".DS_Store", ".gradle", ".idea", ".tox", "*.pyc",
]


def _ignore_patterns(root):
    pats = []
    f = Path(root) / ".delegateignore"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                pats.append(line.rstrip("/"))
    return pats


def _ignored(rel, patterns):
    parts = PurePosixPath(rel).parts
    for p in patterns:
        if fnmatch.fnmatch(rel, p) or any(fnmatch.fnmatch(part, p) for part in parts):
            return True
    return False


def collect_files(root):
    """Files to ship: git's view (tracked + untracked-not-ignored) if a repo, else a filtered walk."""
    root = Path(root).resolve()
    extra = _ignore_patterns(root)
    files = None
    if (root / ".git").exists() and shutil.which("git"):
        try:
            out = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
                capture_output=True, check=True,
            ).stdout.decode()
            files = [f for f in out.split("\0") if f]
        except subprocess.CalledProcessError:
            files = None
    if files is None:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            reld = Path(dirpath).relative_to(root).as_posix()
            dirnames[:] = [d for d in dirnames
                           if not _ignored(d if reld == "." else f"{reld}/{d}", DEFAULT_EXCLUDES)]
            for fn in filenames:
                rel = fn if reld == "." else f"{reld}/{fn}"
                if not _ignored(rel, DEFAULT_EXCLUDES):
                    files.append(rel)
    out = []
    for rel in files:
        p = root / rel
        if p.is_file() and not p.is_symlink() and not _ignored(rel, extra):
            out.append(rel)
    return sorted(set(out))


def make_bundle(root, dest):
    files = collect_files(root)
    root = Path(root).resolve()
    with tarfile.open(dest, "w:gz", compresslevel=6) as tf:
        for rel in files:
            tf.add(root / rel, arcname=rel, recursive=False)
    return files


def _safe_rel(name):
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or not p.parts or "\\" in name:
        return None
    return p.as_posix()


def sync_workspace(ws, tar_path, manifest_path):
    """Extract the bundle over a persistent workspace.

    Files shipped last time but missing now are deleted; files the job created
    itself (node_modules, .venv, build caches...) are kept, so installs are reused.
    """
    ws = Path(ws).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(manifest_path)
    old = set(json.loads(manifest_path.read_text())) if manifest_path.exists() else set()
    new = set()
    with tarfile.open(tar_path, "r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            rel = _safe_rel(m.name)
            if rel is None:
                continue
            dest = (ws / rel).resolve()
            if ws not in dest.parents:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink() or dest.is_dir():
                if dest.is_dir() and not dest.is_symlink():
                    shutil.rmtree(dest)
                else:
                    dest.unlink()
            src = tf.extractfile(m)
            with open(dest, "wb") as f:
                shutil.copyfileobj(src, f)
            os.chmod(dest, 0o755 if m.mode & 0o111 else 0o644)
            new.add(rel)
    for rel in old - new:
        p = (ws / rel)
        try:
            if p.resolve().parent == ws or ws in p.resolve().parents:
                if p.is_file() or p.is_symlink():
                    p.unlink()
        except OSError:
            pass
    manifest_path.write_text(json.dumps(sorted(new)))
    return len(new), len(old - new)


def pack_artifacts(ws, patterns, dest):
    ws = Path(ws).resolve()
    count = 0
    with tarfile.open(dest, "w:gz") as tf:
        for pat in patterns:
            for p in ws.glob(pat):
                rp = p.resolve()
                if rp != ws and ws not in rp.parents:
                    continue
                tf.add(p, arcname=p.relative_to(ws).as_posix())
                count += 1
    return count


def unpack_artifacts(tar_path, out_dir):
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    with tarfile.open(tar_path, "r:gz") as tf:
        for m in tf.getmembers():
            rel = _safe_rel(m.name)
            if rel is None:
                continue
            dest = (out / rel).resolve()
            if out not in dest.parents:
                continue
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(dest, "wb") as f:
                    shutil.copyfileobj(tf.extractfile(m), f)
                n += 1
    return n
