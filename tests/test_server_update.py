"""server/whisper-server-update against a stand-in server: installed server files in temporary
folders, whispercpp-extras releases on a stand-in GitHub (bundles made from this repo's script),
and stand-ins for curl (GitHub and the health page), systemctl and whisper-build. Linux only: the
script is for systemd servers and uses GNU tools."""
import datetime
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time

import pytest

import fakes

pytestmark = pytest.mark.skipif(not (sys.platform.startswith("linux") and shutil.which("bash")),
                                reason="needs Linux and bash")

SCRIPT = fakes.ROOT / "server" / "whisper-server-update"

# Builds into $WHISPER_ROOT/<tag>; FAKE_BROKEN makes a build whose health page never answers.
FAKE_BUILD = """#!/bin/bash
echo "whisper-build $*" >> "$FAKE_LOG"
[ "${2:-}" = --check ] && exit 0
mkdir -p "$WHISPER_ROOT/$1/bin"
touch "$WHISPER_ROOT/$1/bin/whisper-server"
chmod +x "$WHISPER_ROOT/$1/bin/whisper-server"
echo "whisper.cpp $1, test build" > "$WHISPER_ROOT/$1/BUILD-INFO"
if [ -n "${FAKE_BROKEN:-}" ]; then touch "$WHISPER_ROOT/$1/BROKEN"; fi
"""
# GitHub: whispercpp-extras releases from $FAKE_DIR/extras, whisper.cpp releases from the json files.
# The health page of a broken build fails at once, or with FAKE_HANG takes connections but never
# answers, so curl gives up after its --max-time.
FAKE_CURL = """#!/bin/bash
out="" prev="" max=""
for a; do [ "$prev" = -o ] && out=$a; [ "$prev" = --max-time ] && max=$a; prev=$a; url=$a; done
echo "curl $url" >> "$FAKE_LOG"
case "$url" in https://*) [ -z "${FAKE_OFFLINE:-}" ] || exit 6 ;; esac
case "$url" in
  */repos/slugb0t/whispercpp-extras/releases/latest) cat "$FAKE_DIR/extras/latest.json" ;;
  */repos/slugb0t/whispercpp-extras/releases/tags/*) cat "$FAKE_DIR/extras/${url##*/}.json" ;;
  */slugb0t/whispercpp-extras/releases/download/*) cp "$FAKE_DIR/extras/${url#*/releases/download/}" "$out" ;;
  */repos/ggml-org/whisper.cpp/releases/latest) cat "$FAKE_DIR/whisper-latest.json" ;;
  */repos/ggml-org/whisper.cpp/releases/tags/*) sed "s/TAG/${url##*/}/" "$FAKE_DIR/whisper-tagged.json" ;;
  */v1/health)
    if [ -e "$(readlink -f "$WHISPER_ROOT/current")/BROKEN" ]; then
      if [ -n "${FAKE_HANG:-}" ]; then sleep "${max:-0}"; exit 28; fi
      exit 22
    fi
    echo '{"status":"ok"}' ;;
  *) exit 6 ;;
esac
"""
# FAKE_RELOAD_FAILS: systemd cannot reload its unit files.
FAKE_SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "$FAKE_LOG"
if [ "$1" = daemon-reload ] && [ -n "${FAKE_RELOAD_FAILS:-}" ]; then exit 1; fi
"""
# The clock stays on one second for the first two backup folder names, then moves on to the next.
FAKE_DATE = """#!/bin/bash
[ "$*" = +%Y%m%d-%H%M%S ] || exec REAL_DATE "$@"
echo name >> "$FAKE_DIR/names"
if [ "$(wc -l < "$FAKE_DIR/names")" -le 2 ]; then echo 20261218-120000; else echo 20261218-120001; fi
"""
SERVICE = "[Service]\nExecStart=/opt/whisper.cpp/current/bin/whisper-server\n"
ENV_EXAMPLE = "WHISPER_HOST=127.0.0.1\nWHISPER_PORT=8080\nWHISPER_PROMPT=Example words\n"
ENV_FILE = "WHISPER_HOST=127.0.0.1\nWHISPER_PORT=8080\nWHISPER_PROMPT=Private words, never shown\n"
SCRIPTS = ("whisper-server-update", "whisper-build", "whisper-model-fetch", "whisper-update-check")


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    path.chmod(mode)


def vkey(tag):
    return tuple(int(n) for n in tag[1:].split("."))


def published(days_old):
    when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_old)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def changelog(history):
    """Sections for the releases in history (newest first), then the link list, as in CHANGELOG.md."""
    parts = ["# Changelog\n\n## [Unreleased]\n\n"]
    parts += [f"## [{t[1:]}] - 2026-12-01\n\n### Added\n\n- Change in {t[1:]}.\n\n" for t in history]
    parts += [f"[{t[1:]}]: https://example.com/{t}\n" for t in history]
    return "".join(parts)


def tree(whisper="v1.9.5", history=("v0.1.0",), files=None):
    """The files of a copy of the repo, as {path: text}."""
    t = {"server/whisper-server-update": SCRIPT.read_bytes().decode(),
         "server/whisper-build": FAKE_BUILD,
         "server/whisper-model-fetch": "#!/bin/bash\necho fetch\n",
         "server/whisper-update-check": "#!/bin/bash\necho check\n",
         "server/whisper-server.service": SERVICE,
         "server/whisper-server.env.example": ENV_EXAMPLE,
         "WHISPER_CPP_VERSION": whisper + "\n",
         "CHANGELOG.md": changelog(history)}
    t.update(files or {})
    return t


class Server:
    """A server set up from release v0.1.0 (whisper.cpp v1.9.5), and GitHub with that release."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.root, self.sbin = tmp / "opt", tmp / "sbin"
        self.unit, self.env_file = tmp / "systemd" / "whisper-server.service", tmp / "whisper-server"
        self.backups, self.release_file = tmp / "backups", tmp / "state" / "release"
        self.fake, self.log, self.tmpdir = tmp / "fake", tmp / "calls.log", tmp / "tmpdir"
        self.released = []

        installed = tree()
        for name in SCRIPTS:
            write(self.sbin / name, installed[f"server/{name}"], 0o755)
        write(self.unit, SERVICE)
        write(self.env_file, ENV_FILE)
        write(self.release_file, "v0.1.0\n")
        self.build("v1.9.5")
        (self.root / "current").symlink_to(self.root / "v1.9.5")
        self.tmpdir.mkdir()

        write(self.fake / "bin" / "curl", FAKE_CURL, 0o755)
        write(self.fake / "bin" / "systemctl", FAKE_SYSTEMCTL, 0o755)
        self.release("v0.1.0")
        self.whisper_latest("v1.9.5")
        self.whisper_tagged(days_old=30)

    def build(self, tag):
        write(self.root / tag / "bin" / "whisper-server", "", 0o755)
        write(self.root / tag / "BUILD-INFO", f"whisper.cpp {tag}, test build\n")

    def switch(self, tag):
        (self.root / "current").unlink()
        (self.root / "current").symlink_to(self.root / tag)

    def release(self, tag, whisper="v1.9.5", files=None, latest=True, days_old=2):
        """Publishes a whispercpp-extras release: its json, the bundle and SHA256SUMS."""
        self.released.append(tag)
        history = sorted((t for t in set(self.released) if vkey(t) <= vkey(tag)), key=vkey, reverse=True)
        name = f"whispercpp-extras-{tag[1:]}.tar.gz"
        folder = self.fake / "extras" / tag
        folder.mkdir(parents=True)
        with tarfile.open(folder / name, "w:gz") as tar:
            for path, text in sorted(tree(whisper, history, files).items()):
                data = text.encode()
                info = tarfile.TarInfo(f"whispercpp-extras-{tag[1:]}/{path}")
                info.size, info.mode = len(data), 0o755 if path.startswith("server/whisper-") else 0o644
                tar.addfile(info, io.BytesIO(data))
        digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        write(folder / "SHA256SUMS", f"{digest}  {name}\n")
        release = json.dumps({"tag_name": tag, "published_at": published(days_old),
                              "body": 'Notes with "quotes" and a "tag_name": "v9.9.9" in them'})
        write(self.fake / "extras" / f"{tag}.json", release)
        if latest:
            write(self.fake / "extras" / "latest.json", release)

    def whisper_latest(self, tag, days_old=30):
        write(self.fake / "whisper-latest.json", json.dumps({"tag_name": tag, "published_at": published(days_old)}))

    def whisper_tagged(self, days_old):
        write(self.fake / "whisper-tagged.json", json.dumps({"tag_name": "TAG", "published_at": published(days_old)}))

    def run(self, *args, answers="", **env):
        full = {**os.environ, "PATH": f"{self.fake / 'bin'}:{os.environ['PATH']}", "TMPDIR": str(self.tmpdir),
                "WHISPER_ROOT": str(self.root), "WHISPER_SBIN": str(self.sbin), "WHISPER_UNIT": str(self.unit),
                "WHISPER_ENV_FILE": str(self.env_file), "WHISPER_BACKUPS": str(self.backups),
                "WHISPER_RELEASE_FILE": str(self.release_file), "WHISPER_HEALTH_WAIT": "2",
                "FAKE_DIR": str(self.fake), "FAKE_LOG": str(self.log), **env}
        return subprocess.run(["bash", str(self.sbin / "whisper-server-update"), *args], input=answers,
                              capture_output=True, text=True, env=full, timeout=60)

    def calls(self, prefix=""):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [c for c in lines if c.startswith(prefix)]

    def current(self):
        return os.path.basename(os.readlink(self.root / "current"))

    def installed_release(self):
        return self.release_file.read_text().strip()


