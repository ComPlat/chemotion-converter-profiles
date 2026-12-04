"""Small ZIP of all public profiles for the ChemConverterApp standalone build.

`python -m profile_manager build_index` writes docs/atch/server/profiles-public.zip, which the
Pages deployment serves at {site_url}atch/server/profiles-public.zip. chemotion-converter-app
bundles it at build time and downloads it in `update-profiles` (instead of the ~117 MB
codeload archive of the whole repository).

Contract with chemotion-converter-app (change both sides together):
    profiles/<file>.json   every public profile that is valid JSON (flat)
    manifest.json          {"format": 1, "repo": ..., "commit": <40-char sha or null>,
                            "built_at": <ISO 8601 UTC>, "count": <int>,
                            "files": {"<file>.json": "<sha256 hex>"}}
"""
import hashlib
import json
import os
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ZIP_NAME = "profiles-public.zip"
MANIFEST_FORMAT = 1
PROFILES_REPO = "ComPlat/chemotion-converter-profiles"


def _current_commit(repo_root: Path) -> str | None:
    """Commit the profiles come from: GITHUB_SHA in Actions, else local git HEAD, else None."""
    sha = os.getenv("GITHUB_SHA")
    if sha:
        return sha
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True,
                                text=True, timeout=10, check=True)
        return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def build_profiles_zip(profile_paths: list[Path], target_dir: Path, repo_root: Path) -> Path | None:
    """Write target_dir/ZIP_NAME with the given profile files and a manifest.

    Returns the path of the ZIP, or None if it could not be written (never raises, so a
    failure does not break the docs build).
    """
    try:
        files = {}
        paths = sorted(profile_paths, key=lambda p: p.name)
        for path in paths:
            files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = {
            "format": MANIFEST_FORMAT,
            "repo": PROFILES_REPO,
            "commit": _current_commit(repo_root),
            "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "count": len(files),
            "files": files,
        }
        target_dir.mkdir(parents=True, exist_ok=True)
        zip_path = target_dir / ZIP_NAME
        tmp_path = zip_path.with_suffix(".zip.tmp")
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in paths:
                archive.write(path, f"profiles/{path.name}")
            archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        os.replace(tmp_path, zip_path)
        print(f"Wrote {zip_path} ({len(files)} profiles, {zip_path.stat().st_size / 1_000_000:.1f} MB)")
        return zip_path
    except (OSError, zipfile.BadZipFile) as e:
        print(f"Could not write {ZIP_NAME}: {e}")
        return None
