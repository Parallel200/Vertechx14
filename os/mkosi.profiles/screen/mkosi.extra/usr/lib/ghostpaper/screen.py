"""Show the local exam in a full-screen window, after checking that this process has no privileges.

Calls the GTK 4 and WebKitGTK 6 libraries directly, so the image needs no further language bindings.
"""

import os
import socket
from contextlib import suppress
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_int, c_size_t, c_uint, c_void_p
from pathlib import Path

PAGE = "http://127.0.0.1:8002/"
HUB = "10.0.2.100", 8001
TPM_PATHS = Path("/dev/tpm0"), Path("/dev/tpmrm0")
STATUS_PATH = Path("/proc/self/status")
HUB_TIMEOUT = 3
RETRY_MS = 500
NAVIGATION, RESPONSE = 0, 2  # WebKitPolicyDecisionType
FINISHED = 3  # WebKitLoadEvent
SWITCHED_OFF = (  # WebKitGTK 6 has no plugins, and its process sandbox is always on
    "enable-developer-extras",
    "allow-file-access-from-file-urls",
    "allow-universal-access-from-file-urls",
    "enable-webgl",
    "enable-media",
    "enable-webrtc",
    "enable-webaudio",
    "javascript-can-open-windows-automatically",
)


def problems(*, uid=None, status=None, status_path=STATUS_PATH, tpm_paths=TPM_PATHS, hub=HUB) -> list[str]:
    issues = []
    # The root service keeps the signing key in memory. The window must have no privileges.
    if (os.geteuid() if uid is None else uid) == 0:
        issues.append("running as root")
    status = status_path.read_text() if status is None else status
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    for name, expected in (("CapEff", "0"), ("CapBnd", "0"), ("NoNewPrivs", "1")):
        value = fields.get(name, "?").strip()
        if not value or (value.lstrip("0") or "0") != expected:
            issues.append(f"unexpected {name}")
    for path in tpm_paths:
        with suppress(OSError), path.open("rb"):
            issues.append(f"can open {path}")
    with suppress(OSError), socket.create_connection(hub, timeout=HUB_TIMEOUT):
        issues.append(f"can reach hub {hub[0]}:{hub[1]}")
    return issues


def process_names() -> set[str]:
    names = set()
    for comm in Path("/proc").glob("[0-9]*/comm"):
        with suppress(OSError):
            names.add(comm.read_text().strip())
    return names


def allowed(decision_type: int, uri: bytes) -> bool:
    """Open only the exam page, and never a new window."""
    return decision_type == NAVIGATION and uri == PAGE.encode()


def load_functions() -> dict[str, object]:
    """Declare the C functions used below: name, result type, argument types."""
    pointer, text = c_void_p, c_char_p
    libraries = {
        "libgtk-4.so.1": [
            ("gtk_init", None),
            ("gtk_window_new", pointer),
            ("gtk_window_set_child", None, pointer, pointer),
            ("gtk_window_set_decorated", None, pointer, c_int),
            ("gtk_window_fullscreen", None, pointer),
            ("gtk_window_present", None, pointer),
            ("gtk_widget_grab_focus", c_int, pointer),
        ],
        "libgobject-2.0.so.0": [
            ("g_object_new", pointer, c_size_t, text, pointer, pointer),
            ("g_object_set", None, pointer, text, c_int, pointer),
            ("g_signal_connect_data", c_size_t, pointer, text, pointer, pointer, pointer, c_int),
        ],
        "libglib-2.0.so.0": [
            ("g_main_loop_new", pointer, pointer, c_int),
            ("g_main_loop_run", None, pointer),
            ("g_main_loop_quit", None, pointer),
            ("g_timeout_add", c_uint, c_uint, pointer, pointer),
        ],
        "libwebkitgtk-6.0.so.4": [
            ("webkit_network_session_new_ephemeral", pointer),
            ("webkit_web_view_get_type", c_size_t),
            ("webkit_web_view_get_settings", pointer, pointer),
            ("webkit_web_view_load_uri", None, pointer, text),
            ("webkit_web_view_get_main_resource", pointer, pointer),
            ("webkit_web_resource_get_response", pointer, pointer),
            ("webkit_uri_response_get_status_code", c_uint, pointer),
            ("webkit_navigation_policy_decision_get_navigation_action", pointer, pointer),
            ("webkit_navigation_action_get_request", pointer, pointer),
            ("webkit_uri_request_get_uri", text, pointer),
            ("webkit_policy_decision_ignore", None, pointer),
        ],
    }
    functions = {}
    for library, declarations in libraries.items():
        loaded = CDLL(library)
        for name, result, *arguments in declarations:
            function = getattr(loaded, name)
            function.restype, function.argtypes = result, arguments
            functions[name] = function
    return functions


