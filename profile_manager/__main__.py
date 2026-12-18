import json
import os
import shutil
import sys
from datetime import datetime, timezone
from html import escape
from typing import BinaryIO, cast
from importlib.resources import files
from pathlib import Path

import pyprojroot
from converter_app.profile_migration.utils.registration import Migrations
from converter_app.validation import validate_profile

from mdutils.mdutils import MdUtils # https://github.com/didix21/mdutils

from profile_manager import get_chmo
from profile_manager import standalone_release
from profile_manager import profiles_bundle
from profile_manager.parse_ast import read_metadata_from_readercode
# Cache + rendering helpers only; they do not import the optional `ollama` package.
from llm_tools.code_translator import bullets_to_html, load_translations, save_translations

program_name = "Chemotion Converter"
# Public URL of the GitHub Pages deployment (canonical URL, sitemap, Open Graph, llms.txt).
site_url = "https://complat.github.io/chemotion-converter-profiles/"
partials_dir: Path = Path(__file__).parent.joinpath("partials")
profiles_dict = {}
# Profile id -> file name in docs/atch/server/profiles/ (the id need not match the file name).
profile_files = {}
readers_dict = {}

should_translate_code = False
overwrite_translation = False
code_explainer_json_path: Path = Path(__file__).parent.parent.joinpath("code_explainer.json")

def clean_value(val):
    # Convert to string and replace line breaks with space
    return str(val).replace("\n", "<br>").replace("\r", " ").strip()

def get_identifiers(json_file):
    identifiers = json_file.get("identifiers", [])

    required_identifiers = []
    for entry in identifiers:
        if entry.get("optional", True):
            continue

        key = entry.get("key")
        if key is None and entry.get("type") == "tableHeader":
            key = f"tableHeader (line{entry.get('lineNumber')})"

        if key is None or entry.get("value") is None:
            continue

        required_identifiers.append((key, entry.get("value")))

    return required_identifiers


