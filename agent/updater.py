"""Self-update only from the official public JobMailer release, while the agent is idle."""
import base64
import hashlib
import os
import re
import subprocess
import sys
import tempfile

import requests
from agent import __version__, store

BASE = "https://github.com/malgopesayan/mail-send/releases/download/windows-agent/"
EXE = "JobMailer-Agent.exe"
MANIFEST = "agent-update.json"
MAX_BYTES = 160 * 1024 * 1024
CHECK_SECONDS = 300


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+", value):
        return None
    return tuple(map(int, value.split(".")))


def valid_manifest(data):
    version = version_tuple(data.get("version")) if isinstance(data, dict) else None
    digest = data.get("sha256") if isinstance(data, dict) else None
    size = data.get("size") if isinstance(data, dict) else None
    return bool(version and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
                and type(size) is int and 0 < size <= MAX_BYTES)


def _psquote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _launch_replacer(target, staged, version):
    # A separate, ordinary Windows PowerShell process waits until the EXE unlocks.
    # Use literal paths and a fixed command, never data as shell code.
    failed = os.path.join(store.data_home(), "failed-update-version.txt")
    os.makedirs(os.path.dirname(failed), exist_ok=True)
    script = (
        "$ErrorActionPreference='Stop'\n"
        "$target=" + _psquote(target) + "\n"
        "$staged=" + _psquote(staged) + "\n"
        "$version=" + _psquote(version) + "\n"
        "$failed=" + _psquote(failed) + "\n"
        "$backup=$target+'.previous'\n"
        "$env:PYINSTALLER_RESET_ENVIRONMENT='1'\n"
        "$replaced=$false\n"
        "try {\n"
        "  $probe=Start-Process -FilePath $staged -ArgumentList '--version' -WindowStyle Hidden -PassThru\n"
        "  if(-not $probe.WaitForExit(45000)){ $probe.Kill(); throw 'Update probe timed out' }\n"
        "  if($probe.ExitCode -ne 0){ throw 'Update probe failed' }\n"
        "  for($i=0;$i -lt 90;$i++){try{[IO.File]::Replace($staged,$target,$backup,$true);$replaced=$true;break}catch{Start-Sleep -Seconds 1}}\n"
        "  if(-not $replaced){throw 'Could not replace the running executable'}\n"
        "  $probe=Start-Process -FilePath $target -ArgumentList '--version' -WindowStyle Hidden -PassThru\n"
        "  if(-not $probe.WaitForExit(45000)){ $probe.Kill(); throw 'Updated executable timed out' }\n"
        "  if($probe.ExitCode -ne 0){throw 'Updated executable failed'}\n"
        "  $app=Start-Process -FilePath $target -PassThru\n"
        "  if($app.WaitForExit(15000) -and $app.ExitCode -ne 0){throw 'Updated agent failed to start'}\n"
        "} catch {\n"
        "  try{[IO.File]::WriteAllText($failed,$version)}catch{}\n"
        "  if($replaced -and (Test-Path -LiteralPath $backup)){try{[IO.File]::Replace($backup,$target,$null,$true)}catch{exit 1}}\n"
        "  try {Start-Process -FilePath $target} catch {}\n"
        "} finally {Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue}\n"
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    powershell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                              "WindowsPowerShell", "v1.0", "powershell.exe")
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                     env=env, close_fds=True,
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def check(echo=print):
    """Return True only after handing off a verified update. Caller must then exit."""
    if os.name != "nt" or not store.frozen():
        return False
    staged = None
    try:
        with requests.get(BASE + MANIFEST, timeout=(5, 10)) as response:
            response.raise_for_status()
            data = response.json()
        if not valid_manifest(data):
            return False
        if version_tuple(data["version"]) <= (version_tuple(__version__) or (0, 0, 0)):
            return False
        failed = os.path.join(store.data_home(), "failed-update-version.txt")
        try:
            with open(failed, encoding="utf-8") as marker:
                if marker.read().strip() == data["version"]:
                    return False  # wait for a newer build instead of a restart loop
        except OSError:
            pass
        target = os.path.abspath(sys.executable)
        echo("Agent update " + data["version"] + " available. Downloading and verifying...")
        fd, staged = tempfile.mkstemp(prefix=".jobmailer-update-", suffix=".exe", dir=os.path.dirname(target))
        count, digest = 0, hashlib.sha256()
        with os.fdopen(fd, "wb") as out, requests.get(BASE + EXE, stream=True, timeout=(10, 30)) as response:
            response.raise_for_status()
            for chunk in response.iter_content(256 * 1024):
                count += len(chunk)
                if count > data["size"]:
                    raise ValueError("download exceeds expected size")
                digest.update(chunk)
                out.write(chunk)
        if count != data["size"] or digest.hexdigest() != data["sha256"]:
            raise ValueError("release checksum or size mismatch")
        # The expected checksum is published by the trusted repository's build workflow.
        _launch_replacer(target, staged, data["version"])
        staged = None
        echo("Update verified. Restarting the agent; your settings and login stay in place.")
        return True
    except (OSError, ValueError, requests.RequestException, subprocess.SubprocessError) as exc:
        echo("Update unavailable; continuing with installed version (" + type(exc).__name__ + ").")
        return False
    finally:
        if staged:
            try:
                os.remove(staged)
            except OSError:
                pass