def main() -> None:
    if issues := problems():
        raise SystemExit("WINDOW CHECK FAILED: " + ", ".join(issues))
    print("WINDOW CHECK PASSED: no TPM, no hub, no privileges", flush=True)
    c = load_functions()
    c["gtk_init"]()
    loop = c["g_main_loop_new"](None, 0)
    session = c["webkit_network_session_new_ephemeral"]()  # nothing is kept on disk
    view = c["g_object_new"](c["webkit_web_view_get_type"](), b"network-session", session, None)
    settings = c["webkit_web_view_get_settings"](view)
    for name in SWITCHED_OFF:
        c["g_object_set"](settings, name.encode(), 0, None)
    callbacks = []  # keep them alive while the window is open

    def connect(target, signal, result, *arguments):
        def register(function):
            callbacks.append(CFUNCTYPE(result, c_void_p, *arguments, c_void_p)(function))
            c["g_signal_connect_data"](target, signal, callbacks[-1], None, None, 0)
            return function

        return register

    @connect(view, b"decide-policy", c_int, c_void_p, c_int)
    def decide_policy(_view, decision, decision_type, _data):
        if decision_type == RESPONSE:
            return 0
        action = c["webkit_navigation_policy_decision_get_navigation_action"](decision)
        uri = c["webkit_uri_request_get_uri"](c["webkit_navigation_action_get_request"](action))
        if allowed(decision_type, uri):
            return 0
        c["webkit_policy_decision_ignore"](decision)
        return 1

    @connect(view, b"load-changed", None, c_int)
    def loaded(_view, event, _data):
        resource = c["webkit_web_view_get_main_resource"](view)
        response = resource and c["webkit_web_resource_get_response"](resource)
        if event != FINISHED or not response:
            return
        status = c["webkit_uri_response_get_status_code"](response)
        result = "SHOWN" if status == 200 else f"REFUSED ({status})"
        sandbox = "on" if "bwrap" in process_names() else "off"
        print(f"EXAM SCREEN {result}; web sandbox {sandbox}", flush=True)

    def load(_data=None):
        c["webkit_web_view_load_uri"](view, PAGE.encode())
        return 0  # do not repeat the timer

    callbacks.append(retry := CFUNCTYPE(c_int, c_void_p)(load))

    @connect(view, b"load-failed", c_int, c_int, c_char_p, c_void_p)
    def failed(*_):
        c["g_timeout_add"](RETRY_MS, retry, None)  # the server may still be starting
        return 1

    @connect(view, b"context-menu", c_int, c_void_p, c_void_p)
    def no_menu(*_):
        return 1

    window = c["gtk_window_new"]()

    @connect(view, b"web-process-terminated", None, c_int)
    @connect(window, b"close-request", c_int)
    def stop(*_):
        c["g_main_loop_quit"](loop)  # the service starts a new window
        return 0

    c["gtk_window_set_child"](window, view)
    c["gtk_window_set_decorated"](window, 0)
    c["gtk_window_fullscreen"](window)
    c["gtk_window_present"](window)
    c["gtk_widget_grab_focus"](view)
    load()
    c["g_main_loop_run"](loop)


if __name__ == "__main__":
    main()
