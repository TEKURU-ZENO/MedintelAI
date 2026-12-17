const { app, BrowserWindow, shell, protocol, net, ipcMain, session } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const crypto = require('node:crypto');
const netSocket = require('node:net');
const { spawn, spawnSync } = require('node:child_process');
const { pathToFileURL } = require('node:url');

// Use a standard secure custom scheme instead of file:// (opaque origin), so
// the host FastAPI app can explicitly allow the desktop app's CORS origin.
protocol.registerSchemesAsPrivileged([
  { scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true } },
]);

// The desktop app runs its own private OCR engine: a fresh access token and a free loopback port on every
// launch, so other programs and web pages on this computer cannot use it. MEDINTEL_API_URL points the app
// at an engine run elsewhere instead (development, or an HIS-hosted engine; MEDINTEL_API_TOKEN if it needs one).
const API_HOST = '127.0.0.1';
const APP_ORIGIN = 'app://medintel';
const EXTERNAL_API = (process.env.MEDINTEL_API_URL || '').replace(/\/$/, '');
const BACKEND_DIR = path.resolve(__dirname, 'backend');
const STARTUP_TIMEOUT_MS = 5 * 60 * 1000; // first start loads TrOCR-large and PP-OCR models
const ACCESS_TOKEN = EXTERNAL_API ? (process.env.MEDINTEL_API_TOKEN || '') : crypto.randomBytes(32).toString('hex');

let apiUrl = EXTERNAL_API || null;
let backendProcess = null;
let backendLogPath = null;
let quitting = false;
let mainWindow = null;

function apiHeaders() {
  return ACCESS_TOKEN ? { 'X-MedIntel-Token': ACCESS_TOKEN } : {};
}

