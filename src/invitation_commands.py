"""CLI handlers for the reusable invitation client and explicit People worker."""

import json
import select
import signal
import sys
import time

from invitations import Invitations
from invitation_wire import MAX_LINK_BYTES
from lastdb import PeopleError


def create(app, args):
    service = Invitations(app)
    result = service.create(args.database, request_id=args.request_id, role=args.role, app_id=args.app)
    if not args.serve:
        return result
    print(json.dumps(result), flush=True)
    return watch(service, 2000)


def join(app, args):
    return Invitations(app).join(read_link(args), request_id=args.request_id, name=args.name, app_id=args.app)


def inspect(app, args):
    return Invitations(app).inspect(read_link(args), app_id=args.app)


def read_link(args):
    stream = sys.stdin.buffer if args.receipt in (None, "-") else open(args.receipt, "rb")
    try:
        raw = stream.read(MAX_LINK_BYTES + 1)
    finally:
        if stream is not sys.stdin.buffer:
            stream.close()
    if len(raw) > MAX_LINK_BYTES:
        raise PeopleError("invitation link exceeds its size limit")
    try:
        text = raw.decode().strip()
        if text.startswith('"'):
            text = json.loads(text)
    except (ValueError, UnicodeError):
        raise PeopleError("enter a People invitation link") from None
    return text


def status(app, args):
    return Invitations(app).status(args.operation)


def cancel(app, args):
    return Invitations(app).cancel(args.operation)


def process(app, args):
    if not 250 <= args.interval_ms <= 60_000:
        raise PeopleError("worker interval must be between 250 and 60000 milliseconds")
    service = Invitations(app)
    if not args.watch:
        return service.process()
    return watch(service, args.interval_ms, args.exit_on_stdin_close)


def parent_closed(enabled):
    # The app client owns the pipe writer. EOF also arrives after SIGKILL,
    # when Node's normal exit listener cannot stop its detached child group.
    # The parent never sends data. Any readable event (EOF or unexpected input)
    # requests a stop without a blocking read or concurrent-reader race.
    return enabled and bool(select.select([sys.stdin], [], [], 0)[0])


def watch(service, interval_ms, exit_on_stdin_close=False):
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while not stopped and not parent_closed(exit_on_stdin_close):
        service.process(lambda: stopped or parent_closed(exit_on_stdin_close))
        deadline = time.monotonic() + interval_ms / 1000
        while not stopped and time.monotonic() < deadline:
            if parent_closed(exit_on_stdin_close):
                stopped = True
                break
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    return {"stopped": True}
