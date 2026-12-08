"""Use the existing private LastDB Cloud role provisioning path for app proof.

The app recipe receives no credential or eligibility bypass. The trusted
private workflow supplies an executable and owns its per-run setup/cleanup.
"""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess

from people_app_environment import app_environment, trusted_private_main


def provisioner():
    # Context checks prevent accidental use; the private hook's existing IAM
    # role is the authorization boundary, not forgeable environment strings.
    app_environment()
    if not trusted_private_main():
        raise RuntimeError("paid app proof requires the trusted LastDB Cloud main workflow")
    path = Path(os.environ.get("LASTDB_CI_PUBLISHER_PROVISION", ""))
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise RuntimeError("the private workflow must supply LASTDB_CI_PUBLISHER_PROVISION")
    return path


def invoke(path, action, account):
    try:
        result = subprocess.run([str(path), action, account], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(f"Paid publisher {action} failed") from None
    if result.returncode != 0:
        raise RuntimeError(f"Paid publisher {action} failed")


@contextmanager
def provisioned_publisher(account):
    if not isinstance(account, str) or not re.fullmatch(r"[0-9a-f]{32}", account):
        raise RuntimeError("paid proof requires the fresh enrolled publisher account")
    hook = provisioner()
    try:
        invoke(hook, "provision", account)
        yield
    finally:
        # Cleanup must be idempotent and run even after partial provisioning,
        # app failure, timeout or interrupted operation. The hook owns only the
        # exact synthetic provision; it may not infer backup deletion safety.
        invoke(hook, "cleanup", account)