def build_index():
    profile_entry = {}
    reader_entry = {}

    profile_dir = Path(__file__).parent.parent.joinpath('profiles/public')
    base_path = pyprojroot.find_root(pyprojroot.has_dir("build"))
    docs_profile_dir = Path(base_path, "docs", "atch", "server", "profiles")
    docs_reader_dir = Path(base_path, "docs", "atch", "server", "readers")
    os.makedirs(docs_profile_dir, exist_ok=True)
    os.makedirs(docs_reader_dir, exist_ok=True)

    reader_dir = files("converter_app") / "readers"
    # Public profiles that parsed as JSON; packed into profiles-public.zip for the standalone app.
    bundled_profiles: list[Path] = []

    for reader in sorted(reader_dir.iterdir(), key=lambda r: r.name):
        if reader.is_file() and reader.name.endswith(".py") and not reader.name.endswith("__.py"):
            try:
                my_ast = read_metadata_from_readercode(reader)

                # works for Path and Traversable
                reader_name = reader.name.rsplit(".", 1)[0]
                reader_target = docs_reader_dir / reader.name
                if isinstance(reader, Path):
                    shutil.copy2(reader, reader_target)
                else:
                    with reader.open("rb") as source, open(reader_target, "wb") as dest:
                        # noinspection PyTypeChecker
                        shutil.copyfileobj(
                            cast(BinaryIO, source), cast(BinaryIO, dest)
                        )

                check_fkt_block = my_ast[3].strip() if my_ast[3] else ""

                reader_entry = {
                    "class name": my_ast[0],
                    "identifier": my_ast[1],
                    "priority": my_ast[2],
                    "check": check_fkt_block,
                }

                readers_dict[reader.name] = reader_entry

            except Exception as e:
                print(f"Skipping {reader.name}: {e}")
                continue

    check_translation = update_code_explainer_json(overwrite_translation) # if should_translate_code else load from disk or return empty dict

    # Attach explanation (dict: { "<reader filename>": <explanation> }) to readers_dict entries, if available
    # bullets_to_html escapes the raw LLM text and turns `backticks` into <code> for the grid cell.
    for reader_filename, entry in readers_dict.items():
        rendered = bullets_to_html(check_translation.get(reader_filename, ""))
        if rendered:
            entry["check explanation"] = rendered
        else:
            entry["check explanation"] = "No explanation or no valid check Function available."


    table_header = ["file name (click to download from this GitHub.io mirror)"]
    if reader_entry:
        table_header += list(reader_entry.keys())

    readers_row_data, readers_column_defs = readers_dict_to_grid_config()
    readers_table = dict_to_ag_grid_html(readers_row_data, readers_column_defs,  "readers")

    for profile in profile_dir.glob("*.json"):
        with open(profile, "r") as file:
            try:
                json_profile = json.loads(file.read())
            except json.JSONDecodeError:
                print(f"Skipping {profile}: invalid JSON")
                continue
        ''' to be done later, validation is needed or all versions to avoid faulty jsons
        try:
            validate_profile(json_profile)
        except:
            pass # continue
        '''

        # Extract relevant fields
        # Fall back to the file name so profiles without an id do not collide under the key None.
        profile_id = json_profile.get("id") or profile.stem

        ols, _ = get_chmo.find_chmo_id(json_profile)
        try:
            ontology = get_chmo.fetch_chmo_entity(ols) if ols else {}
        except Exception as e :
            print(f"Error fetching ontology for {profile_id}: {e}, setting ontology to empty dict")
            ontology = {}

        data = json_profile["data"][0] if isinstance(json_profile["data"], list) else json_profile["data"]
        title = f"{json_profile.get("title")} (v{json_profile.get('profile_version')})" if json_profile.get('profile_version') else json_profile.get("title")

        profile_entry = {
            "reader": data["metadata"].get("reader"),
            "extension": data["metadata"].get("extension"),
            "title": title,
            "description": json_profile.get("description"),
            "devices": json_profile.get("devices"),
            "software": json_profile.get("software"),
            "identifiers": get_identifiers(json_profile),
            "ontology": (str(ols) if ols else "n.d.") + ": " + ( str(ontology.get("label") if ols else "") )
        }

        # Copy profile JSON to docs and link to the local docs path
        shutil.copy2(profile, docs_profile_dir / profile.name)
        bundled_profiles.append(profile)
        profiles_dict[profile_id] = profile_entry
        profile_files[profile_id] = profile.name

    profiles_bundle.build_profiles_zip(bundled_profiles, docs_profile_dir.parent, Path(base_path))

    profiles_row_data, profiles_column_defs = profiles_dict_to_grid_config()
    profiles_table = dict_to_ag_grid_html(profiles_row_data, profiles_column_defs, "profiles")

    # Standalone binaries from GitHub Releases upstream; None falls back to "coming soon".
    releases = standalone_release.fetch_releases()

    template_path = Path(__file__).parent.joinpath("index_template.html")
    fill_data_into_html(
        template_path,
        readers_table,
        profiles_table,
        readers_static_list=readers_static_list_html(),
        profiles_static_list=profiles_static_list_html(),
        releases=releases,
    )
    build_html_links_page(base_path)
    build_discovery_files(base_path, releases=releases)


def readers_dict_to_grid_config():
    row_data = [
        {"file name": k, **v}
        for k, v in readers_dict.items()
    ]

    header_tooltips = {
        "priority": "Priority of the reader if two or more reader checks would fit for the same file. Lower values are prioritized over higher ones.",
        "identifier": "Unique identifier string of the reader.",
        "class name": "Name of the reader class in python code.",
        "check": "Python code block that checks whether a given file is supported by the reader.",
        "check explanation": "AI supported explanation of the reader's check function.",
    }

    special_column_defs = {
        "file name": {"field": "file name", "pinned": "left",  "cellRenderer": "linkRenderer"},
        "check": {"cellRenderer": "codeCellRenderer", "flex": 2},
        "check explanation": {"cellRenderer": "pulletPointCellRenderer", "flex": 2},
    }

    column_defs = [
        special_column_defs["file name"],
        *[{
            "field": key,
            **special_column_defs.get(key, {}),
            **({
                "headerComponent": "HeaderWithInfo",
                "headerComponentParams": {"infoText": header_tooltips[key]}
            } if key in header_tooltips else {})
        } for key in next(iter(readers_dict.values()))],
    ]
    return row_data, column_defs

