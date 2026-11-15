"""Trusted worker fragment prepended to _git_bootstrap.py, never an Agent module."""

from contextlib import contextmanager


@contextmanager
def transport(remote):
    # This clean ephemeral repository cannot inherit URL rewrites, proxy settings,
    # hooks, credentials or remote configuration from the persistent local repo.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        transient = directory + "/transport.git"
        initialized = subprocess.run(["git", "init", "--bare", "--template=", "--object-format=sha1", transient],
                                     capture_output=True, env=ENV, timeout=max(.01, DEADLINE - time.monotonic()))
        if initialized.returncode:
            raise ValueError("无法准备 Git 传输环境。")
        env = {**ENV, "GIT_ALTERNATE_OBJECT_DIRECTORIES": REPO + "/objects"}
        options = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
                   "-c", "protocol.https.allow=always", "-c", "credential.helper=",
                   "-c", "http.followRedirects=false", "-c", "http.sslVerify=true",
                   "-c", "http.proxy=", "-c", "http.authMethod=basic",
                   "-c", "http.postBuffer=16777216", "-c", "gc.auto=0"]
        if remote["ca_certificate"] is not None:
            ca = Path(directory, "ca.pem")
            ca.write_text(remote["ca_certificate"], encoding="ascii")
            options += ["-c", "http.sslCAInfo=" + str(ca)]
        if remote["credentials"] is not None:
            credentials = Path(directory, "credentials.json")
            credentials.write_text(canonical(remote["credentials"]), encoding="utf-8")
            credentials.chmod(0o600)
            # Immutable executable belongs to the image; /tmp remains noexec.
            # Only the temporary filename, never the secret, enters the environment.
            env["GIT_ASKPASS"] = "/usr/local/bin/c-git-askpass"
            env["C_GIT_CREDENTIAL_PATH"] = str(credentials)

        def command(*args):
            remaining = DEADLINE - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Git network deadline exceeded")
            return subprocess.run(["git", "--git-dir=" + transient, *options, *args],
                                  capture_output=True, env=env, timeout=remaining)

        yield command


def observe_remote(command, url, ref):
    result = command("ls-remote", "--exit-code", "--refs", "--", url, ref)
    if result.returncode == 2 and not result.stdout.strip():
        return None
    if result.returncode != 0:
        raise ValueError("远端查询失败；未取得可验证的引用。")
    lines = result.stdout.decode("ascii").splitlines()
    if len(lines) != 1:
        raise ValueError("远端引用响应不符合约定。")
    oid, observed_ref = lines[0].split("\t")
    if observed_ref != ref or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid):
        raise ValueError("远端引用响应不符合约定。")
    return oid


def network_operation(remote, payload, operation):
    attempted = False
    expected = payload.get("expected_oid")
    base = {"remote_url": remote["url"], "ref": payload["ref"], "observed_oid": None}
    if operation == "push":
        base["expected_oid"] = expected
    try:
        if operation == "push":
            verified = candidate(payload["candidate"], False)
            if verified["commit_id"] != expected:
                raise ValueError("提交编号与冻结候选不符。")
        with transport(remote) as command:
            observed = observe_remote(command, remote["url"], payload["ref"])
            base["observed_oid"] = observed
            if operation == "remote":
                return {**base, "reachable": True}
            if observed == expected:
                return {**base, "state": "confirmed", "timed_out": False}
            if observed is not None:
                return {**base, "state": "not_attempted", "reason": "conflict", "timed_out": False}
            # Root commits have no ancestors. A normal push cannot fast-forward over
            # a different existing commit, including a concurrent branch creation.
            attempted = True
            command("push", "--porcelain", "--no-verify", "--", remote["url"], expected + ":" + payload["ref"])
            observed = observe_remote(command, remote["url"], payload["ref"])
            return {**base, "observed_oid": observed, "state": "confirmed" if observed == expected else "unknown",
                    "timed_out": False}
    except Exception as error:
        if operation == "remote":
            # Neither remote diagnostics nor credentials are returned to the host.
            if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
                raise TimeoutError("Git 远端核查超时。") from None
            raise ValueError("Git 远端核查失败；不能判定目标不存在。") from None
        return {**base, "state": "unknown" if attempted else "not_attempted", "reason": "unavailable",
                "timed_out": isinstance(error, (TimeoutError, subprocess.TimeoutExpired))}
