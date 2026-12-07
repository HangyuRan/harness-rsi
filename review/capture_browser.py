#!/usr/bin/env python3
"""Capture rendered pages, DOM measurements, and browser diagnostics from a case manifest."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re

from playwright.sync_api import Error, expect, sync_playwright

DOM_PROBE = """(nodes, properties) => nodes.slice(0, 10).map(node => {
    const rect = node.getBoundingClientRect();
    const css = getComputedStyle(node);
    return {
        tag: node.tagName.toLowerCase(),
        viewport_rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
        document_origin: {x: rect.x + scrollX, y: rect.y + scrollY},
        css: Object.fromEntries(properties.map(property => [property, css.getPropertyValue(property)])),
        text: (node.innerText ?? node.textContent ?? '').trim().slice(0, 240)
    };
})"""

PAGE_PROBE = """() => ({
    viewport: {width: innerWidth, height: innerHeight},
    document: {width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight},
    horizontal_overflow_px: Math.max(0, document.documentElement.scrollWidth - innerWidth),
    broken_images: (() => {
        const images = Array.from(document.images).filter(img => !img.complete || img.naturalWidth === 0);
        return {count: images.length, sources: images.slice(0, 10).map(img => img.getAttribute('src') || img.currentSrc)};
    })(),
    visible_text_length: (document.body?.innerText ?? '').trim().length,
    scroll: {x: scrollX, y: scrollY},
    fonts: Array.from(document.fonts, face => ({
        family: face.family, weight: face.weight, style: face.style, status: face.status
    }))
})"""

DEFAULT_CSS = ['display', 'position', 'font-family', 'font-size', 'font-weight',
               'line-height', 'letter-spacing', 'color', 'background-color']


def read_manifest(path):
    manifest = json.loads(path.read_text())
    cases = manifest['cases']
    if not isinstance(cases, list) or not cases:
        raise ValueError('The manifest must include a nonempty cases array.')
    if not isinstance(manifest.get('timeout_ms', 8000), int) or manifest.get('timeout_ms', 8000) < 1:
        raise ValueError('timeout_ms must be a positive integer.')
    names = set()
    for case in cases:
        name = case['name']
        if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', name) or name in names:
            raise ValueError(f'Case name must be unique and filename-safe: {name!r}')
        names.add(name)
        for axis in ('width', 'height'):
            if not isinstance(case[axis], int) or case[axis] < 1:
                raise ValueError(f'{name}: {axis} must be a positive integer.')
        if not (case.get('url') or manifest.get('url')):
            raise ValueError(f'{name}: specify a URL in the manifest or case.')
        if case.get('mode', 'full') not in ('full', 'viewport'):
            raise ValueError(f'{name}: mode must be full or viewport.')
    return manifest


@contextmanager
def open_browser(binary=None):
    # The driver and Chromium inherit the limit. Restore the caller immediately.
    args = ['--disable-gpu', '--no-zygote', '--renderer-process-limit=1', '--num-raster-threads=1']
    cpus = os.sched_getaffinity(0) if hasattr(os, 'sched_getaffinity') else ()
    limit_driver = len(cpus) > 4
    with ExitStack() as stack:
        if limit_driver:
            os.sched_setaffinity(0, sorted(cpus)[:4])
        try:
            playwright = stack.enter_context(sync_playwright())
        finally:
            if limit_driver:
                os.sched_setaffinity(0, cpus)
        browser = playwright.chromium.launch(executable_path=binary, args=args, timeout=12000)
        try:
            yield browser
        finally:
            browser.close()


def load_page(page, url, timeout, ready=None):
    page.set_default_timeout(timeout)
    response = page.goto(url, wait_until='load')
    if response and response.status >= 400:
        raise ValueError(f'Navigation returned HTTP {response.status}: {response.url}')
    if ready:
        page.locator(ready).wait_for(state='visible')
    wait_for_fonts(page)
    return response.status if response else None


def wait_for_fonts(page):
    page.wait_for_function("document.fonts.status === 'loaded'")


def apply_action(page, action, timeout):
    kind = action['action']
    if kind == 'scroll':
        page.evaluate("([x, y]) => scrollTo({left: x, top: y, behavior: 'instant'})",
                      [action.get('x', 0), action['y']])
        return
    locator = page.locator(action['selector'])
    if kind == 'click':
        locator.click()
    elif kind == 'fill':
        locator.fill(action['value'])
    elif kind == 'press':
        locator.press(action['key'])
    elif kind == 'expect-visible':
        expect(locator).to_be_visible(timeout=timeout)
    elif kind == 'expect-hidden':
        expect(locator).to_be_hidden(timeout=timeout)
    elif kind == 'expect-text':
        expect(locator).to_contain_text(action['value'], timeout=timeout)
    else:
        raise ValueError(f'Unknown action: {kind}')


def capture_case(browser, manifest, case, out):
    name = case['name']
    width, height = case['width'], case['height']
    timeout = manifest.get('timeout_ms', 8000)
    mode = case.get('mode', 'full')
    url = case.get('url') or manifest['url']
    report = {
        'name': name, 'url': url, 'width': width, 'height': height, 'mode': mode,
        'ok': False, 'diagnostics': [], 'actions_completed': 0,
    }

    def diagnostic(kind, detail, **fields):
        report['diagnostics'].append({'type': kind, 'detail': detail, **fields})

    context = browser.new_context(viewport={'width': width, 'height': height}, device_scale_factor=1)
    try:
        page = context.new_page()
        page.on('pageerror', lambda error: diagnostic('page-error', str(error)))
        page.on('console', lambda message: (
            diagnostic('console-error', message.text) if message.type == 'error' else None))
        page.on('requestfailed', lambda request: diagnostic(
            'request-failed', request.failure, url=request.url, resource_type=request.resource_type))
        page.on('response', lambda response: (
            diagnostic('http-error', f'HTTP {response.status}', url=response.url,
                       resource_type=response.request.resource_type) if response.status >= 400 else None))
        report['status'] = load_page(page, url, timeout, case.get('ready'))
        for action in case.get('actions', []):
            apply_action(page, action, timeout)
            report['actions_completed'] += 1
        wait_for_fonts(page)
        report.update(page.evaluate(PAGE_PROBE))
        properties = case.get('css_properties', manifest.get('css_properties', DEFAULT_CSS))
        report['selectors'] = {}
        for selector in case.get('selectors', manifest.get('selectors', [])):
            locator = page.locator(selector)
            report['selectors'][selector] = {
                'count': locator.count(), 'matches': locator.evaluate_all(DOM_PROBE, properties),
            }
        filename = f'{name}.png'
        page.screenshot(path=out / filename, full_page=mode == 'full', animations='disabled')
        report.update(ok=True, screenshot=filename, final_url=page.url)
    except (Error, ValueError, AssertionError, KeyError, TypeError) as exc:
        report['error'] = str(exc)
    finally:
        context.close()
    return report


def capture_manifest(manifest, out, binary=None):
    out.mkdir(parents=True, exist_ok=True)
    with open_browser(binary) as browser:
        cases = [capture_case(browser, manifest, case, out) for case in manifest['cases']]
        version = browser.version
    report = {'browser_version': version, 'cases': cases}
    (out / 'capture.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--chromium')
    args = parser.parse_args()
    try:
        report = capture_manifest(read_manifest(args.manifest), args.out, args.chromium)
    except (Error, OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'{exc}\n')
    print(args.out / 'capture.json')
    return int(any(not case['ok'] for case in report['cases']))


if __name__ == '__main__':
    raise SystemExit(main())