def profiles_dict_to_grid_config():
    row_data = [
        # "file" is not a column; linkRenderer in docs/assets/app.js uses it as download target.
        {"id": k, "file": profile_files.get(k, f"{k}.json"), **v}
        for k, v in profiles_dict.items()
    ]

    header_tooltips = {
        "id": "Unique hexadecimal identifier string of the profile.",
        "reader": "Name of the reader class that is used to convert the file.",
        "extension": "File extension that is supported by the profile.",
        "title": "Given title of the profile by the creator.",
        "description": "Description of the profile given by the creator.",
        "devices": "List of devices that are supported by the profile.",
        "software": "List of software that produces the data that is converted by the profile.",
        "identifiers": "List of identifiers that are required in the given file to identify the right profile.",
        "ontology": "Ontology term that is used to describe the Metadata used for extraction and assigment in this profile, if the profile is based on a ChMO ontology and already used in an ELN.",
    }

    special_column_defs = {
        "id": {"field": "id", "pinned": "left", "cellRenderer": "linkRenderer"},
        "identifiers": {"valueFormatter": "value && value.map(v => `${v[0]}: ${v[1]}`).join(', ')"},
        "software": {"valueFormatter": "value && value.join(', ')"},
        "devices": {"valueFormatter": "value && value.join(', ')"},
    }
    column_defs = [
        {
            **special_column_defs["id"],
            **({
                "headerComponent": "HeaderWithInfo",
                "headerComponentParams": {"infoText": header_tooltips["id"]}
            } if "id" in header_tooltips else {})
        },
        *[{
            "field": key,
            **special_column_defs.get(key, {}),
            **({
                "headerComponent": "HeaderWithInfo",
                "headerComponentParams": {"infoText": header_tooltips[key]}
            } if key in header_tooltips else {})
        } for key in next(iter(profiles_dict.values()))],
    ]
    return row_data, column_defs


def _json_for_script_tag(data) -> str:
    """Serialize to JSON that is safe inside <script type="application/json">.

    json.dumps does not escape "<", so a value containing "</script>" or "<!--" (e.g. in reader
    source code) could end the script element early or switch the HTML parser into the "script
    data double escaped" state. Escaping every "<" as "\\u003c" covers all cases and is still
    valid JSON.
    """
    return json.dumps(data).replace("<", "\\u003c")


def dict_to_ag_grid_html(row_data, column_defs, dict_type):
    grid_id = f"""{dict_type}Grid"""

    # Height is set via the .data-grid class in docs/global.css.
    return f"""<div id="{grid_id}" class="ag-theme-alpine data-grid" data-dict-type="{dict_type}" role="region" aria-label="Interactive table of all {dict_type}"></div>
        <script type="application/json" id="{grid_id}-column-defs">{_json_for_script_tag(column_defs)}</script>
        <script type="application/json" id="{grid_id}-row-data">{_json_for_script_tag(row_data)}</script>
        """


def readers_static_list_html() -> str:
    """Plain HTML list of all readers.

    Fallback for visitors without JavaScript, for screen readers and for search engine / AI
    crawlers, which usually do not execute the AG Grid script and would otherwise see no data.
    """
    items = []
    for file_name, entry in sorted(readers_dict.items()):
        href = f"atch/server/readers/{file_name}"
        details = ", ".join(
            str(part) for part in (entry.get("class name"), entry.get("identifier")) if part
        )
        items.append(
            f'              <li><a href="{escape(href)}" download>{escape(file_name)}</a>'
            + (f" – {escape(details)}" if details else "")
            + "</li>"
        )
    return '            <ul>\n' + "\n".join(items) + '\n            </ul>'


def profiles_static_list_html() -> str:
    """Plain HTML list of all profiles (see readers_static_list_html for the rationale)."""
    items = []
    for profile_id, entry in sorted(profiles_dict.items(), key=lambda kv: str(kv[1].get("title") or "").lower()):
        href = f"atch/server/profiles/{profile_files.get(profile_id, f'{profile_id}.json')}"
        title = entry.get("title") or profile_id
        details = [
            f"extension {entry['extension']}" if entry.get("extension") else "",
            ", ".join(map(str, entry.get("devices") or [])),
            ", ".join(map(str, entry.get("software") or [])),
        ]
        details = " · ".join(d for d in details if d)
        items.append(
            f'              <li><a href="{escape(href)}" download>{escape(str(title))}</a>'
            + (f" – {escape(details)}" if details else "")
            + "</li>"
        )
    return '            <ul>\n' + "\n".join(items) + '\n            </ul>'


