import os
import pathlib
import shutil
import subprocess
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
CLEAN_LOCKS = DEPLOY / "clean-profile-locks.sh"
ENTRYPOINT = DEPLOY / "docker-entrypoint.sh"
OWNER_LOCK = ".ronc-profile-owner.lock"
STAGING_DIR = ".ronc-staged-deletes-internal-do-not-use-as-profile-name-reserved"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("sh") is None,
    reason="Docker entrypoint and lock cleanup run as POSIX shell scripts",
)


def _run_cleanup(*args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(CLEAN_LOCKS), *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_cleanup_removes_only_stale_runtime_links(tmp_path):
    root = tmp_path / "data" / "camoufox_data"
    profile = root / "profile with space"
    default = profile / "Default"
    default.mkdir(parents=True)
    (default / "Preferences").write_text('{"keep": true}', encoding="utf-8")
    (default / "SingletonLock").symlink_to("nested-link-must-stay")
    (profile / "prefs.js").write_text("keep firefox prefs", encoding="utf-8")
    (profile / "compatibility.ini").write_text("keep browser version", encoding="utf-8")
    parentlock = profile / ".parentlock"
    parentlock.write_text("persistent native lock", encoding="utf-8")
    socket_target = tmp_path / "outside.socket"
    socket_target.write_bytes(b"do not delete this target")

    (profile / "SingletonLock").symlink_to("old-pod-host-3542")
    (profile / "SingletonCookie").symlink_to("1234567890")
    (profile / "SingletonSocket").symlink_to(socket_target)
    (profile / "lock").symlink_to("old-pod-host:+3542")

    hidden = root / ".hidden-profile"
    hidden.mkdir()
    (hidden / "SingletonLock").symlink_to("old-host-42")

    # Regular files/directories and persistent native locks are not stale links.
    regular = root / "regular-files"
    regular.mkdir()
    (regular / "SingletonCookie").write_text("not a symlink", encoding="utf-8")
    (regular / "lock").write_text("not a symlink", encoding="utf-8")
    (regular / "SingletonLock").mkdir()
    (regular / ".parentlock").write_text("keep", encoding="utf-8")
    (regular / "prefs.js").write_text("keep", encoding="utf-8")

    symlinked_parentlock = root / "symlinked-parentlock"
    symlinked_parentlock.mkdir()
    (symlinked_parentlock / ".parentlock").symlink_to(socket_target)

    # Interrupted transactions are owned by the application, not by this sweep.
    protected = [
        root / STAGING_DIR / "slot",
        root / ".deleting_0123456789abcdef0123456789abcdef",
        root / ".renaming_0123456789abcdef0123456789abcdef.json",
        root / ".importing_0123456789abcdef0123456789abcdef.json",
        root / ".import_abcdef12",
    ]
    for directory in protected:
        directory.mkdir(parents=True)
        (directory / "SingletonLock").symlink_to("transaction-marker")
        (directory / "lock").symlink_to("transaction-marker")

    # A symlinked profile directory is never followed by the cleaner.
    outside_profile = tmp_path / "elsewhere"
    outside_profile.mkdir()
    (outside_profile / "SingletonLock").symlink_to("outside-marker")
    (outside_profile / "lock").symlink_to("outside-marker")
    linked_profile = root / "linked-profile"
    linked_profile.symlink_to(outside_profile, target_is_directory=True)

    result = _run_cleanup(root)
    assert result.returncode == 0, result.stderr
    assert "old-pod-host-3542" in result.stdout
    assert f"removed {profile}/SingletonLock -> old-pod-host-3542" in result.stdout
    assert f"removed {profile}/SingletonCookie -> 1234567890" in result.stdout
    assert f"removed {profile}/SingletonSocket -> {socket_target}" in result.stdout
    assert f"removed {profile}/lock -> old-pod-host:+3542" in result.stdout
    assert "removed 5 -> " not in result.stdout
    assert "(5 removed)" in result.stdout
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lock"):
        assert not (profile / name).exists() and not (profile / name).is_symlink()
    assert not (hidden / "SingletonLock").is_symlink()

    # None of the profile data, targets, or non-runtime artifacts changed.
    assert (default / "Preferences").read_text(encoding="utf-8") == '{"keep": true}'
    assert (default / "SingletonLock").readlink() == pathlib.Path("nested-link-must-stay")
    assert (profile / "prefs.js").read_text(encoding="utf-8") == "keep firefox prefs"
    assert (profile / "compatibility.ini").read_text(encoding="utf-8") == "keep browser version"
    assert parentlock.read_text(encoding="utf-8") == "persistent native lock"
    assert socket_target.read_bytes() == b"do not delete this target"
    assert (regular / "SingletonCookie").read_text(encoding="utf-8") == "not a symlink"
    assert (regular / "lock").read_text(encoding="utf-8") == "not a symlink"
    assert (regular / "SingletonLock").is_dir()
    assert (regular / ".parentlock").read_text(encoding="utf-8") == "keep"
    assert (symlinked_parentlock / ".parentlock").is_symlink()
    assert (symlinked_parentlock / ".parentlock").readlink() == socket_target
    assert "leaving non-symlink" in result.stderr
    for directory in protected:
        assert (directory / "SingletonLock").readlink() == pathlib.Path("transaction-marker")
        assert (directory / "lock").readlink() == pathlib.Path("transaction-marker")
    assert linked_profile.is_symlink()
    assert (outside_profile / "SingletonLock").readlink() == pathlib.Path("outside-marker")
    assert (outside_profile / "lock").readlink() == pathlib.Path("outside-marker")

    second = _run_cleanup(root)
    assert second.returncode == 0, second.stderr
    assert "(0 removed)" in second.stdout
    assert "leaving non-symlink" in second.stderr
    assert "removed " not in second.stdout


def test_cleanup_rejects_bad_arguments_and_missing_roots(tmp_path):
    for args in ((), ("one", "two")):
        result = _run_cleanup(*args)
        assert result.returncode == 2
        assert "usage:" in result.stderr
    result = _run_cleanup(tmp_path / "does-not-exist")
    assert result.returncode == 2
    assert "missing or not writable" in result.stderr


@pytest.mark.skipif(shutil.which("flock") is None, reason="Entrypoint requires flock")
def test_entrypoint_cleans_before_exec_holds_volume_and_refuses_overlap(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for script in (ENTRYPOINT, CLEAN_LOCKS):
        shutil.copy2(script, bin_dir / script.name)
    entrypoint = bin_dir / ENTRYPOINT.name

    fake_app = bin_dir / "fake-app"
    fake_app.write_text(
        "#!/bin/sh\n"
        "printf 'started\\n' >> \"$FAKE_APP_MARKER\"\n"
        'while [ ! -e "$FAKE_APP_EXIT" ]; do sleep 0.05; done\n'
        "printf 'stopped\\n' >> \"$FAKE_APP_MARKER\"\n",
        encoding="utf-8",
    )
    fake_app.chmod(0o755)
    root = tmp_path / "data" / "camoufox_data"
    profile = root / "profile_name"
    profile.mkdir(parents=True)
    stale_lock = profile / "SingletonLock"
    stale_lock.symlink_to("old-pod-host-3542")
    (profile / "SingletonCookie").symlink_to("1234567890")
    (profile / "SingletonSocket").symlink_to("/tmp/old-placeholder/SingletonSocket")
    regular_cookie = profile / "SingletonCookie.keep"
    regular_cookie.write_text("keep", encoding="utf-8")

    marker = tmp_path / "app-marker"
    exit_first = tmp_path / "exit-first"
    env = os.environ.copy()
    env["FOXPROFILE_DATA_DIR"] = str(root)
    env["RONC_PROFILE_PYTHON"] = "/bin/true"
    env["FAKE_APP_MARKER"] = str(marker)
    env["FAKE_APP_EXIT"] = str(exit_first)

    first = subprocess.Popen(
        ["sh", str(entrypoint), str(fake_app)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5
        while not marker.exists() and first.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists(), first.communicate(timeout=5)[0] if first.poll() is not None else ""
        assert first.poll() is None
        assert marker.read_text(encoding="utf-8") == "started\n"
        assert not stale_lock.exists() and not stale_lock.is_symlink()
        assert (root / OWNER_LOCK).is_file()
        assert regular_cookie.read_text(encoding="utf-8") == "keep"

        # The entrypoint exec'd the app and still owns the lock; a second
        # container targeting the same profile root must fail without starting.
        marker2 = tmp_path / "second-marker"
        second_env = {**env, "FAKE_APP_MARKER": str(marker2), "FAKE_APP_EXIT": str(tmp_path / "x")}
        second = subprocess.run(
            ["sh", str(entrypoint), str(fake_app)],
            env=second_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert second.returncode == 1
        assert "held by another running container" in second.stdout + second.stderr
        assert not marker2.exists()
        assert first.poll() is None

        # Leave via normal app exit and verify the kernel lock is released.
        exit_first.write_text("exit", encoding="utf-8")
        output, _ = first.communicate(timeout=10)
        assert first.returncode == 0
        assert output.count("[entrypoint] acquired profile data ownership:") == 1
        assert output.count("[profile-locks] done (3 removed)") == 1
        assert "stopped" in marker.read_text(encoding="utf-8").splitlines()

        exit_second = tmp_path / "exit-second"
        third_env = {
            **env,
            "FAKE_APP_MARKER": str(marker2),
            "FAKE_APP_EXIT": str(exit_second),
        }
        second_run = subprocess.Popen(
            ["sh", str(entrypoint), str(fake_app)],
            env=third_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            restart_deadline = time.monotonic() + 5
            while (
                not marker2.exists()
                and second_run.poll() is None
                and time.monotonic() < restart_deadline
            ):
                time.sleep(0.02)
            assert marker2.exists(), (
                second_run.communicate(timeout=5)[0] if second_run.poll() is not None else ""
            )
            assert second_run.poll() is None
            assert "started" in marker2.read_text(encoding="utf-8")
        finally:
            exit_second.write_text("exit", encoding="utf-8")
            if second_run.poll() is None:
                try:
                    second_run.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    second_run.kill()
                    second_run.communicate(timeout=5)
        assert second_run.returncode == 0
    finally:
        if first.poll() is None:
            exit_first.write_text("exit", encoding="utf-8")
            try:
                first.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                first.kill()
                first.communicate(timeout=5)


def test_entrypoint_refuses_missing_helper_or_symlinked_owner_lock(tmp_path):
    missing_dir = tmp_path / "missing-helper"
    missing_dir.mkdir()
    entry_without_helper = missing_dir / ENTRYPOINT.name
    shutil.copy2(ENTRYPOINT, entry_without_helper)
    root = tmp_path / "data"
    profile = root / "profile_name"
    profile.mkdir(parents=True)
    (profile / "SingletonLock").symlink_to("old-host-42")
    env = {
        **os.environ,
        "FOXPROFILE_DATA_DIR": str(root),
        "RONC_PROFILE_PYTHON": "/bin/true",
    }
    missing = subprocess.run(
        ["sh", str(entry_without_helper), "/bin/true"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if shutil.which("flock") is not None:
        assert missing.returncode == 1
        assert "profile-lock cleanup helper is missing" in missing.stdout + missing.stderr
        assert (profile / "SingletonLock").is_symlink()
    else:
        assert missing.returncode == 1
        assert "flock" in missing.stdout + missing.stderr

    # A symlink at the ownership-lock path must not redirect flock creation.
    unsafe_dir = tmp_path / "unsafe"
    unsafe_dir.mkdir()
    entry = unsafe_dir / ENTRYPOINT.name
    shutil.copy2(ENTRYPOINT, entry)
    shutil.copy2(CLEAN_LOCKS, unsafe_dir / CLEAN_LOCKS.name)
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    owner_link = root / OWNER_LOCK
    if owner_link.exists():
        owner_link.unlink()
    owner_link.symlink_to(outside)
    unsafe = subprocess.run(
        ["sh", str(entry), "/bin/true"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if shutil.which("flock") is not None:
        assert unsafe.returncode == 1
        assert "unsafe profile ownership lock path" in unsafe.stdout + unsafe.stderr
        assert outside.read_text(encoding="utf-8") == "untouched"
        assert owner_link.is_symlink()
        assert (profile / "SingletonLock").is_symlink()


def test_dockerfile_copies_both_scripts_and_keeps_tini_entrypoint():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY deploy/docker-entrypoint.sh /usr/local/bin/ronc-profile-entrypoint" in dockerfile
    assert "COPY deploy/clean-profile-locks.sh /usr/local/bin/clean-profile-locks.sh" in dockerfile
    assert (
        "RUN chmod 0755 /usr/local/bin/ronc-profile-entrypoint "
        "/usr/local/bin/clean-profile-locks.sh" in dockerfile
    )
    assert "\n        tini \\\n" in dockerfile
    assert "\n        util-linux \\\n" in dockerfile
    assert 'ENTRYPOINT ["tini", "--", "/usr/local/bin/ronc-profile-entrypoint"]' in dockerfile
    assert 'CMD ["/app/.venv/bin/python", "-m", "src.server"]' in dockerfile
