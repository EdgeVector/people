"""People owns invitations; LastDB supplies generic crypto, transport and grants."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import uuid

import invitation_join
import invitation_owner
from invitation_store import Journal, operation_id
from invitation_wire import INVITE, ROLES, checked_app, checked_invite, link_for, new_payload, checked_database_name
from invitation_wire import now_ms, public_state, statement_for, retryable_preparation, schema_belongs_to_app
from lastdb import LastDBError, PeopleError
from mailbox import Mailbox


JOIN_NAMESPACE = uuid.UUID("9342d6df-153e-48fb-a943-44a24c3c22bf")
TERMINAL = frozenset({"complete", "ready", "cancelled", "expired", "failed"})


class Invitations:
    def __init__(self, app):
        self.app, self.node = app, app.node
        if self.node.app_id != "people":
            raise PeopleError("run invitations through the installed People app launcher")
        self.journal, self.mailbox = Journal(self.node), Mailbox(self.node)
        self._identity = None

    def identity(self):
        if self._identity is None:
            self._identity = self.mailbox.identity()
        return self._identity

    def create(self, database, *, request_id=None, role="submit", app_id=None):
        operation = operation_id(request_id)
        if role not in ROLES:
            raise PeopleError("choose read, submit, or write")
        if app_id is not None:
            checked_app(app_id)
        database = self.app.sharing.owned(database)["id"]
        with self.journal.locked(operation):
            state = self.journal.load(operation)
            if state is not None:
                prior = state.get("invite") or {}
                if (state["kind"] != "owner" or prior.get("databaseId") != database
                        or prior.get("role") != role or prior.get("appId") != app_id):
                    raise PeopleError("this operation ID belongs to a different invitation")
            else:
                self.check_prepared(database, app_id)
                invite = new_payload(self.identity(), database, role, app_id)
                statement = self.mailbox.sign(INVITE, invite)
                state = {"kind": "owner", "operationId": operation, "invite": invite,
                         "statement": statement, "invitation": link_for(statement), "status": "preparing"}
                self.journal.save(state)
            invitation_owner.retry_preparation(self, state)
            if state["status"] == "preparing":
                try:
                    invitation_owner.prepare(self, state)
                except (PeopleError, OSError, http.client.HTTPException) as error:
                    invitation_owner.preparation_failure(self, state, error)
                    raise
            return public_state(state)

    def check_prepared(self, database, app_id):
        if app_id:
            schemas = self.node.databases("schemas", database=database).get("schemas") or []
            if not any(schema_belongs_to_app(row, app_id) for row in schemas):
                raise PeopleError("prepare the app's schemas in this database before inviting")
        # Use the existing signed-history confirmation path, including enrollment.
        self.node.databases("heads", database=database)

    def join(self, invitation, *, request_id=None, name=None, app_id=None):
        statement = statement_for(invitation)
        signer, invite = self.mailbox.verify(INVITE, statement)
        invite = checked_invite(signer, invite)
        identity = self.identity()
        if identity["node_key"] == invite["publisher"]:
            raise PeopleError("the publisher cannot join its own invitation")
        if app_id is not None and checked_app(app_id) != invite.get("appId"):
            raise PeopleError("this invitation belongs to another app")
        operation = operation_id(request_id or str(uuid.uuid5(
            JOIN_NAMESPACE, invite["inviteId"] + ":" + identity["node_key"])))
        with self.journal.join_locked(invite["inviteId"]), self.journal.locked(operation):
            state = self.journal.load(operation)
            if state is not None:
                if state["kind"] == "alias":
                    state = self.resolve(state)
                if state["kind"] != "join" or state["statement"] != statement:
                    raise PeopleError("this operation ID belongs to a different join request")
                return {**public_state(state), "operationId": operation}
            if now_ms() >= invite["expiresAt"]:
                raise PeopleError("this invitation has expired")
            if name is not None:
                checked_database_name(name)
            prior = self.existing_join(statement, identity)
            if prior is not None:
                self.journal.save({"kind": "alias", "operationId": operation, "target": prior["operationId"]})
                return {**public_state(prior), "operationId": operation}
            name = invitation_join.available_name(self, invite, name)
            self.mailbox.environment = invite["environment"]
            state = {"kind": "join", "operationId": operation, "invite": invite,
                     "statement": statement, "status": "waiting", "name": name}
            invitation_join.initialize(self, state, identity)
            # Sending/fetching is the resumable worker's job, so Join returns promptly.
            return public_state(state)

    def inspect(self, invitation, *, app_id=None):
        statement = statement_for(invitation)
        signer, payload = self.mailbox.verify(INVITE, statement)
        invite = checked_invite(signer, payload)
        if app_id is not None and checked_app(app_id) != invite.get("appId"):
            raise PeopleError("this invitation belongs to another app")
        if now_ms() >= invite["expiresAt"]:
            raise PeopleError("this invitation has expired")
        return {key: invite[key] for key in ("inviteId", "databaseId", "publisher", "role", "expiresAt", "appId")} | {
            "identityTrust": "introduced_by_invite"}

    def status(self, operation):
        state = self.journal.load(operation_id(operation))
        if state is None:
            raise PeopleError("invitation operation not found on this device")
        if state["kind"] == "alias":
            state = self.resolve(state)
        return {**public_state(state), "operationId": operation}

    def resolve(self, alias):
        target = self.journal.load(alias.get("target"))
        if target is None or target["kind"] != "join":
            raise PeopleError("invitation recovery reference is missing; refusing a new claim")
        return target

    def existing_join(self, statement, identity):
        for operation in self.journal.operations():
            state = self.journal.load(operation)
            if (state["kind"] == "join" and state.get("statement") == statement
                    and state.get("recipient") == identity["node_key"]
                    and state.get("deviceId") == identity["device_id"]):
                return state
        return None

    def cancel(self, operation):
        operation = operation_id(operation)
        with self.journal.locked(operation):
            state = self.journal.load(operation)
            if state is None or state["kind"] != "owner":
                raise PeopleError("select an invitation created on this device")
            invitation_owner.require_coordinator(self, state)
            if state["status"] not in ("preparing", "open", "cancelled", "expired") and not retryable_preparation(state):
                raise PeopleError("this invitation is already bound; use ordinary membership removal")
            state["status"] = "cancelled"
            self.journal.save(state)
            return public_state(state)

    def process_one(self, operation, should_stop=None):
        with self.journal.locked(operation):
            state = self.journal.load(operation)
            if (should_stop and should_stop()) or state is None or state["kind"] == "alias" or (state["status"] in TERMINAL and not (
                    state["kind"] == "owner" and state["status"] == "cancelled"
                    and not state.get("cancellationDelivered") and now_ms() < state["invite"]["expiresAt"])):
                return
            # Each operation gets its own client so environments cannot race.
            worker = Invitations(self.app)
            worker.mailbox.environment = state["invite"]["environment"]
            try:
                if state["kind"] == "owner":
                    invitation_owner.process(worker, state)
                elif state["kind"] == "join":
                    invitation_join.process(worker, state)
                else:
                    raise PeopleError("unknown invitation journal kind")
            except LastDBError as error:
                state["diagnostic"] = worker.mailbox.diagnostic(error, state["status"])
                if invitation_owner.preparation_failure(self, state, error):
                    return
                if invitation_owner.defer_snapshot(self, state, error):
                    return
                if error.status in (400, 401, 403, 404, 409, 422):
                    state["status"] = "failed"
                    state["error"] = ("Invitation request was refused; it may already be used."
                                      if state["kind"] == "join" else "Invitation processing was refused.")
                else:
                    state["error"] = "LastDB or mailbox is unavailable; this operation will resume."
                self.journal.save(state)
            except (OSError, http.client.HTTPException) as error:
                if invitation_owner.preparation_failure(self, state, error):
                    return
                state["error"] = "LastDB or mailbox is unavailable; this operation will resume."
                self.journal.save(state)
            except PeopleError as error:
                if invitation_owner.preparation_failure(self, state, error):
                    return
                state["status"] = "failed"
                state["error"] = "Invitation verification failed; no new access will be granted."
                self.journal.save(state)

    def process(self, should_stop=None):
        operations = self.journal.operations()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda operation: self.process_one(operation, should_stop), operations))
        return {"processed": len(operations)}
