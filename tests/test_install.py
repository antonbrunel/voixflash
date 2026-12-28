"""L'installateur, dans un faux dossier personnel. launchctl et uv sont remplacés : le vrai
service n'est jamais touché, et rien n'est téléchargé."""

import os
import plistlib
import shutil
import subprocess
import sys

import pytest

from voixflash import config

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LAUNCHCTL = """#!/bin/bash
echo "$1" >> "$HOME/launchctl.txt"
APP="$HOME/Library/Application Support/VoixFlash"
case "$1" in
  print) [ -f "$HOME/running" ] && echo "state = running" ;;
  bootout) rm "$HOME/running" ;;
  bootstrap)
    refusals="$(cat "$HOME/refusals" 2>/dev/null || echo 0)"
    if [ "$refusals" -gt 0 ]; then echo $((refusals - 1)) > "$HOME/refusals"; exit 5; fi
    if grep -q BROKEN "$APP/voixflash/app.py" 2>/dev/null; then exit 0; fi
    touch "$HOME/running"
    # Comme l'app au démarrage : un gros journal est raccourci.
    echo "démarré (modèle" > "$APP/voixflash.log"
    echo "1.7.0" > "$APP/demarre" ;;
esac
"""


class Install:
    def __init__(self, root):
        self.home, self.source, self.shims = root / "home", root / "source", root / "bin"
        self.app = self.home / "Library/Application Support/VoixFlash"
        self.plist = self.home / "Library/LaunchAgents/com.voixflash.agent.plist"
        for path in (self.app / "venv/bin", self.plist.parent, self.source, self.shims):
            path.mkdir(parents=True)
        self.shim("launchctl", LAUNCHCTL)
        self.shim("uv", "#!/bin/bash\ncat > /dev/null < /dev/null\n")
        (self.app / "venv/bin/python").symlink_to(sys.executable)
        shutil.copy(os.path.join(REPO, "install.command"), self.source)
        (self.source / "uv.lock").touch()
        self.package(self.source / "voixflash", "nouvelle")

    def shim(self, name, script):
        path = self.shims / name
        path.write_text(script)
        path.chmod(0o755)

    def package(self, path, content):
        path.mkdir()
        for name in ("__init__", "__main__", "engine"):
            (path / f"{name}.py").touch()
        (path / "app.py").write_text(f"# {content}\n")

    def previous(self):
        """Une version déjà installée, avec son démarrage automatique."""
        self.package(self.app / "voixflash", "ancienne")
        self.plist.write_text("ancien plist")

    def run(self):
        path = f"{self.shims}:/usr/bin:/bin:/usr/sbin:/sbin"
        assert shutil.which("launchctl", path=path) == str(self.shims / "launchctl")
        return subprocess.run(
            ["/bin/bash", str(self.source / "install.command")], stdin=subprocess.DEVNULL,
            env={"HOME": str(self.home), "PATH": path, "VOIXFLASH_START_WAIT": "2"},
            capture_output=True, text=True, timeout=60, check=False)

    @property
    def version(self):
        return (self.app / "voixflash/app.py").read_text()


@pytest.fixture
def install(tmp_path):
    return Install(tmp_path)


def test_witness_is_the_file_the_app_writes(install):
    script = (install.source / "install.command").read_text()
    assert f'STARTED="$APP_DIR/{os.path.basename(config.STARTED_PATH)}"' in script


def test_update_with_a_long_log_is_a_success(install):
    install.previous()
    (install.app / "voixflash.py").write_text("# 1.6")
    (install.app / "voixflash.log").write_text("ligne\n" * 500_000)
    result = install.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "nouvelle" in install.version
    with open(install.plist, "rb") as f:
        assert plistlib.load(f)["ProgramArguments"][1:] == ["-m", "voixflash"]
    assert sorted(os.listdir(install.app)) == ["demarre", "venv", "voixflash", "voixflash.log"]


def test_launchd_is_asked_again(install):
    (install.home / "refusals").write_text("2")
    assert install.run().returncode == 0


def test_version_that_does_not_start_gives_way_to_the_previous_one(install):
    install.previous()
    (install.source / "voixflash/app.py").write_text("# BROKEN")
    result = install.run()
    assert result.returncode == 1
    assert "n'a pas démarré" in result.stdout and "remise en service" in result.stdout
    assert "internet" not in result.stdout
    assert "ancienne" in install.version and install.plist.read_text() == "ancien plist"
    assert (install.home / "running").exists()


def test_failed_copy_leaves_the_running_version_alone(install):
    install.previous()
    (install.home / "running").touch()
    unreadable = install.source / "voixflash/app.py"
    unreadable.chmod(0)
    result = install.run()
    assert result.returncode != 0
    assert "place sur le disque" in result.stdout and "internet" not in result.stdout
    assert "ancienne" in install.version
    assert not (install.home / "launchctl.txt").exists()       # jamais arrêtée


def test_failed_first_install_leaves_nothing_running(install):
    (install.source / "voixflash/app.py").write_text("# BROKEN")
    assert install.run().returncode == 1
    assert not install.plist.exists() and not (install.app / "voixflash").exists()