@pytest.fixture
def srv(tmp_path):
    return Server(tmp_path)


def ok(r):
    assert r.returncode == 0, r.stdout + r.stderr


def test_nothing_to_do(srv):
    r = srv.run()
    ok(r)
    assert "Up to date: v0.1.0" in r.stdout
    assert "The installed files match release v0.1.0" in r.stdout
    assert "Up to date: v1.9.5" in r.stdout
    assert "Newer whisper.cpp" not in r.stdout
    assert "Nothing changed that needs a restart" in r.stdout
    assert not srv.calls("systemctl")
    assert not list(srv.tmpdir.iterdir())                    # the download is cleaned up


def test_refuses_without_a_systemd_server(srv):
    srv.unit.unlink()
    r = srv.run()
    assert r.returncode == 1
    assert "docker compose up -d" in r.stderr


@pytest.mark.parametrize("args, message", [
    (["--release", "latest"], "latest is not a release tag"),
    (["--whisper", "v1.9"], "v1.9 is not a release tag"),
    (["--whisper"], "--whisper needs a value"),
    (["--from", "/nowhere"], "/nowhere is not the server folder"),
    (["v1.9.7"], "unknown argument v1.9.7"),
])
def test_checks_its_arguments(srv, args, message):
    r = srv.run(*args)
    assert r.returncode == 1
    assert message in r.stderr
    assert not srv.calls()


