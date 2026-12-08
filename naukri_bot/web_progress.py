"""Fixed, non-sensitive worker events for the web runner."""
import json

_enabled = False


def enable():
    global _enabled
    _enabled = True


def emit(stage, **fields):
    if _enabled:
        print("NAUKRI_EVENT " + json.dumps({"stage": stage, **fields}), flush=True)


def classify(exc, details=""):
    message = (str(exc) + " " + details).lower()
    if "sandbox" in message or "operation not permitted" in message or "failed to move to new namespace" in message:
        return "sandbox"
    if "out of memory" in message or "cannot allocate memory" in message:
        return "memory"
    if "only supports chrome version" in message or "version mismatch" in message:
        return "driver_version"
    if "cannot find chrome binary" in message or "no such driver" in message:
        return "driver_missing"
    if "chrome instance exited" in message or "devtoolsactiveport" in message or "session not created" in message:
        return "browser_start"
    if "timeout" in message or type(exc).__name__ == "TimeoutException":
        return "timeout"
    if "err_" in message or "connection" in message or "network" in message:
        return "network"
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return "dependency"
    return "unexpected"