async function registerAppProtocol() {
  const root = path.resolve(__dirname, 'dist');
  protocol.handle('app', async (request) => {
    const url = new URL(request.url);
    const requestedPath = decodeURIComponent(url.pathname === '/' ? '/index.html' : url.pathname);
    const filePath = path.resolve(root, `.${requestedPath}`);
    if (filePath !== root && !filePath.startsWith(root + path.sep)) {
      return new Response('Not found', { status: 404 });
    }
    try {
      const res = await net.fetch(pathToFileURL(filePath).toString());
      if (!filePath.endsWith('.html')) return res;
      // The page's own CSP tag (written for the web build: ports 8000 and https) is replaced by one that
      // lets it load only its own files and talk only to this launch's OCR engine
      const html = (await res.text()).replace(/<meta http-equiv="Content-Security-Policy"[^>]*>/i, '');
      const headers = new Headers(res.headers);
      headers.set('Content-Security-Policy', [
        "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:", "font-src 'self' data:", `connect-src 'self' ${apiUrl || ''}`.trim(),
        "frame-src 'self' blob: data:", "object-src 'none'", "base-uri 'self'", "form-action 'none'",
      ].join('; '));
      headers.delete('content-length');
      return new Response(html, { status: res.status, headers });
    } catch {
      return new Response('Not found', { status: 404 });
    }
  });
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = netSocket.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, API_HOST, () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

async function apiStatus() {
  try {
    const res = await net.fetch(`${apiUrl}/health/ready`, { headers: apiHeaders(), signal: AbortSignal.timeout(2000) });
    if (res.ok) return await res.json();
    // An engine from before /health/ready: being alive is all it can say
    const alive = await net.fetch(`${apiUrl}/health`, { signal: AbortSignal.timeout(2000) });
    return alive.ok ? { ready: true, models: {} } : null;
  } catch {
    return null;
  }
}

function pythonCandidates() {
  const venvPython = process.platform === 'win32'
    ? path.join(BACKEND_DIR, '.venv', 'Scripts', 'python.exe')
    : path.join(BACKEND_DIR, '.venv', 'bin', 'python');
  const candidates = [];
  if (process.env.MEDINTEL_PYTHON) candidates.push([process.env.MEDINTEL_PYTHON, []]);
  if (fs.existsSync(venvPython)) candidates.push([venvPython, []]);
  candidates.push(['python', []]);
  if (process.platform === 'win32') candidates.push(['py', ['-3']]);
  else candidates.push(['python3', []]);
  return candidates;
}

// First interpreter that can import the API's own dependencies (whether the models load is
// checked once it runs, through /health/ready).
function findPython() {
  for (const [cmd, prefix] of pythonCandidates()) {
    const probe = spawnSync(cmd, [...prefix, '-c', 'import uvicorn, fastapi, cv2, transformers'], {
      cwd: BACKEND_DIR, windowsHide: true, timeout: 60000,
    });
    if (probe.status === 0) return [cmd, prefix];
  }
  return null;
}

async function startBackend() {
  if (!fs.existsSync(path.join(BACKEND_DIR, 'app', 'main.py'))) {
    return 'The OCR backend folder was not found next to the desktop app.';
  }
  const python = findPython();
  if (!python) {
    return 'No Python environment with the OCR dependencies was found. Run setup-windows.cmd, '
      + 'or set MEDINTEL_PYTHON to a Python that has backend/requirements-original.txt installed.';
  }
  const [cmd, prefix] = python;
  const port = await freePort();
  apiUrl = `http://${API_HOST}:${port}`;
  const dataDir = path.join(app.getPath('userData'), 'ocr-data');
  fs.mkdirSync(dataDir, { recursive: true });
  backendLogPath = path.join(app.getPath('userData'), 'backend.log');
  const log = fs.openSync(backendLogPath, 'a');
  fs.writeSync(log, `\n=== ${new Date().toISOString()} starting OCR API with ${cmd} ${prefix.join(' ')} on ${apiUrl}\n`);
  const proc = spawn(cmd, [...prefix, '-m', 'uvicorn', 'app.main:app', '--host', API_HOST, '--port', String(port)], {
    cwd: BACKEND_DIR,
    windowsHide: true,
    stdio: ['ignore', log, log],
    env: {
      ...process.env,
      PYTHONIOENCODING: 'utf-8',
      MEDINTEL_API_TOKEN: ACCESS_TOKEN, // passed in the environment only, never logged
      CORS_ORIGINS: APP_ORIGIN,
      MEDINTEL_DATA_DIR: dataDir,
      // Local AI field check on by default in the desktop app (GPU + downloaded model only; set to 0 to turn off).
      HTR_FIELD_CHECK: process.env.HTR_FIELD_CHECK ?? '1',
      // Local AI word review, correct-then-flag: jumbled words are corrected and each change asks "is this correct?"
      HTR_AI_SUGGESTIONS: process.env.HTR_AI_SUGGESTIONS ?? '1',
      HTR_AI_CORRECT: process.env.HTR_AI_CORRECT ?? '1',
    },
  });
  backendProcess = proc;
  proc.on('exit', (code) => {
    fs.appendFileSync(backendLogPath, `=== OCR API exited with code ${code}\n`);
    if (backendProcess !== proc) return; // stopped on purpose
    backendProcess = null;
    if (!quitting && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.loadURL(statusPage('The OCR engine stopped',
        `It exited unexpectedly (code ${code}). Details are in ${backendLogPath}.`, { restart: true }));
    }
  });
  return null;
}

// On Windows, killing the Python parent can leave its worker processes running: end the whole tree
function stopBackend() {
  const proc = backendProcess;
  backendProcess = null;
  if (!proc || proc.exitCode !== null) return;
  if (process.platform === 'win32') {
    spawnSync('taskkill', ['/pid', String(proc.pid), '/T', '/F'], { windowsHide: true });
  } else {
    proc.kill('SIGTERM');
  }
}

function statusPage(title, detail, { cont = false, restart = false, progress = false } = {}) {
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>MedIntel AI OCR Studio</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#f5f7fb;
font-family:"Segoe UI",system-ui,sans-serif;color:#1d2433}.card{max-width:560px;padding:32px 36px;background:#fff;
border-radius:12px;box-shadow:0 8px 30px rgba(20,30,60,.08)}h1{font-size:20px;margin:0 0 10px}p{margin:0 0 12px;
line-height:1.5;color:#4a5468}a{color:#2456d6;font-weight:600}#progress{font-size:13px;color:#7b879b}</style></head>
<body><div class="card"><h1>${esc(title)}</h1><p>${esc(detail)}</p>${progress ? '<p id="progress"></p>' : ''}
${restart ? `<p><a href="${APP_ORIGIN}/__restart-engine">Restart the OCR engine</a></p>` : ''}
${cont ? `<p><a href="${APP_ORIGIN}/index.html">Continue to OCR Studio</a></p>` : ''}
</div></body></html>`;
  return `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
}

// The start-up step the engine is on, from its log (model loading lines only, never a document name)
function startupStep() {
  try {
    const tail = fs.readFileSync(backendLogPath, 'utf-8').slice(-4000).split(/\r?\n/).reverse();
    for (const line of tail) {
      const m = line.match(/(Loading [a-z -]+|Application startup complete|Waiting for application startup|Started server process)/i);
      if (m) return m[1];
    }
  } catch { /* no log yet */ }
  return '';
}

async function waitForBackend(win) {
  const started = Date.now();
  while (Date.now() - started < STARTUP_TIMEOUT_MS) {
    const status = await apiStatus();
    if (status && status.ready) return status;
    if (!backendProcess) return null; // process exited during start-up
    const secs = Math.round((Date.now() - started) / 1000);
    const step = startupStep();
    const text = `${secs} s${step ? ` · ${step}` : ''}`;
    win.webContents.executeJavaScript(
      `(() => { const p = document.getElementById('progress'); if (p) p.textContent = ${JSON.stringify(text)}; })()`,
    ).catch(() => {});
    await new Promise((r) => setTimeout(r, 1000));
  }
  return null;
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1500,
    height: 960,
    minWidth: 1080,
    minHeight: 720,
    title: 'MedIntel AI OCR Studio',
    backgroundColor: '#f5f7fb',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      webviewTag: false,
      devTools: !app.isPackaged,
    },
  });

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event, url) => {
    if (url === `${APP_ORIGIN}/__restart-engine`) {
      event.preventDefault();
      restartEngine();
      return;
    }
    if (!url.startsWith(`${APP_ORIGIN}/`)) event.preventDefault();
  });
  if (!app.isPackaged) {
    // Development builds: page errors (blocked requests, CSP) go to the terminal that started the app
    win.webContents.on('console-message', (_e, level, message) => {
      if (level >= 2) console.error(`[studio] ${message}`);
    });
  }
  mainWindow = win;
  return win;
}