def _build_date() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def render_partial(name: str, home: str) -> str:
    """Load a shared layout partial (header/footer) from profile_manager/partials/.

    `home` is the link target of the start page: "" on index.html itself (pure in-page anchors),
    "index.html" on every other page.
    """
    with open(partials_dir / name, "r", encoding="utf-8") as file:
        html = file.read()
    return html.replace("{{ HOME }}", home).replace("{{ BUILD_DATE }}", _build_date())


def fill_data_into_html(html_file: Path, readers_table, profiles_table,
                        readers_static_list: str = "", profiles_static_list: str = "",
                        releases: list[dict] | None = None):
    with open(html_file, "r", encoding="utf-8") as file:
        html_content = file.read()
    replacements = {
        "{{ SITE_HEADER }}": render_partial("site_header.html", home=""),
        "{{ SITE_FOOTER }}": render_partial("site_footer.html", home=""),
        "{{ PROGRAM_NAME }}": program_name,
        "{{ SITE_URL }}": site_url,
        "{{ BUILD_DATE }}": _build_date(),
        "{{ READER_COUNT }}": str(len(readers_dict)),
        "{{ PROFILE_COUNT }}": str(len(profiles_dict)),
        "{{ READERS_STATIC_LIST }}": readers_static_list,
        "{{ PROFILES_STATIC_LIST }}": profiles_static_list,
        "{{ STANDALONE_STATUS }}": standalone_release.standalone_status_html(releases),
        "{{ STANDALONE_CARD }}": standalone_release.standalone_card_html(releases),
        "{{ STANDALONE_DIALOG }}": standalone_release.standalone_dialog_html(releases),
        # Tables last: their JSON payload must not be scanned for placeholders.
        "{{ READERS_TABLE }}": readers_table,
        "{{ PROFILES_TABLE }}": profiles_table,
    }
    for placeholder, value in replacements.items():
        html_content = html_content.replace(placeholder, value)
    base_path = pyprojroot.find_root(pyprojroot.has_dir("build"))
    os.makedirs(os.path.join(base_path, "docs"), exist_ok=True)
    index_path = Path(base_path, "docs", "index.html")
    with open(index_path, "w", encoding="utf-8") as file:
        file.write(html_content)


