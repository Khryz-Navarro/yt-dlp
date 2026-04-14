from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from ..YoutubeDL import YoutubeDL
from ..version import __version__


def _quiet_logger():
    log = logging.getLogger('yt_dlp.webapp')
    log.addHandler(logging.NullHandler())
    return log


def _is_safe_localhost_host(host: str) -> bool:
    if not host:
        return False
    host = host.split(':')[0].strip().lower()
    return host in ('127.0.0.1', 'localhost', '::1')


def _expand_output_dir(path: str) -> str:
    expanded = os.path.abspath(os.path.expanduser(path.strip() or '.'))
    if not os.path.isdir(expanded):
        raise ValueError(f'Output directory does not exist: {expanded}')
    return expanded


def _validate_url(url: str) -> str:
    url = (url or '').strip()
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('URL must start with http:// or https://')
    return url


def _simplify_formats(info: dict) -> list[dict]:
    formats = info.get('formats') or []
    out = []
    for f in formats:
        if not isinstance(f, dict):
            continue
        fid = f.get('format_id')
        if fid is None:
            continue
        out.append({
            'format_id': str(fid),
            'ext': f.get('ext'),
            'resolution': f.get('resolution') or f.get('format_note'),
            'filesize': f.get('filesize') or f.get('filesize_approx'),
            'vcodec': f.get('vcodec'),
            'acodec': f.get('acodec'),
            'tbr': f.get('tbr'),
        })
    return out


def _extract(url: str) -> dict:
    opts = {
        'quiet': True,
        'no_warnings': True,
        'noprogress': True,
        'logger': _quiet_logger(),
    }
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        return ydl.sanitize_info(info, remove_private_keys=True)


class WebAppState:
    def __init__(self):
        self._lock = threading.Lock()
        self.jobs: dict[str, dict] = {}

    def new_job(self) -> str:
        jid = uuid.uuid4().hex
        with self._lock:
            self.jobs[jid] = {
                'status': 'queued',
                'progress': None,
                'error': None,
            }
        return jid

    def update_job(self, jid: str, **kwargs):
        with self._lock:
            if jid in self.jobs:
                self.jobs[jid].update(kwargs)

    def get_job(self, jid: str) -> dict | None:
        with self._lock:
            j = self.jobs.get(jid)
            return dict(j) if j else None


STATE = WebAppState()


def _run_download(job_id: str, url: str, format_spec: str | None, outdir: str):
    STATE.update_job(job_id, status='running', progress={'message': 'Starting…'})

    def progress_hook(d):
        status = d.get('status')
        msg = status or 'working'
        if status == 'downloading':
            total = d.get('total_bytes') or d.get('total_bytes_estimate')
            done = d.get('downloaded_bytes')
            if total and done is not None:
                pct = min(100.0, 100.0 * float(done) / float(total))
                msg = f'Downloading… {pct:.1f}%'
            else:
                msg = 'Downloading…'
        elif status == 'finished':
            msg = 'Finished download, post-processing…'
        STATE.update_job(job_id, progress={'message': msg, 'raw_status': status})

    fmt = (format_spec or '').strip() or None
    outtmpl = os.path.join(outdir, '%(title)s [%(id)s].%(ext)s')
    opts = {
        'outtmpl': outtmpl,
        'quiet': True,
        'no_warnings': True,
        'noprogress': True,
        'logger': _quiet_logger(),
        'progress_hooks': [progress_hook],
    }
    if fmt:
        opts['format'] = fmt

    try:
        with YoutubeDL(opts) as ydl:
            rc = ydl.download([url])
        if rc:
            STATE.update_job(job_id, status='error', error='One or more downloads failed.', progress=None)
        else:
            STATE.update_job(job_id, status='done', progress={'message': 'Complete'}, error=None)
    except Exception as e:
        STATE.update_job(job_id, status='error', error=str(e), progress=None)


