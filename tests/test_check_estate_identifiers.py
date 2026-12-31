"""The identifier checker reports what it loaded and refuses a missing rule file."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

CHECKER = Path(__file__).resolve().parents[1] / "scripts" / "check_estate_identifiers.py"


def check(cwd, text="clean\n", **env):
    base = {key: value for key, value in os.environ.items() if key != "ESTATE_IDENTIFIERS"}
    return subprocess.run([sys.executable, CHECKER, "--stdin"], cwd=cwd, input=text, text=True,
                          env=base | env, capture_output=True, check=False)


def test_a_named_rule_file_must_exist(tmp_path):
    for name in ("missing", ""):
        result = check(tmp_path, ESTATE_IDENTIFIERS=name)
        assert result.returncode == 2
        assert "no estate identifiers found" not in result.stdout
        assert "ESTATE_IDENTIFIERS" in result.stderr


def test_a_rule_file_that_is_not_utf8_is_an_environment_failure(tmp_path):
    (tmp_path / ".estate-identifiers").write_bytes("synthetic-one\n".encode("utf-16"))
    result = check(tmp_path, "a synthetic-one b\n")
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr == ".estate-identifiers: not a readable UTF-8 file\n"


def test_every_run_reports_the_number_of_private_rules(tmp_path):
    result = check(tmp_path)
    assert result.returncode == 0 and "0 private rule(s) loaded" in result.stdout
    (tmp_path / ".estate-identifiers").write_text("# comment\n\nsynthetic-one\nsynthetic-two\n")
    result = check(tmp_path)
    assert result.returncode == 0 and "2 private rule(s) loaded" in result.stdout
    result = check(tmp_path, "a synthetic-two b\n")
    assert result.returncode == 1 and "2 private rule(s) loaded" in result.stdout
    assert "stdin:1: private-rule-4" in result.stdout


@pytest.mark.parametrize("root", ["opt", "srv", "home", "Users"])
def test_a_path_matches_with_and_without_a_trailing_slash(tmp_path, root):
    path = f"/{root}/synthetic"
    matches = (
        path,
        path + "/",
        f"cd {path}\n",
        f'"{path}"',
        f"HOME={path}\n",
        f"PATH=/usr/bin:{path}\n",
        f"host:{path}\n",
        f"file://{path}\n",
        f"({path})\n",
        *(f"{e}{path}" for e in ESCAPES),
        *(f"{scheme}://host{path}" for scheme in ("ssh", "scp", "sftp", "rsync", "file")),
        f"ssh://user@host:22{path}",
        f"SSH://host{path}",
        f"git+ssh://host{path}",
        *(f"{e}ssh://host{path}" for e in ESCAPES),
    )
    for text in matches:
        result = check(tmp_path, text)
        assert result.returncode == 1 and "estate-absolute-path" in result.stdout, text
    non_matches = (
        f"/{root}\n",
        f"/{root}/\n",
        f"/{root}/<name>\n",
        f"/run/sandbox/{root}/synthetic\n",
        f"/run/sandbox/{root}/.cfg/app\n",
        f"/var/tmp/{root}/bin\n",
        f"pkg/{root}/handler.py\n",
        f"../{root}/index.md\n",
        f"https://example.com/{root}/docs\n",
        f"http://example.com/{root}/guide\n",
        f"ssh://host/var/{root}/synthetic\n",
        f"myssh://host/{root}/synthetic\n",
    )
    for text in non_matches:
        assert check(tmp_path, text).returncode == 0, text


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "latin-1"])
def test_text_that_is_not_utf8_is_checked(tmp_path, encoding):
    data = f"caf\u00e9\nsee CT{100 + 23}\n".encode(encoding)
    result = subprocess.run([sys.executable, CHECKER, "--stdin"], cwd=tmp_path, input=data,
                            capture_output=True, check=False)
    assert result.returncode == 1 and b"stdin:2: container-number" in result.stdout
    (tmp_path / "notes").write_bytes(data)
    result = subprocess.run([sys.executable, CHECKER], cwd=tmp_path, capture_output=True, check=False)
    assert result.returncode == 1 and b"notes:2: container-number" in result.stdout


# Built at run time, so that the tree scan of this file stays clean.
LOCAL = "." + "local"
NUMBER = 100 + 23
ADDRESS = "10" + ".1.2.3"
# Source text and URLs: what stands directly before the value is a letter or a digit.
ESCAPES = [r"\n", r"\t", r"\r", "%20", "%2F", "%3d"]
TOKENS = {
    "github-token": "gh" + "p_" + "a" * 20,
    "github-pat": "github" + "_pat_" + "a" * 20,
    "aws-access-key": "AK" + "IA" + "A" * 16,
    "slack-token": "xo" + "xb-" + "a" * 10,
}
MATCHES = {
    "private-ipv4": [ADDRESS, f"ip_{ADDRESS}", f"v{ADDRESS}", f"host.{ADDRESS}", f"..{ADDRESS}",
                     *(escape + ADDRESS for escape in ESCAPES)],
    "container-number": [f"ct{NUMBER}", f"Ct{NUMBER}", f"see cT{NUMBER}.", f"pve/ct{NUMBER}",
                         *(f"{escape}{prefix}{NUMBER}" for escape in ESCAPES for prefix in ("ct", "CT"))],
    **{rule: [token, *(escape + token for escape in ESCAPES)] for rule, token in TOKENS.items()},
    "internal-hostname": [
        f"db.{'LAN'}", f"Build.{'lan'}", f"wiki.{'IntraNet'}", f"DB.{'internal'}", f"my-db.{'internal'}",
        f"http://nas{LOCAL}/x", f"//nas{LOCAL}/share", f"URL=https://user@nas{LOCAL}", f"ssh root@a.b{LOCAL}",
        f"DB_HOST=nas{LOCAL}", f"host: 'nas{LOCAL}'", f'"hostname": "nas{LOCAL}"', f"nas{LOCAL}:8080",
        f"see My-NAS{LOCAL.upper()}.", f"on nas-01{LOCAL}", f"http://env{LOCAL}",
    ],
    "estate-absolute-path": [
        *(f"/{root}/{name}/x" for root in ("opt", "srv", "home") for name in ("..", "_", "-")),
        f"ssh://host/{'opt'}/synthetic",
        f"file://localhost/{'Users'}/synthetic",
        f"file:///{'home'}/synthetic",
        *(f"{escape}/{'opt'}/synthetic" for escape in ESCAPES),
    ],
}
ORDINARY_TEXT = [
    # File names.
    f"settings{LOCAL}.json", f".env{LOCAL}", f"env{LOCAL}", f"config/env{LOCAL}", f"see `env{LOCAL}` here",
    f".env.my-app{LOCAL}", f"see my-settings{LOCAL}-backup", f"/etc/fail2ban/jail{LOCAL}", f"docker-compose{LOCAL}",
    f"/etc/my-jail{LOCAL}", f"DJANGO_SETTINGS_MODULE=config.settings{LOCAL}",
    # Source code.
    f"if self{LOCAL} is not None:", f"local_only=options{LOCAL},", f"chrome.storage{LOCAL};", f"threading{LOCAL}()",
    f"//my-x{LOCAL}e", f"host = threading{LOCAL}()", f"codes.{'Internal'}", f"SpanKind.{'INTERNAL'}",
    f"http://api.default.svc.cluster{LOCAL}/x", f"http://api.default.svc.cluster{LOCAL}:8080/x",
    f"DB_HOST=api.default.svc.cluster{LOCAL}:443",
    # Nested, relative, and web paths whose interior segment matches a root name.
    *(f"/run/sandbox/{root}/synthetic" for root in ("opt", "srv", "home", "Users")),
    *(f"https://example.com/{root}/docs" for root in ("opt", "srv", "home", "Users")),
    f"pkg/{'srv'}/handler.py", f"../{'home'}/index.md",
    f"ssh://host/var/{'opt'}/synthetic", f"myssh://host/{'opt'}/synthetic",
    # A longer number, a longer word, and a percent sign without two hex digits.
    f"1{ADDRESS}", f"1.{ADDRESS}", f"act{NUMBER}", f"%zzct{NUMBER}", "a" + TOKENS["github-token"],
    # Compressed data.
    f"\x01ct{NUMBER}\x02",
]


def report(cwd, lines, stdin, encoding):
    data = "\n".join(lines).encode(encoding)
    if not stdin:
        (cwd / "notes").write_bytes(data)
    result = subprocess.run([sys.executable, CHECKER, *(["--stdin"] if stdin else [])], cwd=cwd,
                            input=data if stdin else b"", capture_output=True, check=False)
    found = [line.split(": ") for line in result.stdout.decode().splitlines() if ": " in line]
    return result.returncode, {(int(where.rsplit(":", 1)[1]), rule) for where, rule in found}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("stdin", [True, False], ids=["stdin", "tree"])
@pytest.mark.parametrize("rule", MATCHES)
def test_a_rule_matches_every_form(tmp_path, rule, stdin, encoding):
    code, found = report(tmp_path, MATCHES[rule], stdin, encoding)
    assert code == 1
    assert found == {(number, rule) for number in range(1, len(MATCHES[rule]) + 1)}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("stdin", [True, False], ids=["stdin", "tree"])
def test_ordinary_text_is_not_a_finding(tmp_path, stdin, encoding):
    assert report(tmp_path, ORDINARY_TEXT, stdin, encoding) == (0, set())


def test_compressed_data_is_not_a_container_number(tmp_path):
    data = b"\xff" + f"ct{NUMBER}".encode() + b"\xfe\n"
    result = subprocess.run([sys.executable, CHECKER, "--stdin"], cwd=tmp_path, input=data, check=False)
    assert result.returncode == 0
    assert check(tmp_path, f"„ct{NUMBER}”\n").returncode == 1


@pytest.mark.parametrize("text", ["a-", "A-", "a.", "a.b-", "host=", "//a", "ab-cd.", "ssh://a", "file://a"])
def test_a_long_line_is_checked_in_linear_time(tmp_path, text):
    # A quadratic rule needs minutes for this line.
    data = (text * 500_000).encode()
    result = subprocess.run([sys.executable, CHECKER, "--stdin"], cwd=tmp_path, input=data, check=False, timeout=30)
    assert result.returncode == 0


def test_a_file_name_that_is_not_utf8_is_checked(tmp_path):
    path = os.path.join(os.fsencode(tmp_path), b"caf\xe9")
    try:
        with open(path, "w") as file:
            file.write(f"ct{NUMBER}\n")
    except OSError:
        pytest.skip("this file system refuses the name")
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "--all"], cwd=tmp_path, check=True)
    result = subprocess.run([sys.executable, CHECKER], cwd=tmp_path, capture_output=True, check=False)
    assert result.returncode == 1 and b"caf\\udce9:1: container-number" in result.stdout