def build_discovery_files(base_path: Path, releases: list[dict] | None = None):
    """Write sitemap.xml, robots.txt and llms.txt into docs/ for search engines and AI crawlers.

    Note: crawlers only honour robots.txt at the root of a host. On the GitHub Pages project
    URL (/chemotion-converter-profiles/) it is informational; it becomes effective with a
    custom domain. The sitemap can be submitted manually (e.g. Google Search Console).
    """
    docs_dir = Path(base_path, "docs")
    build_date = _build_date()

    pages = []
    for page in sorted(docs_dir.glob("*.html")):
        if page.name == "index.html":
            loc, lastmod, priority = site_url, build_date, "1.0"
        else:
            # No lastmod for static pages: in CI every file mtime is the checkout time.
            loc, lastmod = site_url + page.name, None
            priority = "0.3" if page.name in {"all-pages.html", "impressum-en.html", "privacy-en.html",
                                              "accessibility-en.html"} else "0.6"
        pages.append(
            f"  <url>\n    <loc>{escape(loc)}</loc>\n"
            + (f"    <lastmod>{lastmod}</lastmod>\n" if lastmod else "")
            + f"    <priority>{priority}</priority>\n  </url>"
        )
    sitemap = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(pages)
        + "\n</urlset>\n"
    )
    (docs_dir / "sitemap.xml").write_text(sitemap, encoding="utf-8")

    robots = (
        "# Everything on this site may be indexed by search engines and AI crawlers.\n"
        "User-agent: *\n"
        "Allow: /\n\n"
        f"Sitemap: {site_url}sitemap.xml\n"
    )
    (docs_dir / "robots.txt").write_text(robots, encoding="utf-8")

    def one_line(value) -> str:
        return " ".join(str(value).split())

    reader_lines = []
    for file_name, entry in sorted(readers_dict.items()):
        line = f"- [{file_name}]({site_url}atch/server/readers/{file_name}): reader class `{entry.get('class name')}`"
        if entry.get("identifier"):
            line += f", identifier `{entry.get('identifier')}`"
        if entry.get("priority") is not None:
            line += f", priority {entry.get('priority')}"
        reader_lines.append(line)

    profile_lines = []
    for profile_id, entry in sorted(profiles_dict.items(), key=lambda kv: str(kv[1].get("title") or "").lower()):
        line = f"- [{one_line(entry.get('title') or profile_id)}]({site_url}atch/server/profiles/{profile_files.get(profile_id, f'{profile_id}.json')})"
        facts = []
        if entry.get("reader"):
            facts.append(f"reader {entry['reader']}")
        if entry.get("extension"):
            facts.append(f"extension {entry['extension']}")
        if entry.get("devices"):
            facts.append("devices " + ", ".join(map(str, entry["devices"])))
        if entry.get("software"):
            facts.append("software " + ", ".join(map(str, entry["software"])))
        if entry.get("ontology") and not str(entry["ontology"]).startswith("n.d."):
            facts.append(f"ontology {entry['ontology']}")
        if facts:
            line += ": " + one_line("; ".join(facts))
        profile_lines.append(line)

    standalone_lines = standalone_release.standalone_llms_lines(releases)
    standalone_block = f"\n\n## Standalone downloads\n\n{standalone_lines}" if standalone_lines else ""

    llms = f"""# {program_name} – Readers & Profiles Index

> {program_name} (also: ChemConverter, chemotion-converter-app) is an open-source (AGPL-3.0) Python
> service that converts raw analytical instrument files into standardised formats: JCAMP-DX, BagIt
> ZIP containers, RDF/Turtle and metadata JSON. It runs integrated in the Chemotion ELN (automatic
> conversion on upload) or standalone as REST server (Flask/gunicorn), desktop GUI
> (`python -m converter_app`) and command-line tool (`python -m converter_app convert -i FILE -o jcampzip`).
> Developed by ComPlat at the Karlsruhe Institute of Technology (KIT), funded by the DFG within NFDI4Chem.

Readers are Python classes that parse a file format (`check()` decides if a reader accepts a file, the
lowest `priority` wins). Profiles are JSON rule sets that recognise a file by `identifiers` and map
its tables and metadata to the output, optionally annotated with CHMO ontology terms.
This index was generated on {build_date} and lists {len(readers_dict)} readers and {len(profiles_dict)} public profiles.

## Main pages

- [Interactive index of readers and profiles]({site_url}): searchable tables, downloads
- [Loop documentation]({site_url}loop_docu.html): repeated output tables
- [Operator documentation]({site_url}operator_docu.html): x/y value operations in profiles
- [Combined metadata documentation]({site_url}combined_metadata_docu.html): one output value composed from several metadata entries and free text
- [ChemConverter user guide](https://chemotion.net/docs/services/chemconverter): official Chemotion documentation

## Source code

- [chemotion-converter-app](https://github.com/ComPlat/chemotion-converter-app): backend, readers, CLI (Python >= 3.12)
- [chemotion-converter-client](https://github.com/ComPlat/chemotion-converter-client): React profile editor
- [chemotion-converter-profiles](https://github.com/ComPlat/chemotion-converter-profiles): public profiles and this index
- [chemotion_ELN](https://github.com/ComPlat/chemotion_ELN): Chemotion electronic lab notebook{standalone_block}

## Readers

{chr(10).join(reader_lines)}

## Profiles

{chr(10).join(profile_lines)}
"""
    (docs_dir / "llms.txt").write_text(llms, encoding="utf-8")


