"""Explicit environment selection for the private actual-app cloud operation.

Legacy sharing recipes keep their DEV-only runner. This target is not a native
routing override: an unpaid recipient still starts with the normal PROD default.
"""

import json
import os

from support import OperationError, environment_profile, failure, require, run_operation


def trusted_private_main():
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    return (os.environ.get("GITHUB_ACTIONS") == "true"
            and repository.startswith("EdgeVector/")
            and repository != "EdgeVector/people"
            and os.environ.get("GITHUB_REF") == "refs/heads/main")


def app_environment():
    target = os.environ.get("LASTDB_CI_APP_ENVIRONMENT", "dev")
    require(target in ("dev", "prod"), "app_environment_invalid")
    require(not any(os.environ.get(key) for key in (
        "LASTDB_ENV", "LASTDB_RELAY_URL", "LASTDB_PROD_RELAY_URL", "LASTDB_DEV_LOCAL_RELAY")),
        "app_native_routing_override_forbidden")
    require(target != "prod" or trusted_private_main(), "app_prod_requires_private_main")
    prod = environment_profile("prod").get("cloud_api")
    profile = environment_profile(target)
    expected = profile.get("cloud_api")
    require(isinstance(prod, str) and isinstance(expected, str) and expected.startswith("https://"),
            "app_environment_endpoint_missing")
    require(target != "dev" or expected.rstrip("/") != prod.rstrip("/"), "app_dev_endpoint_matches_prod")
    require(os.environ.get("RELAY_URL") == expected.rstrip("/"), "app_target_origin_mismatch")
    require(isinstance(profile.get("mailbox_origin"), str) and profile["mailbox_origin"].startswith("https://"),
            "app_mailbox_origin_missing")
    return target


def connect_publisher(programs, publisher):
    target = app_environment()
    publisher.stop()
    arguments = ["backup", "connect", *(["--dev"] if target == "dev" else []), "--json"]
    receipt = programs.command(publisher.home, arguments, timeout=60)
    require(receipt.get("environment") == target and receipt.get("account_id") == publisher.account
            and receipt.get("credentials_saved") is True and receipt.get("registration_attempted") is True,
            "app_publisher_connection")
    publisher.keep_saved_credentials = True
    publisher.start()


def run_app_operation(operation):
    try:
        target = app_environment()
    except OperationError as error:
        print(json.dumps(failure(error)), flush=True)
        raise SystemExit(1) from None
    run_operation(operation, cloud_environment=target)