_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>yt-dlp — local web UI</title>
  <style>
    :root {
      --bg: #0f1419;
      --surface: #1a2332;
      --border: #2d3a4d;
      --text: #e7ecf3;
      --muted: #8b9cb3;
      --accent: #3d9cf0;
      --accent-dim: #2563a8;
      --danger: #f07178;
      --ok: #7fd99a;
      --radius: 10px;
      --font: "Segoe UI", system-ui, -apple-system, sans-serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      font-family: var(--font);
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    .wrap { max-width: 720px; margin: 0 auto; padding: 2rem 1.25rem; }
    header { margin-bottom: 2rem; }
    h1 { font-size: 1.35rem; font-weight: 600; margin: 0 0 0.35rem; letter-spacing: -0.02em; }
    .sub { color: var(--muted); font-size: 0.9rem; }
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1.25rem 1.35rem;
      margin-bottom: 1.25rem;
    }
    label { display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 0.35rem; }
    input[type="url"], input[type="text"], select {
      width: 100%;
      padding: 0.65rem 0.75rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 1rem;
    }
    input:focus, select:focus {
      outline: 2px solid var(--accent-dim);
      outline-offset: 1px;
    }
    .row { display: grid; gap: 1rem; margin-top: 1rem; }
    @media (min-width: 520px) { .row.two { grid-template-columns: 1fr 1fr; } }
    button {
      font-family: inherit;
      font-size: 0.95rem;
      font-weight: 500;
      padding: 0.65rem 1.1rem;
      border-radius: 8px;
      border: none;
      cursor: pointer;
      background: var(--accent);
      color: #0a0e14;
    }
    button:hover { filter: brightness(1.08); }
    button:disabled { opacity: 0.45; cursor: not-allowed; filter: none; }
    button.secondary { background: var(--border); color: var(--text); }
    .actions { display: flex; flex-wrap: wrap; gap: 0.6rem; margin-top: 1.1rem; }
    pre, .mono {
      font-family: ui-monospace, "Cascadia Code", "SF Mono", Menlo, monospace;
      font-size: 0.82rem;
    }
    #status {
      margin-top: 0.75rem;
      padding: 0.75rem;
      border-radius: 8px;
      background: var(--bg);
      border: 1px solid var(--border);
      min-height: 2.5rem;
      white-space: pre-wrap;
      word-break: break-word;
    }
    #status.err { border-color: var(--danger); color: var(--danger); }
    #status.ok { border-color: var(--ok); color: var(--ok); }
    .meta { color: var(--muted); font-size: 0.85rem; margin-top: 0.5rem; }
    .thumb { max-width: 100%; border-radius: 8px; margin-top: 0.75rem; border: 1px solid var(--border); }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>yt-dlp</h1>
      <p class="sub">Local web UI · v__VERSION__ · files save to the folder you set below</p>
    </header>
    <div class="panel">
      <label for="url">Media URL</label>
      <input type="url" id="url" placeholder="https://…" autocomplete="off"/>
      <div class="row two">
        <div>
          <label for="outdir">Output directory</label>
          <input type="text" id="outdir" placeholder="~/Downloads"/>
        </div>
        <div>
          <label for="format">Format (optional)</label>
          <select id="format">
            <option value="">Default (best available)</option>
          </select>
        </div>
      </div>
      <div class="actions">
        <button type="button" id="btnInfo">Fetch info</button>
        <button type="button" id="btnDownload">Download</button>
      </div>
      <div id="status" class="mono"></div>
      <div id="preview"></div>
    </div>
  </div>
  <script>
  (function () {
    const $ = (id) => document.getElementById(id);
    const statusEl = $('status');
    const previewEl = $('preview');
    const formatSel = $('format');

    function setStatus(msg, cls) {
      statusEl.textContent = msg || '';
      statusEl.className = 'mono' + (cls ? ' ' + cls : '');
    }

    function resetFormats() {
      formatSel.innerHTML = '<option value="">Default (best available)</option>';
    }

    async function api(path, opts) {
      const r = await fetch(path, opts);
      const text = await r.text();
      let data;
      try { data = JSON.parse(text); } catch (e) { data = { error: text || 'Invalid JSON' }; }
      if (!r.ok) throw new Error(data.error || r.statusText);
      return data;
    }

    $('btnInfo').onclick = async () => {
      const url = $('url').value.trim();
      if (!url) { setStatus('Enter a URL.', 'err'); return; }
      setStatus('Fetching…');
      previewEl.innerHTML = '';
      resetFormats();
      $('btnInfo').disabled = $('btnDownload').disabled = true;
      try {
        const q = new URLSearchParams({ url });
        const data = await api('/api/info?' + q.toString());
        if (data.error) throw new Error(data.error);
        const info = data.info;
        const title = info.title || '(no title)';
        const thumb = info.thumbnail;
        let html = '<p class="meta"><strong>' + escapeHtml(title) + '</strong></p>';
        if (thumb) html += '<img class="thumb" src="' + escapeHtml(thumb) + '" alt=""/>';
        previewEl.innerHTML = html;
        (data.formats || []).forEach((f) => {
          const label = [f.format_id, f.ext, f.resolution, f.vcodec, f.acodec]
            .filter(Boolean).join(' · ');
          const opt = document.createElement('option');
          opt.value = f.format_id;
          opt.textContent = label || f.format_id;
          formatSel.appendChild(opt);
        });
        setStatus('Ready. Pick a format or use default, then Download.', 'ok');
      } catch (e) {
        setStatus(String(e.message || e), 'err');
      }
      $('btnInfo').disabled = $('btnDownload').disabled = false;
    };

    $('btnDownload').onclick = async () => {
      const url = $('url').value.trim();
      const outdir = $('outdir').value.trim() || '~/Downloads';
      const format = formatSel.value;
      if (!url) { setStatus('Enter a URL.', 'err'); return; }
      setStatus('Starting download…');
      $('btnInfo').disabled = $('btnDownload').disabled = true;
      try {
        const data = await api('/api/download', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url, output_dir: outdir, format }),
        });
        const id = data.job_id;
        const poll = async () => {
          const st = await api('/api/job?' + new URLSearchParams({ id }));
          if (st.progress && st.progress.message)
            setStatus(st.progress.message, st.status === 'error' ? 'err' : '');
          if (st.status === 'done') {
            setStatus('Download finished.', 'ok');
            $('btnInfo').disabled = $('btnDownload').disabled = false;
            return;
          }
          if (st.status === 'error') {
            setStatus(st.error || 'Failed', 'err');
            $('btnInfo').disabled = $('btnDownload').disabled = false;
            return;
          }
          setTimeout(poll, 400);
        };
        poll();
      } catch (e) {
        setStatus(String(e.message || e), 'err');
        $('btnInfo').disabled = $('btnDownload').disabled = false;
      }
    };

    function escapeHtml(s) {
      return String(s).replace(/[&<>"']/g, (c) =>
        ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
    }
  })();
  </script>
