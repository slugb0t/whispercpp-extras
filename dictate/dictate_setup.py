"""
The "setup" and "check" commands. Both work without a desktop (over SSH too); the installers use
them, and they are there for later: a new address, a new key, or "is it working?". The app uses
the same explanations when a dictation fails (diagnose()).

  python dictate.py setup [--url ADDRESS] [--api-key-file FILE | --no-api-key] [--keep-saved]
      Asks for the server address and API key (type ? at either question for where to find
      them), saves them where the app and `transcribe` read them, then runs the check.
      --keep-saved: with an address already saved and no new one given, asks nothing and only
      runs the check (the installers use it, so only a first install asks).
  python dictate.py check
      Shows the address and whether a key is saved (never the key), sends half a second of
      silence the way the app does, and explains what went wrong if it fails.

Exit status: 0 the server answered, 1 the check failed (settings are still saved), 2 setup stopped.
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

TRANSCRIPTION_PATH = "/v1/audio/transcriptions"
LOCAL_HEALTH = "http://127.0.0.1:8080/v1/health"
LOCAL_URL = "http://127.0.0.1:8080" + TRANSCRIPTION_PATH
MAC_TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
CHECK_TIMEOUT = 15

ADDRESS_HELP = """\
    Where to find the server address:
      - The server runs on this computer: localhost
      - Through Tailscale (the HTTPS proxy): the server's machine name, from the Machines page
        of the Tailscale admin console or "tailscale status". The short name is enough.
      - On a home network without the proxy: its IP and port, like 192.168.1.20:8080
        (on the server: "hostname -I" on Linux, "ipconfig" on Windows)
      - A computer that is already set up has it in ~/.config/whisper/url
        (Windows: %USERPROFILE%\\.config\\whisper\\url)
      With a port it uses http://, without one https://. Type http:// or https:// to choose."""

KEY_HELP = """\
    Where to find the API key:
      - Only a server behind the HTTPS proxy has one. Without the proxy (http://), press Enter.
      - A computer that is already set up has it in ~/.config/whisper/api_key
        (Windows: %USERPROFILE%\\.config\\whisper\\api_key)
      - On the server: WHISPER_API_KEY in server/docker/.env (Docker setup) or in
        /etc/caddy/whisper.env (Linux service). Ask whoever runs it.
      - No key yet: it is made on the server when the proxy is set up, with
        "openssl rand -hex 32" (docs/security.md). Every device uses that same key."""


def step(text: str):
    print(f"==> {text}", flush=True)


def note(text: str):
    print(f"    {text}", flush=True)


def warn(text: str):
    print(f"warning: {text}", file=sys.stderr, flush=True)