def test_help(srv):
    r = srv.run("--help")
    ok(r)
    assert "Usage:  whisper-server-update" in r.stdout
    assert not srv.calls()


def test_installs_a_new_release(srv):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert "Release:   v0.2.0" in r.stdout and "matches its SHA256SUMS" in r.stdout
    assert "What changed since v0.1.0:" in r.stdout
    assert "Change in 0.2.0." in r.stdout and "Change in 0.1.0." not in r.stdout
    assert "+Environment=NEW=1" in r.stdout
    assert srv.unit.read_text() == SERVICE + "Environment=NEW=1\n"
    backup, = srv.backups.iterdir()
    assert (backup / "whisper-server.service").read_text() == SERVICE
    assert srv.calls().count("systemctl daemon-reload") == 1
    assert srv.calls().count("systemctl restart whisper-server") == 1
    assert 'whisper-server is up: {"status":"ok"}' in r.stdout
    assert srv.installed_release() == "v0.2.0"
    assert "to go back: whisper-server-update --release v0.1.0" in r.stdout
    assert not list(srv.tmpdir.iterdir())


def test_runs_the_release_copy_of_itself(srv):
    new = SCRIPT.read_text().replace("set -euo pipefail\n", 'set -euo pipefail\necho "NEW $((1 + 1)) COPY"\n', 1)
    srv.release("v0.2.0", files={"server/whisper-server-update": new})
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert r.stdout.count("NEW 2 COPY") == 1                 # the diff of step 2 shows the line, not its output
    assert r.stdout.count("== 1.") == 1 and r.stdout.count("== 2.") == 1
    assert (srv.sbin / "whisper-server-update").read_text() == new
    assert srv.installed_release() == "v0.2.0"


