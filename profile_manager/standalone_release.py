"""Download section for the pre-built ChemConverterApp standalone binaries.

The binaries are built and attached to GitHub Releases of chemotion-converter-app (they are
100+ MB, too large for this repository or GitHub Pages). At build time of the docs, this module
asks the GitHub API for the published releases and renders plain HTML for the index page:
a compact card plus a modal <dialog> with one pre-rendered panel per release and a version
<select>; docs/assets/app.js only toggles which panel is visible (and opens the dialog in
browsers without invoker commands). Without JavaScript the default (latest stable) panel stays
visible.

Besides regular releases, upstream publishes a rolling pre-release with the fixed tag DEV_TAG
whose assets are replaced on every push to the default branch DEV_BRANCH_LABEL of the app repo.

Privacy: the API request happens only here, at build time. The published page contains plain
links to github.com, so visitors' browsers make no third-party request until they click one.

Failures never break the build: without reachable releases (or without the expected assets)
the section falls back to "coming soon".

Local preview: set STANDALONE_RELEASES_JSON to a JSON file shaped like the GitHub API response
of GET /repos/{owner}/{repo}/releases to render the section from that file instead of the API.
"""
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html import escape
from urllib.parse import quote

import requests

RELEASE_REPO = "ComPlat/chemotion-converter-app"
RELEASES_PAGE = f"https://github.com/{RELEASE_REPO}/releases"
RELEASES_API = f"https://api.github.com/repos/{RELEASE_REPO}/releases"
# Rolling pre-release of the default branch, rebuilt upstream on every push.
DEV_TAG = "dev-build"
# Branch the dev build is published from (chemotion-converter-app dev-build.yml).
DEV_BRANCH_LABEL = "master"
# Number of regular releases offered in the dropdown (newest first).
MAX_RELEASES = 10

# Set to True once the Windows binary is code-signed; hides the SmartScreen hint.
WINDOWS_SIGNED = False


@dataclass(frozen=True)
class Platform:
    key: str
    label: str
    asset_name: str  # must match the asset names uploaded by the release workflows upstream


PLATFORMS = (
    Platform("windows", "Windows (x64)", "ChemConverterApp-windows-x64.exe"),
    Platform("linux", "Linux (x86_64)", "ChemConverterApp-linux-x86_64"),
)
CHECKSUM_ASSET = "SHA256SUMS"
# License files attached to every release (same names in dev-build.yml and release.yml upstream).
LICENSE_ASSETS = (("LICENSE.txt", "License (AGPL-3.0)"), ("THIRD_PARTY_NOTICES.txt", "Third-party licenses"))


@dataclass
class ReleaseEntry:
    tag: str
    date: str  # display only (YYYY-MM-DD)
    published: datetime  # full timestamp, used for sorting
    is_dev: bool
    prerelease: bool
    html_url: str
    commit: str = ""  # full 40-char SHA if known
    downloads: dict[str, dict] = field(default_factory=dict)
    license_files: dict[str, str] = field(default_factory=dict)  # asset name -> download URL

    @property
    def short_commit(self) -> str:
        return self.commit[:7]

    @property
    def source_url(self) -> str:
        """Exact source of this build (AGPL-3.0: corresponding source must be available).

        The dev build links the moving ``dev-build`` tag, not the commit seen at site build
        time: upstream replaces the dev assets and moves the tag on every push to master,
        while this site rebuilds only daily, so a commit link could lag behind the binaries.
        """
        ref = DEV_TAG if self.is_dev else self.tag
        return f"https://github.com/{RELEASE_REPO}/tree/{quote(ref, safe='/')}"

    @property
    def option_label(self) -> str:
        if self.is_dev:
            return f"Development build ({DEV_BRANCH_LABEL})" + (f" – {self.date}" if self.date else "")
        label = self.tag + (f" – {self.date}" if self.date else "")
        return label + (" (pre-release)" if self.prerelease else "")


