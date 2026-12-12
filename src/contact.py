"""This node's contact: the public key card one person gives another.

People makes the contact and checks it. LastDB supplies the mailbox
extension's `identity`, `sign` and `verify`; the node key stays in LastDB.

The contact text is `people-contact-v1.` followed by the statement that
mailbox `sign` returns for the purpose `people.contact.v1` and the payload
`{"v": 1, "node_key": ..., "encryption_key": ...}`. This is the one format.
People reads no contact file that LastDB made.

LastDB binds a statement to the caller that signed it: the app id on the app
socket, `owner` on the owner socket. A statement signed as one caller does not
verify as another, so a contact is made and checked as the app `people` only.
"""

from lastdb import LastDBError, PeopleError
from mailbox import Mailbox, checked_hex


PREFIX = "people-contact-v1."
PURPOSE = "people.contact.v1"
MAX_CONTACT_BYTES = 4096
FIELDS = {"v", "node_key", "encryption_key"}
NOT_A_PEOPLE_CONTACT = ("this is not a People contact; ask the person for a new contact "
                        "made with `people contact --out PATH`")


def mailbox(node):
    if node.app_id != "people":
        raise PeopleError("run contacts through the installed People app launcher; a contact made or "
                          "checked on the owner socket does not match People on another node")
    return Mailbox(node)


def make(node):
    """Sign this node's keys as a contact. The result names the node key to confirm out of band."""
    box = mailbox(node)
    identity = box.identity()
    payload = {"v": 1, "node_key": identity["node_key"], "encryption_key": identity["encryption_key"]}
    return {"nodeKey": identity["node_key"], "contact": PREFIX + box.sign(PURPOSE, payload)}


def read(path):
    with open(path, "rb") as stream:
        raw = stream.read(MAX_CONTACT_BYTES + 1)
    if len(raw) > MAX_CONTACT_BYTES:
        raise PeopleError(NOT_A_PEOPLE_CONTACT)
    try:
        return raw.decode("ascii").strip()
    except UnicodeError:
        raise PeopleError(NOT_A_PEOPLE_CONTACT) from None


def verified(node, text, trusted_key):
    """Check a contact against the node key the owner confirmed through another channel.

    The signer, the key the payload names and `trusted_key` must be one key.
    """
    if not isinstance(text, str) or not text.startswith(PREFIX) or len(text) == len(PREFIX):
        raise PeopleError(NOT_A_PEOPLE_CONTACT)
    box = mailbox(node)
    try:
        signer, payload = box.verify(PURPOSE, text[len(PREFIX):])
    except LastDBError as error:
        if error.status not in (400, 403):
            raise
        raise PeopleError(f"the contact's signature did not verify ({error.detail}); ask the person "
                          "for a new contact made with `people contact --out PATH`") from error
    if set(payload) != FIELDS or type(payload["v"]) is not int or payload["v"] != 1:
        raise PeopleError("the contact is not version 1 of the People contact")
    checked_hex(payload["node_key"], "contact node key")
    checked_hex(payload["encryption_key"], "contact encryption key")
    if signer != payload["node_key"]:
        raise PeopleError("the contact names a different node key than its signature")
    if signer != trusted_key:
        raise PeopleError("the contact does not match the trusted node key")
    return text