@pytest.mark.parametrize("sums", ["0" * 64 + "  whispercpp-extras-0.2.0.tar.gz\n",
                                  "0" * 64 + "  something-else.tar.gz\n"])
def test_a_download_that_does_not_match_changes_nothing(srv, sums):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    write(srv.fake / "extras" / "v0.2.0" / "SHA256SUMS", sums)
    r = srv.run(answers="y\ny\n")
    assert r.returncode == 1
    assert "does not match the SHA256SUMS of release v0.2.0" in r.stderr
    assert srv.unit.read_text() == SERVICE
    assert not srv.backups.exists()
    assert srv.installed_release() == "v0.1.0"
    assert not srv.calls("systemctl")
    assert not list(srv.tmpdir.iterdir())


def test_declining_the_release_changes_nothing(srv):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    r = srv.run(answers="n\n")
    ok(r)
    assert "Staying on v0.1.0" in r.stdout
    assert "Skipped: no release to compare with" in r.stdout
    assert srv.unit.read_text() == SERVICE
    assert srv.installed_release() == "v0.1.0"
    assert not srv.calls("systemctl")


def test_declined_files_stay_and_the_release_is_offered_again(srv):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    r = srv.run(answers="y\nn\n")
    ok(r)
    assert "Not installed; the next run offers v0.2.0 again" in r.stdout
    assert srv.unit.read_text() == SERVICE
    assert not srv.backups.exists()
    assert srv.installed_release() == "v0.1.0"


def test_shows_a_file_changed_by_hand(srv):
    write(srv.unit, SERVICE + "# my own change\n")
    r = srv.run(answers="n\n")
    ok(r)
    assert "-# my own change" in r.stdout
    assert srv.unit.read_text() == SERVICE + "# my own change\n"
    assert not srv.backups.exists()


def test_shows_every_change_since_the_installed_release(srv):
    srv.release("v0.2.0", latest=False)
    srv.release("v0.3.0")
    r = srv.run(answers="n\n")
    ok(r)
    assert "Change in 0.3.0." in r.stdout and "Change in 0.2.0." in r.stdout
    assert "Change in 0.1.0." not in r.stdout
    assert "https://example.com" not in r.stdout             # stops before the link list


def test_a_first_run_shows_the_newest_release_only(srv):
    srv.release_file.unlink()
    srv.release("v0.2.0")
    r = srv.run(answers="y\n")
    ok(r)
    assert "Installed: unknown" in r.stdout and "What is new in it:" in r.stdout
    assert "Change in 0.2.0." in r.stdout and "Change in 0.1.0." not in r.stdout
    assert srv.installed_release() == "v0.2.0"               # the files already matched


def test_names_missing_settings_without_values(srv):
    srv.release("v0.2.0", files={"server/whisper-server.env.example": ENV_EXAMPLE + "WHISPER_NEW=some-value\n"})
    r = srv.run(answers="y\n")
    ok(r)
    assert "has: WHISPER_NEW\n" in r.stdout
    assert "add it now" not in r.stdout                      # no new service file that could need it
    assert "some-value" not in r.stdout + r.stderr
    assert "Private words" not in r.stdout + r.stderr
    assert srv.env_file.read_text() == ENV_FILE


def test_asks_for_new_settings_before_a_new_service_file(srv):
    srv.release("v0.2.0", files={"server/whisper-server.env.example": ENV_EXAMPLE + "WHISPER_NEW=some-value\n",
                                 "server/whisper-server.service": SERVICE + "Environment=X=${WHISPER_NEW}\n"})
    r = srv.run(answers="y\nn\n")
    ok(r)
    assert "add it now" in r.stdout


def test_builds_the_whisper_release_it_was_tested_with(srv):
    srv.release("v0.2.0", whisper="v1.9.6")
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert "Tested:     whispercpp-extras v0.2.0 was tested with it" in r.stdout
    assert "https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.6" in r.stdout
    assert "issues?q=is%3Aissue+v1.9.6" in r.stdout
    assert srv.calls("whisper-build") == ["whisper-build v1.9.6 --check", "whisper-build v1.9.6"]
    assert srv.current() == "v1.9.6"
    assert "systemctl restart whisper-server" in srv.calls()
    assert f"ln -sfn {srv.root / 'v1.9.5'} {srv.root / 'current'}" in r.stdout    # how to go back
    assert srv.installed_release() == "v0.2.0"