def fetch_releases(timeout: float = 15.0) -> list[dict] | None:
    """Return the GitHub API release list of RELEASE_REPO, or None on any error.

    Uses GITHUB_TOKEN from the environment if present (GitHub Actions) to avoid the low
    anonymous rate limit; works without it locally.
    """
    fixture = os.getenv("STANDALONE_RELEASES_JSON")
    if fixture:
        try:
            with open(fixture, "r", encoding="utf-8") as file:
                print(f"Using standalone release data from {fixture} (STANDALONE_RELEASES_JSON).")
                return json.load(file)
        except (OSError, ValueError) as e:
            print(f"Could not read STANDALONE_RELEASES_JSON={fixture}: {e}")
            return None

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "chemotion-converter-profiles-docs-build",
    }
    token = os.getenv("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.get(RELEASES_API, headers=headers, params={"per_page": 50}, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, list) else None
    except (requests.RequestException, ValueError) as e:
        print(f"Could not fetch releases of {RELEASE_REPO}: {e}")
        return None


def _format_size(size_bytes) -> str:
    try:
        return f"{int(size_bytes) / 1_000_000:.0f} MB"
    except (TypeError, ValueError):
        return ""


def _parse_timestamp(iso_timestamp) -> datetime:
    """Parse a GitHub API timestamp; unknown values sort as oldest."""
    try:
        return datetime.fromisoformat(str(iso_timestamp).replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _format_date(iso_timestamp) -> str:
    parsed = _parse_timestamp(iso_timestamp)
    return "" if parsed.year == 1 else parsed.date().isoformat()


def _release_entry(release: dict) -> ReleaseEntry | None:
    """Convert one API release into a ReleaseEntry; None if it has none of the expected assets."""
    assets = {a.get("name"): a for a in release.get("assets") or []}
    downloads = {}
    for platform in PLATFORMS:
        asset = assets.get(platform.asset_name)
        if not asset or not asset.get("browser_download_url"):
            continue
        digest = str(asset.get("digest") or "")
        downloads[platform.key] = {
            # Versioned URL on purpose: it always matches the version and checksum shown.
            "url": asset["browser_download_url"],
            "size": _format_size(asset.get("size")),
            "sha256": digest.removeprefix("sha256:") if digest.startswith("sha256:") else "",
            "updated_at": asset.get("updated_at") or "",
        }
    if not downloads:
        return None

    tag = str(release.get("tag_name") or "")
    is_dev = tag == DEV_TAG
    # The rolling dev release keeps its tag; its assets carry the date of the latest build.
    timestamp = max((d["updated_at"] for d in downloads.values()), default="") if is_dev else ""
    commitish = str(release.get("target_commitish") or "")
    return ReleaseEntry(
        tag=tag,
        date=_format_date(timestamp or release.get("published_at")),
        published=_parse_timestamp(release.get("published_at")),
        is_dev=is_dev,
        prerelease=bool(release.get("prerelease")),
        html_url=str(release.get("html_url") or RELEASES_PAGE),
        commit=commitish if re.fullmatch(r"[0-9a-f]{40}", commitish) else "",
        downloads=downloads,
        license_files={name: assets[name]["browser_download_url"] for name, _ in LICENSE_ASSETS
                       if assets.get(name, {}).get("browser_download_url")},
    )


def release_entries(releases: list[dict] | None) -> list[ReleaseEntry]:
    """Regular releases (newest first, at most MAX_RELEASES) followed by the dev build, if any."""
    regular, dev = [], None
    for release in releases or []:
        if release.get("draft"):
            continue
        entry = _release_entry(release)
        if entry is None:
            continue
        if entry.is_dev:
            dev = entry
        else:
            regular.append(entry)
    # Full timestamp: two releases on the same day must still be ordered correctly.
    regular.sort(key=lambda e: e.published, reverse=True)
    return regular[:MAX_RELEASES] + ([dev] if dev else [])


def default_entry(entries: list[ReleaseEntry]) -> ReleaseEntry | None:
    """Latest stable release, else latest pre-release, else the dev build."""
    for predicate in (lambda e: not e.is_dev and not e.prerelease, lambda e: not e.is_dev, lambda e: True):
        for entry in entries:
            if predicate(entry):
                return entry
    return None


def _panel_html(entry: ReleaseEntry, hidden: bool, indent: str) -> str:
    lines = [f'{indent}<div class="download-panel" data-release="{escape(entry.tag)}"' + (" hidden>" if hidden else ">")]
    if entry.is_dev:
        details = " · ".join(x for x in (f"built {entry.date}" if entry.date else "",
                                         f"commit <code>{escape(entry.short_commit)}</code>" if entry.commit else "") if x)
        lines.append(f'{indent}  <p><strong>Development build</strong> of <code>{DEV_BRANCH_LABEL}</code>'
                     + (f" · {details}" if details else "") + "</p>")
        lines.append(f'{indent}  <p class="download-note">Built automatically from the latest commit. Not a release and '
                     "less tested – use it to try new readers and fixes.</p>")
    else:
        lines.append(f'{indent}  <p>Version <a href="{escape(entry.html_url)}"><strong>{escape(entry.tag)}</strong></a>'
                     + (f" · released {entry.date}" if entry.date else "")
                     + (" · pre-release" if entry.prerelease else "") + "</p>")
    lines.append(f'{indent}  <ul class="download-list">')
    for platform in PLATFORMS:
        item = entry.downloads.get(platform.key)
        if not item:
            lines.append(f'{indent}    <li>{escape(platform.label)} <span class="badge badge-muted">not available</span></li>')
            continue
        size = f' <span class="download-size">{escape(item["size"])}</span>' if item["size"] else ""
        # The dev build's assets are replaced on every push, so a digest captured at docs build
        # time can be outdated; its panel links the live SHA256SUMS file instead.
        sha = (f'\n{indent}      <details class="download-hash"><summary>SHA-256</summary>'
               f'<code>{escape(item["sha256"])}</code></details>' if item["sha256"] and not entry.is_dev else "")
        lines.append(f'{indent}    <li><a href="{escape(item["url"])}">{escape(platform.label)}</a>{size}{sha}</li>')
    lines.append(f"{indent}  </ul>")
    if entry.is_dev:
        sums_url = f"{RELEASES_PAGE}/download/{DEV_TAG}/{CHECKSUM_ASSET}"
        lines.append(f'{indent}  <p class="download-note">Checksums of the current build: '
                     f'<a href="{escape(sums_url)}">{CHECKSUM_ASSET}</a></p>')
    # License texts and the exact source of this version (older releases may lack the files).
    legal = [f'<a href="{escape(url)}">{escape(label)}</a>' for name, label in LICENSE_ASSETS
             if (url := entry.license_files.get(name))]
    legal.append(f'<a href="{escape(entry.source_url)}">Source code of this version</a>')
    lines.append(f'{indent}  <p class="download-note download-legal">' + " · ".join(legal) + "</p>")
    lines.append(f"{indent}</div>")
    return "\n".join(lines)


DIALOG_ID = "standalone-dialog"


def _coming_soon_badges() -> str:
    return " · ".join(f'{escape(p.label.split(" ")[0])} <span class="badge badge-muted">coming soon</span>'
                      for p in PLATFORMS)


def standalone_card_html(releases: list[dict] | None) -> str:
    """Compact inner HTML of the "ChemConverterApp standalone" card; details live in the dialog."""
    entries = release_entries(releases)
    default = default_entry(entries)
    indent = "              "
    lines = [f"{indent}<p>Converter GUI and command line in a single file for Windows and Linux – no Python needed.</p>"]
    if not default:
        lines.append(f"{indent}<p>{_coming_soon_badges()}</p>")
        lines.append(f'{indent}<a class="card-link" href="{RELEASES_PAGE}">Releases on GitHub →</a>')
        return "\n".join(lines)

    if default.is_dev:
        summary = f"Development build of <code>{DEV_BRANCH_LABEL}</code>"
    else:
        summary = f"Latest version <strong>{escape(default.tag)}</strong>"
        if len(entries) > 1:
            summary += " · more versions inside"
    lines.append(f'{indent}<p class="card-meta">{summary}</p>')
    # Invoker commands open the modal without JavaScript; app.js adds a fallback for older browsers.
    lines.append(f'{indent}<button type="button" class="card-link card-button" command="show-modal" '
                 f'commandfor="{DIALOG_ID}" aria-haspopup="dialog">Downloads &amp; versions →</button>')
    return "\n".join(lines)


def standalone_dialog_html(releases: list[dict] | None) -> str:
    """Modal <dialog> with version picker, download panels and notes ("" if nothing is published)."""
    entries = release_entries(releases)
    default = default_entry(entries)
    if not default:
        return ""
    indent = "      "
    inner = indent + "    "
    lines = [
        f'{indent}<dialog id="{DIALOG_ID}" class="modal" aria-labelledby="{DIALOG_ID}-title" closedby="any">',
        f'{indent}  <div class="modal-content">',
        f'{indent}    <div class="modal-head">',
        f'{indent}      <h2 id="{DIALOG_ID}-title">ChemConverterApp standalone</h2>',
        f'{indent}      <button type="button" class="modal-close" command="close" commandfor="{DIALOG_ID}" '
        f'aria-label="Close">×</button>',
        f"{indent}    </div>",
        f"{inner}<p>Converter GUI (opens in your browser) and command line in a single file – no Python installation needed.</p>",
    ]

    if len(entries) > 1:
        # Hidden until app.js wires it up: without JavaScript only the default panel is shown.
        regular = [e for e in entries if not e.is_dev]
        dev = [e for e in entries if e.is_dev]
        lines.append(f'{inner}<div class="download-picker" hidden>')
        lines.append(f'{inner}  <label for="standalone-version">Version</label>')
        lines.append(f'{inner}  <select id="standalone-version" aria-controls="standalone-panels">')
        for group_label, group in (("Releases", regular), ("Development", dev)):
            if not group:
                continue
            lines.append(f'{inner}    <optgroup label="{group_label}">')
            for entry in group:
                label = entry.option_label + (" – latest" if entry is default and not entry.is_dev else "")
                selected = " selected" if entry is default else ""
                lines.append(f'{inner}      <option value="{escape(entry.tag)}"{selected}>{escape(label)}</option>')
            lines.append(f"{inner}    </optgroup>")
        lines.append(f"{inner}  </select>")
        lines.append(f"{inner}</div>")

    lines.append(f'{inner}<div id="standalone-panels" class="download-panels" aria-live="polite">')
    for entry in entries:
        lines.append(_panel_html(entry, hidden=entry is not default, indent=inner + "  "))
    lines.append(f"{inner}</div>")

    if not WINDOWS_SIGNED and any("windows" in e.downloads for e in entries):
        lines.append(f'{inner}<p class="download-note">Windows: the app is not code-signed yet. If SmartScreen warns, '
                     "choose <em>More info → Run anyway</em> after checking the SHA-256 checksum.</p>")
    if any("linux" in e.downloads for e in entries):
        linux_name = escape(next(p.asset_name for p in PLATFORMS if p.key == "linux"))
        lines.append(f'{inner}<p class="download-note">Linux: make the file executable first: '
                     f"<code>chmod +x {linux_name}</code></p>")
    lines.append(f'{inner}<p class="download-note">Works offline: the public profiles are included. '
                 "Profiles, conversion data and the log file are stored in <code>~/.ChemConverter</code>. "
                 "The app only connects to GitHub when you run <code>update-profiles</code>.</p>")
    lines.append(f'{inner}<p><a href="{RELEASES_PAGE}">All releases and release notes on GitHub →</a></p>')
    lines.append(f"{indent}  </div>")
    lines.append(f"{indent}</dialog>")
    return "\n".join(lines)


def standalone_status_html(releases: list[dict] | None) -> str:
    """One sentence for the standalone section that points to the download card."""
    default = default_entry(release_entries(releases))
    if default:
        target = "the development build" if default.is_dev else escape(default.tag)
        return ("No Python at hand? Pre-built standalone apps for Windows and Linux "
                f'are available: <a href="#standalone-app">download {target}</a>.')
    return 'Pre-built standalone apps for Windows and Linux are <span class="badge">coming soon</span>.'


def standalone_llms_lines(releases: list[dict] | None) -> str:
    """Markdown lines for llms.txt: default release and dev build (empty string if none)."""
    entries = release_entries(releases)
    default = default_entry(entries)
    shown = [e for e in entries if e is default or e.is_dev]
    lines = []
    for entry in shown:
        name = f"development build ({DEV_BRANCH_LABEL})" if entry.is_dev else entry.tag
        for platform in PLATFORMS:
            if platform.key in entry.downloads:
                lines.append(f"- [{platform.label}, {name}]({entry.downloads[platform.key]['url']}): "
                             "standalone ChemConverterApp binary")
    return "\n".join(lines)