def build_html_links_page(base_path: Path):
    docs_dir = Path(base_path, "docs")
    atch_dir = docs_dir / "atch"
    links_page_name = "all-pages.html"

    # Keep these customizable for future filtering needs.
    additional_folder_blacklist = {".git", "__pycache__"}
    extension_blacklist = {".md", ".jpg", ".jpeg", ".gif", ".css", ".js", ".json", ".txt", ".py", ".exe", ".sh", ".xml"}
    folder_blacklist = {"server", *additional_folder_blacklist}

    root_links = []
    atch_links = []

    for page in sorted(docs_dir.iterdir()):
        if not page.is_file():
            continue
        if page.name == links_page_name or page.suffix.lower() in extension_blacklist:
            continue
        root_links.append(page.relative_to(docs_dir).as_posix())

    if atch_dir.exists():
        for page in sorted(atch_dir.rglob("*")):
            if not page.is_file() or page.suffix.lower() in extension_blacklist:
                continue
            rel_to_atch = page.relative_to(atch_dir)
            if any(part in folder_blacklist for part in rel_to_atch.parts[:-1]):
                continue
            atch_links.append(page.relative_to(docs_dir).as_posix())

    def render_links(paths):
        if not paths:
            return "          <li>No matching files found.</li>"
        return "\n".join(
            f'          <li><a href="{escape(path)}">{escape(path)}</a></li>' for path in paths
        )

    html_content = f"""<!doctype html>
<!-- Generated by profile_manager/__main__.py:build_html_links_page. Do not edit by hand. -->
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>All pages – {program_name}</title>
    <meta name="description" content="List of all pages and attachments published on the {program_name} documentation site." />
    <link rel="canonical" href="{site_url}{links_page_name}" />
    <link rel="icon" href="assets/logo.svg" type="image/svg+xml" />
    <link rel="stylesheet" href="global.css" />
  </head>
  <body>
{render_partial("site_header.html", home="index.html")}
    <main id="main" tabindex="-1">
      <div class="page-head">
        <div class="container">
          <p class="breadcrumb"><a href="index.html">Home</a> / All pages</p>
          <h1>All pages</h1>
          <p>Every page and attachment published on this site.</p>
        </div>
      </div>
      <div class="container prose">
        <h2>Pages</h2>
        <ul class="link-list">
{render_links(root_links)}
        </ul>
        <h2>Attachments (docs/atch, without docs/atch/server)</h2>
        <ul class="link-list">
{render_links(atch_links)}
        </ul>
      </div>
    </main>
{render_partial("site_footer.html", home="index.html")}
  </body>
</html>
"""

    with open(docs_dir / links_page_name, "w", encoding="utf-8") as file:
        file.write(html_content)

def validate_profiles():
    profile_dir = Path(__file__).parent.parent.joinpath('profiles/public')
    for profile in profile_dir.glob("*.json"):
        with open(profile, "r") as file:
            validate_profile(json.loads(file.read()))


def migrate_profiles():
    profile_dir = Path(__file__).parent.parent.joinpath('profiles')
    Migrations().run_migration(str(profile_dir))