def test_declining_the_build_keeps_the_old_one(srv):
    srv.release("v0.2.0", whisper="v1.9.6")
    r = srv.run(answers="y\nn\n")
    ok(r)
    assert "Staying on v1.9.5" in r.stdout
    assert srv.current() == "v1.9.5"
    assert not srv.calls("whisper-build") and not srv.calls("systemctl")
    assert srv.installed_release() == "v0.2.0"               # its files are in; the next run offers the build again


def test_never_goes_back_to_an_older_whisper_by_itself(srv):
    srv.build("v1.9.7")
    srv.switch("v1.9.7")
    srv.release("v0.2.0", whisper="v1.9.6")
    r = srv.run(answers="y\n")
    ok(r)
    assert "Keeping v1.9.7: it is newer than v1.9.6" in r.stdout
    assert srv.current() == "v1.9.7"
    assert not srv.calls("whisper-build")


def test_tries_a_whisper_release_given_by_name(srv):
    srv.whisper_tagged(days_old=3)
    r = srv.run("--whisper", "v1.9.7", answers="y\n")
    ok(r)
    assert "Tested:     no, whispercpp-extras v0.1.0 was tested with v1.9.5" in r.stdout
    assert "only 3 days old" in r.stdout
    assert srv.calls("whisper-build") == ["whisper-build v1.9.7 --check", "whisper-build v1.9.7"]
    assert srv.current() == "v1.9.7"


def test_mentions_a_newer_whisper_release_without_building_it(srv):
    srv.whisper_latest("v1.9.7")
    r = srv.run()
    ok(r)
    assert "Newer whisper.cpp release: v1.9.7. To review and try it: whisper-server-update --whisper v1.9.7" in r.stdout
    assert srv.current() == "v1.9.5"
    assert not srv.calls("whisper-build")


def test_switches_to_a_build_already_on_disk(srv):
    srv.release("v0.2.0", whisper="v1.9.6")
    srv.build("v1.9.6")
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert "Already built: whisper.cpp v1.9.6, test build" in r.stdout
    assert srv.current() == "v1.9.6"
    assert not srv.calls("whisper-build")


def test_puts_the_old_version_back_when_the_new_one_fails(srv):
    srv.release("v0.2.0", whisper="v1.9.6",
                files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    r = srv.run(answers="y\ny\ny\n", FAKE_BROKEN="1")
    assert r.returncode == 1
    assert srv.current() == "v1.9.5"
    assert srv.unit.read_text() == SERVICE
    assert "The old version is running again" in r.stdout
    assert "journalctl -u whisper-server" in r.stdout
    assert srv.calls().count("systemctl restart whisper-server") == 2
    assert srv.installed_release() == "v0.1.0"               # so the next run offers v0.2.0 again
    assert not list(srv.tmpdir.iterdir())


def test_puts_every_replaced_file_back_when_the_new_one_fails(srv):
    (srv.sbin / "whisper-update-check").unlink()             # a file the server did not have yet
    srv.release("v0.2.0", whisper="v1.9.6",
                files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n",
                       "server/whisper-model-fetch": "#!/bin/bash\necho fetch v2\n"})
    old_fetch = (srv.sbin / "whisper-model-fetch").read_text()
    r = srv.run(answers="y\ny\ny\n", FAKE_BROKEN="1")
    assert r.returncode == 1
    assert (srv.sbin / "whisper-model-fetch").read_text() == old_fetch
    assert os.access(srv.sbin / "whisper-model-fetch", os.X_OK)
    assert srv.unit.read_text() == SERVICE
    assert (srv.sbin / "whisper-update-check").exists()      # no old copy to put back, so it stays
    assert f"{srv.sbin / 'whisper-model-fetch'} is the old one again" in r.stdout
    assert srv.calls().count("systemctl daemon-reload") == 2
    assert srv.installed_release() == "v0.1.0"


def test_stops_waiting_for_a_health_page_that_never_answers(srv):
    srv.release("v0.2.0", whisper="v1.9.6")
    start = time.monotonic()
    r = srv.run(answers="y\ny\n", FAKE_BROKEN="1", FAKE_HANG="1", WHISPER_HEALTH_WAIT="3")
    took = time.monotonic() - start
    assert r.returncode == 1
    assert "did not answer its health page within 3 seconds" in r.stdout
    assert srv.current() == "v1.9.5"
    assert "The old version is running again" in r.stdout
    assert took < 10, f"took {took:.1f} s"                    # 5 s per try plus 1 s between tries would be 18 s