async function openStudio(win) {
  if (apiUrl && (await apiStatus())) {
    win.loadURL(`${APP_ORIGIN}/index.html`);
    return;
  }
  if (EXTERNAL_API) {
    win.loadURL(statusPage('OCR engine not reachable',
      `No OCR engine answered at ${EXTERNAL_API} (set by MEDINTEL_API_URL).`, { cont: true }));
    return;
  }
  const error = backendProcess ? null : await startBackend();
  if (error) {
    win.loadURL(statusPage('OCR engine could not be started', error, { cont: true }));
    return;
  }
  await win.loadURL(statusPage('Starting the OCR engine…',
    'Loading the handwriting and printed-text models. The first start can take up to a minute.', { progress: true }));
  const status = await waitForBackend(win);
  if (status) {
    win.loadURL(`${APP_ORIGIN}/index.html`);
  } else if (!quitting) {
    win.loadURL(statusPage('OCR engine did not start',
      `The OCR API did not become ready. Details are in ${backendLogPath}.`, { cont: true, restart: true }));
  }
}

async function restartEngine() {
  if (EXTERNAL_API || !mainWindow || mainWindow.isDestroyed()) return false;
  stopBackend();
  await openStudio(mainWindow);
  return true;
}

function fromStudio(frame) {
  return Boolean(frame && typeof frame.url === 'string' && frame.url.startsWith(`${APP_ORIGIN}/`));
}

ipcMain.on('medintel:config', (event) => {
  // Only the studio page itself gets the engine's address and token
  event.returnValue = fromStudio(event.senderFrame)
    ? { apiBase: apiUrl, token: ACCESS_TOKEN || null, managed: !EXTERNAL_API }
    : {};
});
ipcMain.handle('medintel:restart-engine', (event) => (fromStudio(event.senderFrame) ? restartEngine() : false));

app.whenReady().then(async () => {
  // Nothing the studio does needs camera, location, notifications or similar: refuse them all
  const allowed = new Set(['clipboard-sanitized-write']);
  session.defaultSession.setPermissionRequestHandler((_wc, permission, callback) => callback(allowed.has(permission)));
  session.defaultSession.setPermissionCheckHandler((_wc, permission) => allowed.has(permission));
  await registerAppProtocol();
  await openStudio(createWindow());
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) openStudio(createWindow());
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});

app.on('before-quit', () => {
  quitting = true;
  stopBackend();
});
