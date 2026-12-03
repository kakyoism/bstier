#!/usr/bin/env python3
"""Download DeepDraft map art and tierlists into ``temp/deepdraft``.

Run with ``ci/download_deepdraft.sh`` or ``ci\\download_deepdraft.bat``. The first
run creates a separate browser-automation environment in the user's cache.
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from urllib.parse import urljoin
import venv


TIERLIST_URL = 'https://deepdraft.fr/tierlist/'
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[1] / 'temp' / 'deepdraft'
PLAYWRIGHT_REQUIREMENT = 'playwright>=1.50,<2'
MAP_OPTIONS = '#mapSelectContainer .custom-option'
PRIVACY_OVERLAY = '#privacy-popup-overlay'


def runtime_directory():
    """Keep downloaded browser tooling outside the repository."""
    if sys.platform == 'win32':
        cache_root = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    elif sys.platform == 'darwin':
        cache_root = Path.home() / 'Library' / 'Caches'
    else:
        cache_root = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache'))
    return cache_root / 'bstier' / 'deepdraft-downloader'


def runtime_python(runtime_dir):
    if sys.platform == 'win32':
        return runtime_dir / 'venv' / 'Scripts' / 'python.exe'
    return runtime_dir / 'venv' / 'bin' / 'python'


def prepare_runtime(argv):
    """Install Playwright and Chromium once, then run in the isolated venv."""
    runtime_dir = runtime_directory()
    python_path = runtime_python(runtime_dir)
    ready_path = runtime_dir / 'ready'
    if not ready_path.is_file():
        runtime_dir.mkdir(parents=True, exist_ok=True)
        if not python_path.is_file():
            venv.EnvBuilder(with_pip=True).create(runtime_dir / 'venv')
        subprocess.run(
            [str(python_path), '-m', 'pip', 'install', PLAYWRIGHT_REQUIREMENT],
            check=True,
        )
        subprocess.run(
            [str(python_path), '-m', 'playwright', 'install', 'chromium'],
            check=True,
        )
        ready_path.write_text('ready\n', encoding='utf-8')
    completed = subprocess.run(
        [str(python_path), str(Path(__file__).resolve()), '--runtime-ready', *argv],
        check=False,
    )
    return completed.returncode


def safe_stem(label):
    """Make a stable, portable filename from a dropdown label."""
    ascii_label = unicodedata.normalize('NFKD', label).encode(
        'ascii', 'ignore').decode('ascii')
    stem = re.sub(r'[^a-z0-9]+', '-', ascii_label.casefold()).strip('-')
    if not stem:
        raise ValueError(f'Map has no usable filename: {label!r}')
    return stem


def handle_privacy_popup(page):
    """Let the user choose the site's privacy option on the first run."""
    overlay = page.locator(PRIVACY_OVERLAY)
    if not overlay.is_visible():
        return
    print('Choose a privacy option in the browser window to continue.')
    overlay.wait_for(state='hidden', timeout=180000)


def available_maps(page):
    """Read every selectable map in the page's own dropdown order."""
    options = page.locator(MAP_OPTIONS)
    # The site's option elements stay hidden until the dropdown is opened.
    options.first.wait_for(state='attached', timeout=30000)
    choices = options.evaluate_all(
        '(elements) => elements.map((element, index) => '
        '({index, label: element.dataset.value || ""}))')
    return [(item['index'], item['label']) for item in choices
            if item['label']]


def select_map(page, index, label):
    page.locator('#mapSelectContainer .custom-select-trigger').click()
    page.locator(MAP_OPTIONS).nth(index).click()
    page.wait_for_function(
        '(name) => document.getElementById("mapNameDisplay").textContent.trim() === name',
        arg=label, timeout=10000)


def save_map_image(page, output_path):
    image = page.locator('#mapImage')
    image.wait_for(state='visible', timeout=10000)
    image.evaluate(
        '(element) => element.decode()', timeout=30000)
    source = urljoin(page.url, image.get_attribute('src'))
    suffix = Path(source.split('?', 1)[0]).suffix.lower() or '.png'
    destination = output_path.with_suffix(suffix)
    if destination.exists():
        raise FileExistsError(f'Download already exists: {destination}')
    response = page.context.request.get(source, timeout=30000)
    if not response.ok or not response.headers.get('content-type', '').startswith('image/'):
        raise RuntimeError(f'DeepDraft map image failed to load: {source}')
    destination.write_bytes(response.body())
    if destination.stat().st_size == 0:
        destination.unlink()
        raise RuntimeError(f'DeepDraft returned an empty file: {destination}')
    return destination


def save_download(page, control, output_path):
    with page.expect_download(timeout=30000) as download_event:
        control.click()
    download = download_event.value
    suffix = Path(download.suggested_filename).suffix.lower() or '.png'
    destination = output_path.with_suffix(suffix)
    download.save_as(destination)
    if destination.stat().st_size == 0:
        destination.unlink()
        raise RuntimeError(f'DeepDraft returned an empty file: {destination}')
    return destination


def download_all(output_dir, limit=None, headless=True):
    from playwright.sync_api import sync_playwright

    output_dir.mkdir(parents=True, exist_ok=True)
    failures = []
    with sync_playwright() as playwright:
        state_path = runtime_directory() / 'browser-state.json'
        # First run is visible so the user can make the site's privacy choice.
        browser = playwright.chromium.launch(
            headless=headless and state_path.is_file())
        options = {'accept_downloads': True}
        if state_path.is_file():
            options['storage_state'] = str(state_path)
        context = browser.new_context(**options)
        page = context.new_page()
        page.goto(TIERLIST_URL, wait_until='domcontentloaded', timeout=60000)
        maps = available_maps(page)
        handle_privacy_popup(page)
        state_path.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(state_path))
        if not maps:
            raise RuntimeError('DeepDraft map dropdown contains no maps')
        if limit is not None:
            maps = maps[:limit]
        print(f'Found {len(maps)} map selections')
        for index, label in maps:
            try:
                select_map(page, index, label)
                stem = safe_stem(label)
            except Exception as error:
                failures.append((label, error))
                print(f'{label}: {error}', file=sys.stderr)
                continue
            try:
                map_dir = output_dir / 'map'
                map_dir.mkdir(exist_ok=True)
                map_path = save_map_image(page, map_dir / stem)
                print(f'{label}: {map_path}')
            except Exception as error:
                failures.append((label, error))
                print(f'{label} map: {error}', file=sys.stderr)
            try:
                tierlist_path = save_download(
                    page, page.locator('#exportBtn'),
                    output_dir / f'{stem}-tierlist')
                print(f'{label}: {tierlist_path}')
            except Exception as error:
                failures.append((label, error))
                print(f'{label} tierlist: {error}', file=sys.stderr)
        browser.close()
    return failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT_DIR,
                        help='Download destination (default: bstier/temp/deepdraft)')
    parser.add_argument('--limit', type=int, help='Process only the first N maps')
    parser.add_argument('--show-browser', action='store_true',
                        help='Show Chromium while downloading')
    parser.add_argument('--runtime-ready', action='store_true',
                        help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    if not args.runtime_ready:
        return prepare_runtime(sys.argv[1:] if argv is None else argv)
    try:
        failures = download_all(args.output.expanduser(), args.limit,
                                not args.show_browser)
    except Exception as error:
        print(f'Error: {error}', file=sys.stderr)
        return 1
    print(f'Finished with {len(failures)} failed map selections')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
