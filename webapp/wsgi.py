import sys

# Wrap stdout/stderr to avoid OSError: [Errno 5] Input/output error when
# background multiprocess workers call sys.stdout.flush() / sys.stderr.flush()
# if Gunicorn is detached from its originating pseudo-terminal.
class _SafeStream:
    def __init__(self, stream):
        self._stream = stream

    def write(self, s):
        try:
            return self._stream.write(s)
        except OSError:
            pass

    def flush(self):
        try:
            return self._stream.flush()
        except OSError:
            pass

    def __getattr__(self, attr):
        return getattr(self._stream, attr)

if sys.stdout is not None:
    sys.stdout = _SafeStream(sys.stdout)
if sys.stderr is not None:
    sys.stderr = _SafeStream(sys.stderr)

# Force UTF-8 encoding on Windows to prevent ascii codec errors with non-ASCII content
# (e.g. Chinese MeSH terms in graph data, non-ASCII in API responses)
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import multiprocessing

# Set multiprocessing start method to 'spawn' on Linux/macOS to prevent deadlocks in background callbacks
if sys.platform != "win32":
    try:
        multiprocessing.set_start_method("spawn", force=True)
    except RuntimeError:
        pass
    try:
        import multiprocess

        multiprocess.set_start_method("spawn", force=True)
    except Exception:
        pass

from dash import ClientsideFunction, Input, Output

from webapp.app import app
from webapp.callbacks import collect_callbacks

# Initialize all callbacks
collect_callbacks(app)

# Initialize clientside callbacks
app.clientside_callback(
    ClientsideFunction(namespace="clientside", function_name="info_scroll"),
    Output("post-js-scripts", "children"),
    Input("post-js-scripts", "id"),
)

# Pre-populate Dash's registered_paths in every Gunicorn worker before any
# request arrives; otherwise a worker that receives /_dash-component-suites/...
# before serving GET / raises DependencyException (HTTP 500).
app.index()

# Expose the Flask server for WSGI runners like Gunicorn
application = app.server
