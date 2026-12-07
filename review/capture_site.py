"""Capture a saved site in the review container, with no external network."""
from collections import Counter
import json
from pathlib import Path
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path('/workspace')
OUT = Path('/capture-output')
CASES = [('desktop', 1920, 1080), ('tablet', 1024, 768), ('mobile', 375, 812)]
URL = 'http://127.0.0.1:3000/'


def wait_ready(seconds, launcher, return_grace=0, url=URL):
    deadline = time.monotonic() + seconds
    ready_since = None
    while time.monotonic() < deadline:
        code = launcher.poll()
        if code not in (None, 0):
            return None
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    now = time.monotonic()
                    ready_since = ready_since or now
                    if code == 0:
                        return 'detached'
                    if now - ready_since >= return_grace:
                        return 'foreground'
        except (OSError, urllib.error.URLError):
            ready_since = None
        time.sleep(.4)
    return None


def capture():
    report = {'mode': 'none', 'result': 'unavailable', 'views': {},
              'origin': 'post-rollout offline review browser'}
    launcher = None
    url = URL
    try:
        with (OUT / 'server.log').open('wb') as log:
            if (ROOT / 'start.sh').is_file():
                launcher = subprocess.Popen(['bash', 'start.sh'], cwd=ROOT,
                                            stdout=log, stderr=subprocess.STDOUT)
                mode = wait_ready(75, launcher, return_grace=3)
                if mode:
                    report['mode'] = 'start.sh' if mode == 'detached' else 'start.sh-foreground'
                    report['launcher_returned_while_serving'] = mode == 'detached'
                else:
                    report['launch_error'] = f'start.sh did not expose port 3000 successfully (exit {launcher.poll()})'
                    if launcher.poll() is None:
                        launcher.terminate()
            if report['mode'] == 'none':
                static = next((ROOT / folder for folder in ('.', 'dist', 'build', 'public', 'site')
                               if (ROOT / folder / 'index.html').is_file()), None)
                if static:
                    # A failed start.sh may leave a process on port 3000. Keep fallback isolated.
                    url = 'http://127.0.0.1:3001/'
                    launcher = subprocess.Popen([sys.executable, '-m', 'http.server', '3001',
                                                 '--bind', '127.0.0.1'],
                                                cwd=static, stdout=log, stderr=subprocess.STDOUT)
                    if wait_ready(8, launcher, url=url):
                        report['mode'] = 'static'
            if report['mode'] == 'none':
                report['error'] = report.get('launch_error') or 'No deployable start.sh or static index.html.'
                return report
            report['deployed_by_start_script'] = report['mode'] in ('start.sh', 'start.sh-foreground')
            manifest = OUT / 'viewports.json'
            manifest.write_text(json.dumps({
                'url': url, 'timeout_ms': 9000, 'selectors': ['title'],
                'cases': [{'name': name, 'width': width, 'height': height, 'mode': 'full'}
                          for name, width, height in CASES],
            }))
            with (OUT / 'browser.log').open('wb') as browser_log:
                run = subprocess.run([sys.executable, '/capture_browser.py', str(manifest), '--out', str(OUT)],
                                     stdout=browser_log, stderr=subprocess.STDOUT, timeout=110)
            for name, _, _ in CASES:
                path = OUT / f'{name}.png'
                if path.is_file():
                    with path.open('rb') as image:
                        raw = image.read(24)
                    report['views'][name] = {'image': struct.unpack('>II', raw[16:24]), 'title': ''}
            browser_report = OUT / 'capture.json'
            if browser_report.is_file():
                metrics = json.loads(browser_report.read_text())
                for row in metrics['cases']:
                    if row['name'] in report['views']:
                        view = report['views'][row['name']]
                        for key in ('document', 'horizontal_overflow_px', 'broken_images', 'visible_text_length'):
                            if key in row:
                                view[key] = row[key]
                        view['diagnostics'] = dict(Counter(item['type'] for item in row['diagnostics']))
                        matches = row.get('selectors', {}).get('title', {}).get('matches', [])
                        if matches:
                            view['title'] = matches[0].get('text', '')
            if run.returncode == 0 and len(report['views']) == len(CASES):
                report['result'] = 'captured'
            else:
                report.update(result='partial', error=f'Browser exit {run.returncode}. See browser.log and capture.json.')
            return report
    except (OSError, ValueError, struct.error, subprocess.SubprocessError) as exc:
        return report | {'error': str(exc)}
    finally:
        if launcher is not None and launcher.poll() is None:
            launcher.terminate()


if __name__ == '__main__':
    info = capture()
    (OUT / 'review-summary.json').write_text(json.dumps(info, indent=2) + '\n')