# ---------- the address ----------
def tailscale_status() -> str | None:
    """`tailscale status --json`, or None without Tailscale."""
    cli = shutil.which("tailscale") or (MAC_TAILSCALE if os.path.exists(MAC_TAILSCALE) else None)
    if not cli:
        return None
    try:
        r = subprocess.run([cli, "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def tailscale_name(name: str, status: Callable[[], str | None] = tailscale_status) -> str | None:
    """A short machine name ("myserver") -> its full Tailscale name, which the certificate is for."""
    raw = status()
    if not raw:
        return None
    try:
        s = json.loads(raw)
    except ValueError:
        return None
    name = name.lower()
    for m in [s.get("Self") or {}, *(s.get("Peer") or {}).values()]:
        dns = (m.get("DNSName") or "").rstrip(".")
        if dns and name in (dns.split(".")[0].lower(), (m.get("HostName") or "").lower()):
            return dns
    return None


def server_url(address: str, lookup: Callable[[str], str | None] = tailscale_name) -> tuple[str, str | None]:
    """What was typed -> the transcription URL, and the full Tailscale name if a short one was used.
    "name.tailnet.ts.net" or a short Tailscale name -> https://name.tailnet.ts.net/v1/audio/transcriptions,
    "192.168.1.20:8080" (a port: the server itself) -> http://..., "localhost" -> http://localhost:8080/..."""
    u = address.strip()
    expanded = None
    if "://" not in u:
        hostport, slash, path = u.partition("/")
        host, _, port = hostport.partition(":")
        port = port if port.isdigit() else ""
        if host.lower() in ("localhost", "127.0.0.1"):
            u = f"http://{host}:{port or 8080}{slash}{path}"
        else:
            if "." not in host and lookup:
                expanded = lookup(host)
                host = expanded or host
            u = f"{'http' if port else 'https'}://{host}{':' + port if port else ''}{slash}{path}"
    if urllib.parse.urlsplit(u).path in ("", "/"):
        u = u.rstrip("/") + TRANSCRIPTION_PATH
    return u, expanded


def local_server() -> bool:
    """A whisper-server on this computer, at its default port?"""
    try:
        with urllib.request.urlopen(LOCAL_HEALTH, timeout=1):
            return True
    except Exception:
        return False


def ask_address(saved: str, ask: Callable[[str], str], local: Callable[[], bool]) -> str:
    default = saved
    prompt = "Server address (? for help)"
    if saved:
        prompt += f" [Enter keeps {saved}]"
    else:
        print(ADDRESS_HELP, flush=True)
        if local():
            default = LOCAL_URL
            prompt += " [Enter uses the server found on this computer]"
    while True:
        answer = ask(prompt + ": ").strip()
        if answer == "?":
            print(ADDRESS_HELP, flush=True)
            continue
        answer = answer or default
        if answer:
            return answer
        warn("an address is needed. Type ? for where to find it, or Ctrl+C to stop.")


# ---------- the key ----------
def ask_key(has_saved: bool, url: str, ask_secret: Callable[[str], str]) -> str:
    hint = "Enter keeps the saved key" if has_saved else "Enter if the server has none"
    if not has_saved and url.startswith("https://"):
        print(KEY_HELP, flush=True)
    while True:
        key = "".join(ask_secret(f"API key ({hint}; ? for help; typing is hidden): ").split())
        if key != "?":
            return key
        print(KEY_HELP, flush=True)


def current_user_sid() -> str:
    out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                         errors="replace", check=True).stdout
    sid = out.strip().rsplit(",", 1)[-1].strip('"')
    if not sid.startswith("S-1-"):
        raise OSError(f"could not read your account's SID from whoami: {out.strip()!r}")
    return sid


def only_me_windows(path: Path):
    """Replace every permission on the file with one: full control for the current user."""
    import ctypes
    from ctypes import wintypes
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    to_sd = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    to_sd.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    to_sd.restype = wintypes.BOOL
    set_security = advapi32.SetFileSecurityW
    set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    set_security.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    sd = ctypes.c_void_p()
    # D:P = a protected list (nothing inherited from the folder); one entry: full access (FA) for us
    if not to_sd(f"D:P(A;;FA;;;{current_user_sid()})", 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        dacl, protected = 0x4, 0x80000000     # DACL_SECURITY_INFORMATION, PROTECTED_DACL_SECURITY_INFORMATION
        if not set_security(str(path), dacl | protected, sd):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.LocalFree(sd)


def save_private(path: Path, text: str):
    """Write a file only the current user can read. It is locked down before the text goes in."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path.unlink(missing_ok=True)
        path.write_bytes(b"")
        only_me_windows(path)
        with open(path, "r+b") as f:          # keeps the permissions set above
            f.write(text.encode("utf-8"))
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)        # an older file may have been readable by others
            f.write(text.encode("utf-8"))


# ---------- check ----------
def health_url(url: str) -> str:
    """The server's health check, next to its transcription path (behind a proxy prefix too)."""
    u = urllib.parse.urlsplit(url)
    prefix = u.path[: -len(TRANSCRIPTION_PATH)] if u.path.endswith(TRANSCRIPTION_PATH) else ""
    return urllib.parse.urlunsplit((u.scheme, u.netloc, prefix + "/v1/health", "", ""))


def probe_health(cfg: dict, timeout: float = CHECK_TIMEOUT):
    """GET the health check with the key. It carries no upload, so a proxy that refuses the key
    answers 401; with an upload it may close the connection while the upload is still arriving,
    and the 401 is lost (seen on Windows)."""
    headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg.get("api_key") else {}
    with urllib.request.urlopen(urllib.request.Request(health_url(cfg["url"]), headers=headers),
                                timeout=timeout):
        pass


# ---------- what went wrong (the check prints it; the app shows it on its pill and logs it) ----------
NOT_REACHABLE = "Server not reachable"
NOT_TRUSTED = "Certificate not trusted"


def problem(e: Exception, cfg: dict) -> tuple[str, str]:
    """A failed request -> (a few words for the app's pill, what went wrong and what to do)."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 401 and cfg.get("api_key"):
            return "API key refused", ("the server refused the API key (401). Set the right one: "
                                       "python dictate.py setup")
        if e.code == 401:
            return "API key needed", ("the server needs an API key (401). Run python dictate.py setup; at the key "
                                      "question, ? shows where to find it.")
        if e.code == 404:
            return "Wrong server address", (f"the server has no {urllib.parse.urlsplit(cfg['url']).path} (404). "
                                            f"The address should end in {TRANSCRIPTION_PATH}.")
        return f"Server error {e.code}", f"the server answered {e.code} {e.reason}"
    reason = getattr(e, "reason", e)
    if isinstance(reason, ssl.SSLCertVerificationError) and "mismatch" in str(reason).lower():
        return "Wrong certificate name", ("the server's certificate is for another name. Use its full name (with "
                                          "Tailscale, the one ending in .ts.net).")
    if isinstance(reason, ssl.SSLCertVerificationError):
        return NOT_TRUSTED, ("this computer does not trust the server's certificate. With an IP address, the proxy "
                             'uses its own certificate: install its root certificate (docs/security.md, "Pick the '
                             'address").')
    return NOT_REACHABLE, "could not reach the server. Is it running, and is Tailscale (or your VPN) connected?"


def diagnose(e: Exception, cfg: dict, timeout: float = 5) -> tuple[str, str]:
    """For the app, after a request failed: problem(), decided the way the check decides. An upload
    without the right key can look like an unreachable server, because the proxy may close the
    connection before the 401 arrives; then the health check, which has no upload, is asked."""
    pill, advice = problem(e, cfg)
    if pill != NOT_REACHABLE:
        return pill, advice
    try:
        probe_health(cfg, timeout)
    except urllib.error.HTTPError as h:
        if h.code == 401:
            return problem(h, cfg)
    except (urllib.error.URLError, OSError):
        pass
    return pill, advice


def explain(e: Exception, cfg: dict):
    pill, advice = problem(e, cfg)
    warn(advice)
    if pill == NOT_TRUSTED and sys.platform == "darwin":
        note("Python from python.org also needs its certificates once: open "
             "/Applications/Python 3.x/Install Certificates.command")
    elif pill == NOT_REACHABLE:
        reason = getattr(e, "reason", e)
        note(f"{type(reason).__name__}: {reason}")


def check(d) -> int:
    """The health check, then half a second of silence with the app's own settings and request
    code. `d` is the dictate module."""
    for name in ("WHISPER_URL", "WHISPER_API_KEY"):
        if os.environ.get(name, "").strip():
            warn(f"{name} is set in your environment; the app uses it instead of the saved setting")
    quiet = logging.getLogger("dictate")                 # its own http:// warning would repeat the one below
    if not quiet.handlers:
        quiet.addHandler(logging.NullHandler())
    try:
        cfg = d.load_settings(SimpleNamespace(default_hotkey="", default_slow_apps={}))
    except SystemExit:
        warn(f"no server address saved ({d.CONFIG_DIR / 'url'}): run python dictate.py setup")
        return 1
    step(f"Checking {cfg['url']}")
    note(f"API key: {'saved, %d characters' % len(cfg['api_key']) if cfg['api_key'] else 'none'}")
    if cfg["api_key"] and not d.plain_http_is_local(cfg["url"]):
        warn("the API key travels unencrypted over http://: use the proxy's https:// address")
    try:
        probe_health(cfg)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            explain(e, cfg)
            return 1
        # Anything else (a server still loading its model answers 503): the request below says more
    except (urllib.error.URLError, OSError) as e:
        explain(e, cfg)
        return 1
    t0 = time.monotonic()
    try:
        d.clean(d.transcribe(cfg, d.to_wav(bytes(d.RATE)), timeout=CHECK_TIMEOUT))   # 0.5 s of 16-bit silence
    except (urllib.error.URLError, OSError) as e:
        explain(e, cfg)
        return 1
    note(f"OK: the server answered ({time.monotonic() - t0:.2f} s)")
    return 0


# ---------- setup ----------
def setup(argv: list[str], d, ask: Callable[[str], str] = input,
          ask_secret: Callable[[str], str] = getpass.getpass, interactive: bool | None = None,
          lookup: Callable[[str], str | None] = tailscale_name, local: Callable[[], bool] = local_server) -> int:
    ap = argparse.ArgumentParser(prog="dictate.py setup",
                                 description="Save the server address and API key, then check the server.")
    ap.add_argument("--url", metavar="ADDRESS", help="server address; asked if missing")
    key_args = ap.add_mutually_exclusive_group()
    key_args.add_argument("--api-key-file", metavar="FILE", help="read the API key from this file")
    key_args.add_argument("--no-api-key", action="store_true", help="the server needs no key: remove a saved one")
    ap.add_argument("--keep-saved", action="store_true",
                    help="with an address already saved and no new one given, ask nothing and only check")
    a = ap.parse_args(argv)
    if interactive is None:
        interactive = sys.stdin is not None and sys.stdin.isatty()
    url_file, key_file = d.CONFIG_DIR / "url", d.CONFIG_DIR / "api_key"

    # The address
    saved = d.first_line(url_file)
    if a.keep_saved and saved and not (a.url or a.api_key_file or a.no_api_key):
        step("Keeping the saved address and key. To change them: python dictate.py setup")
        return check(d)
    address = a.url
    if not address:
        if interactive:
            address = ask_address(saved, ask, local)
        elif saved:
            address = saved
        else:
            warn("no server address: give one with --url ADDRESS")
            return 2
    url, expanded = server_url(address, lookup)
    if expanded:
        note(f"Tailscale machine {address.strip().split('/')[0].split(':')[0]} is {expanded}")
    d.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    url_file.write_text(url + "\n", encoding="utf-8", newline="\n")
    step(f"Server: {url}")

    # The key: never shown, readable only by you
    if a.no_api_key:
        if key_file.exists():
            key_file.unlink()
            step("Removed the saved API key")
        else:
            step("No API key")
    else:
        key = ""
        if a.api_key_file:
            f = Path(a.api_key_file)
            if not f.is_file():
                warn(f"API key file not found: {f}")
                return 2
            key = "".join(d.first_line(f).lstrip("\ufeff").split())   # Windows editors may add a BOM
        elif interactive:
            key = ask_key(key_file.exists(), url, ask_secret)
        if key:
            save_private(key_file, key + "\n")
            step(f"API key saved to {key_file} ({len(key)} characters, only you can read it)")
        elif key_file.exists():
            step(f"Keeping the saved API key ({key_file})")
        else:
            step("No API key")
        key = ""
    return check(d)


def main(args: list[str], d) -> int:
    try:
        if args[0] == "setup":
            return setup(args[1:], d)
        if len(args) > 1:
            print("usage: python dictate.py check", file=sys.stderr)
            return 2
        return check(d)
    except (KeyboardInterrupt, EOFError):
        print(flush=True)
        warn("stopped; nothing more was changed")
        return 2