def update_code_explainer_json(overwrite_translation: bool = False):
    """
    Load and incrementally extend a JSON cache of LLM-produced explanations for reader code blocks.

    `code_explainer_json_path` is the persistent cache. It is never rebuilt from scratch:
    entries of readers that are not processed in this run are always carried over.

    Modes:

    1) Translation disabled (`should_translate_code` is False, the default and the CI case)
       - Loads and returns the cache. Missing/corrupted file -> empty dict, never an error.
       - No Ollama server and no `ollama` package required.

    2) Translation enabled (`should_translate_code` is True, via `explain_code_blocks`)
       - Creates a `ReaderFunctionBlockExplainer` for a local Ollama endpoint.
       - Iterates over `readers_dict`, translating the "check" code block of each reader:
           * readers with a missing/empty "check" are skipped,
           * readers already present in the cache are skipped unless `overwrite_translation`,
           * failures (server down, model missing, bad input) are logged and skipped; the
             cached value of that reader survives,
           * after every new translation the cache is written back to disk, so an aborted
             run keeps all work done so far.

    Args:
        overwrite_translation: Retranslate readers that already have a cached explanation.
            Defaults to False, i.e. a normal run only fills the gaps.

    Returns:
        dict: Mapping of reader filename -> explanation (raw bullet text as produced by the LLM).

    Notes:
        - Requires the globals: `should_translate_code`, `readers_dict`, `code_explainer_json_path`.
        - Translation mode requires the optional `ollama` package plus a working local server.
    """

    translation = load_translations(code_explainer_json_path)

    if not should_translate_code:
        print(
            "Skipping code translation and load local file if exists, because should_translate_code is False. "
            "Update is only possible and only runs locally on good hardware with a working Ollama server."
        )
        return translation

    try:
        import llm_tools
        import llm_tools.code_translator

        explainer = llm_tools.code_translator.ReaderFunctionBlockExplainer(
            llm_tools.code_translator.OllamaConfig(
                host="http://localhost:11434",
                model="devstral-small-2:latest", # change this to a smaller model if needed, devstral-small-2 requires 17 GB RAM while qwen3:8B needs ~ 6 GB
                temperature=0.2,
                num_ctx=4096,
            )
        )
    except Exception as e:
        print(f"Skipping code translation: {e}")
        return translation

    if overwrite_translation:
        print("overwrite_translation is True: retranslating every reader, cached values are replaced.")

    translated_count = 0
    for name, reader in readers_dict.items():
        check_code = reader.get("check")
        if not isinstance(check_code, str) or not check_code.strip():
            print(f"Skipping {name}: invalid or missing 'check'")
            continue

        cached = translation.get(name)
        if not overwrite_translation and isinstance(cached, str) and cached.strip():
            print(f"Skipping {name}: already translated (use overwrite to refresh)")
            continue

        print(f"Translating code for {name}")
        try:
            result = explainer.explain_safe(check_code, name)
        except KeyboardInterrupt:
            print(f"Interrupted while translating {name}; keeping {translated_count} new translation(s).")
            break

        if result is None:
            # explain_safe already reported the reason; keep any previously cached value.
            continue

        translation[name] = result
        translated_count += 1
        # Persist after every reader so an aborted run does not lose finished work.
        save_translations(code_explainer_json_path, translation)

    if translated_count:
        save_translations(code_explainer_json_path, translation)
        print(f"Translation cache updated with {translated_count} new entry/entries.")
    else:
        print("No new translations; translation cache left unchanged.")

    return translation



"""Will convert all md files in docs folder to html files, to be added an updated later
def convert_docs_md_to_html():
    docs_dir = Path(__file__).parent.parent.joinpath("docs")
    if not docs_dir.exists():
        return
    for md_file in docs_dir.glob("*.md"):
        with open(md_file, "r") as file:
            md_text = file.read()
        html_body = markdown.markdown(md_text, extensions=["tables", "fenced_code"])
        html_title = md_file.stem.replace("_", " ").title()
        html_text = (
            "<!doctype html>\n"
            "<html lang=\"en\">\n"
            "<head>\n"
            "  <meta charset=\"utf-8\">\n"
            f"  <title>{html_title}</title>\n"
            "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            "  <style>\n"
            "    body { font-family: Arial, sans-serif; margin: 2rem; line-height: 1.6; }\n"
            "    pre { overflow-x: auto; }\n"
            "    code { font-family: \"Courier New\", monospace; }\n"
            "    table { border-collapse: collapse; }\n"
            "    th, td { border: 1px solid #ccc; padding: 0.4rem 0.6rem; }\n"
            "  </style>\n"
            "</head>\n"
            "<body>\n"
            f"{html_body}\n"
            "</body>\n"
            "</html>\n"
        )
        html_path = md_file.with_suffix(".html")
        with open(html_path, "w") as file:
            file.write(html_text)
"""

if __name__ == '__main__':
    sysargs = list(sys.argv)
    # print(sysargs)
    if len(sysargs) >= 3:
        try:
            import ollama
            has_ollama = True
        except ImportError:
            has_ollama = False
        if sys.argv[2] == 'explain_code_blocks' and has_ollama:
            should_translate_code = True
            print("Running explain_code_blocks with translation enabled.")
            # Optional third token: retranslate readers that are already cached.
            if len(sysargs) >= 4:
                if sys.argv[3] in ('overwrite', '--overwrite', 'overwrite_translation'):
                    overwrite_translation = True
                    print("Running with overwrite_translation enabled: cached explanations will be replaced.")
                else:
                    print(f"Ignoring unknown argument {sys.argv[3]!r}; expected 'overwrite' to force retranslation.")
        else:
            print("Invalid argument or ollama package not installed. "
                  "This is only needed for the explain_code_blocks command and only runs locally on good hardware.")
            print(sys.modules.keys())
    if len(sysargs) >= 2:
        if sys.argv[1] == 'build_index':
            print("Building index.html")
            build_index()

    print("EOC reached")