</body>
</html>
""".replace('__VERSION__', __version__)


class YtDlpWebHandler(BaseHTTPRequestHandler):
    server_version = f'yt-dlp-web/{__version__}'

    def log_message(self, format, *args):
        return

    def _reject_host(self) -> bool:
        if not _is_safe_localhost_host(self.headers.get('Host', '')):
            self.send_error(403, 'Forbidden')
            return True
        return False

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get('Content-Length', 0) or 0)
        if length <= 0 or length > 1_000_000:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode('utf-8'))
        except json.JSONDecodeError:
            return {}

    def do_GET(self):
        if self._reject_host():
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ('/', '/index.html'):
            html = _INDEX_HTML.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path == '/api/info':
            qs = parse_qs(parsed.query or '')
            url = (qs.get('url') or [''])[0]
            url = unquote(url)
            try:
                url = _validate_url(url)
                info = _extract(url)
                formats = _simplify_formats(info)
                self._send_json(200, {'info': info, 'formats': formats})
            except Exception as e:
                self._send_json(400, {'error': str(e)})
            return

        if path == '/api/job':
            qs = parse_qs(parsed.query or '')
            jid = (qs.get('id') or [''])[0]
            job = STATE.get_job(jid)
            if not job:
                self._send_json(404, {'error': 'Unknown job'})
                return
            self._send_json(200, job)
            return

        self.send_error(404)

    def do_POST(self):
        if self._reject_host():
            return
        parsed = urlparse(self.path)
        if parsed.path != '/api/download':
            self.send_error(404)
            return

        body = self._read_json_body()
        url = body.get('url', '')
        outdir_raw = body.get('output_dir', '~/Downloads')
        fmt = body.get('format')

        try:
            url = _validate_url(url)
            outdir = _expand_output_dir(str(outdir_raw))
        except Exception as e:
            self._send_json(400, {'error': str(e)})
            return

        if fmt is not None and fmt != '':
            if not isinstance(fmt, str) or len(fmt) > 300 or '\n' in fmt or '\r' in fmt:
                self._send_json(400, {'error': 'Invalid format selection'})
                return

        job_id = STATE.new_job()
        t = threading.Thread(
            target=_run_download,
            args=(job_id, url, fmt if fmt else None, outdir),
            daemon=True,
        )
        t.start()
        self._send_json(200, {'job_id': job_id})


def run_server(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description='yt-dlp local web UI (localhost only)')
    parser.add_argument('--host', default='127.0.0.1', help='Bind address (default: 127.0.0.1)')
    parser.add_argument('--port', type=int, default=8898, help='Port (default: 8898)')
    args = parser.parse_args(argv)

    if args.host not in ('127.0.0.1', 'localhost', '::1'):
        raise SystemExit('Only loopback hosts are allowed for the web UI.')

    httpd = ThreadingHTTPServer((args.host, args.port), YtDlpWebHandler)
    print(f'yt-dlp web UI: http://{args.host}:{args.port}/')
    print('Press Ctrl+C to stop.')
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\nShutting down.')
    finally:
        httpd.server_close()