def test_a_second_run_at_the_same_time_changes_nothing(srv):
    srv.release("v0.2.0", whisper="v1.9.6",
                files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    import fcntl                                             # Linux only, like this whole file
    with open(srv.release_file.parent / "update.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = srv.run(answers="y\ny\ny\n")
    assert r.returncode == 1
    assert "another run is going on" in r.stderr
    assert not srv.calls()
    assert srv.unit.read_text() == SERVICE and srv.current() == "v1.9.5"
    assert not srv.backups.exists()


def test_the_release_copy_runs_under_the_lock_of_the_first_run(srv):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert "another run" not in r.stdout + r.stderr
    assert srv.installed_release() == "v0.2.0"
    import fcntl
    with open(srv.release_file.parent / "update.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)      # free again once the run has ended


def test_puts_the_old_files_back_when_systemd_cannot_reload(srv):
    srv.release("v0.2.0", whisper="v1.9.6",
                files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n",
                       "server/whisper-model-fetch": "#!/bin/bash\necho fetch v2\n"})
    old_fetch = (srv.sbin / "whisper-model-fetch").read_text()
    r = srv.run(answers="y\ny\ny\n", FAKE_RELOAD_FAILS="1")
    assert r.returncode == 1
    assert "systemd could not load the new service file" in r.stdout
    assert srv.unit.read_text() == SERVICE
    assert (srv.sbin / "whisper-model-fetch").read_text() == old_fetch
    assert srv.current() == "v1.9.5"
    assert not srv.calls("whisper-build") and not srv.calls("systemctl restart")
    assert srv.installed_release() == "v0.1.0"
    assert not list(srv.tmpdir.iterdir())


def test_keeps_the_backups_of_a_run_in_the_same_second(srv):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    write(srv.fake / "bin" / "date", FAKE_DATE.replace("REAL_DATE", shutil.which("date")), 0o755)
    earlier, new = srv.backups / "20261218-120000", srv.backups / "20261218-120001"
    write(earlier / "whisper-server.service", "an earlier run's copy\n")
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert (earlier / "whisper-server.service").read_text() == "an earlier run's copy\n"
    assert (new / "whisper-server.service").read_text() == SERVICE
    assert set(srv.backups.iterdir()) == {earlier, new}


def test_goes_back_to_an_older_release(srv):
    srv.release("v0.2.0", files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"})
    write(srv.unit, SERVICE + "Environment=NEW=1\n")
    write(srv.release_file, "v0.2.0\n")
    r = srv.run("--release", "v0.1.0", answers="y\ny\n")
    ok(r)
    assert srv.calls("curl https://api.github.com/repos/slugb0t/whispercpp-extras/releases/tags/v0.1.0")
    assert "It is older than the installed v0.2.0" in r.stdout
    assert "-Environment=NEW=1" in r.stdout
    assert srv.unit.read_text() == SERVICE
    assert srv.installed_release() == "v0.1.0"


def test_uses_the_files_of_a_folder(srv):
    for path, text in tree(files={"server/whisper-server.service": SERVICE + "Environment=NEW=1\n"}).items():
        write(srv.tmp / "clone" / path, text)
    r = srv.run("--from", str(srv.tmp / "clone" / "server"), answers="y\n")
    ok(r)
    assert "Using the server files in" in r.stdout
    assert not [c for c in srv.calls("curl") if "whispercpp-extras" in c]
    assert srv.unit.read_text() == SERVICE + "Environment=NEW=1\n"
    assert srv.installed_release() == "v0.1.0"               # a folder is no release


def test_goes_on_when_github_cannot_be_reached(srv):
    r = srv.run(FAKE_OFFLINE="1")
    ok(r)
    assert "Could not get the newest release from GitHub" in r.stdout
    assert "Installed: v1.9.5" in r.stdout
    assert srv.current() == "v1.9.5"
    assert not srv.calls("systemctl")


def test_works_without_a_settings_file(srv):
    srv.env_file.unlink()
    srv.release("v0.2.0", whisper="v1.9.6")
    r = srv.run(answers="y\ny\n")
    ok(r)
    assert srv.current() == "v1.9.6"
