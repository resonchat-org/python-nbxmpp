# This file is part of nbxmpp.
#
# SPDX-License-Identifier: GPL-3.0-or-later

# XEP-0513: Explicit Mentions

from __future__ import annotations

from typing import Any
from typing import TYPE_CHECKING

from collections.abc import Generator
from collections.abc import Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from nbxmpp.errors import MalformedStanzaError
from nbxmpp.errors import StanzaError
from nbxmpp.modules.base import BaseModule
from nbxmpp.modules.dataforms import extend_form
from nbxmpp.modules.dataforms import SimpleDataForm
from nbxmpp.modules.util import process_response
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Iq
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.simplexml import Node
from nbxmpp.structs import CommonResult
from nbxmpp.structs import Mention
from nbxmpp.structs import MentionsData
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import MucConfigResult
from nbxmpp.structs import StanzaHandler
from nbxmpp.task import iq_request_task

if TYPE_CHECKING:
    from nbxmpp.client import Client


# Bound parsing work independently of the room's advertised policy.
MAX_MENTIONS = 256


@dataclass(frozen=True)
class MentionPermissions:
    count: int
    roles: tuple[tuple[str, str], ...]

    def allows(self, mention: Mention, role: str, count: int) -> bool:
        if count > self.count:
            return False
        group = (
            "individual" if mention.group is None else mention.group.rsplit("#", 1)[-1]
        )
        if group in {
            "owner",
            "admin",
            "member",
            "none",
            "moderators",
            "participants",
            "visitors",
        }:
            group = "associations"
        minimum = dict(self.roles).get(group, "none")
        return (minimum == "participants" and role in {"participant", "moderator"}) or (
            minimum == "moderators" and role == "moderator"
        )


def parse_permissions(form: Node) -> MentionPermissions:
    fields: dict[str, str] = {}
    for field in form.getTags("field", namespace=Namespace.DATA):
        name = field.getAttr("var")
        values = field.getTags("value", namespace=Namespace.DATA)
        if name is None or name in fields or len(values) != 1:
            raise ValueError("Invalid mention permission field")
        fields[name] = values[0].getData()
    if fields.get("FORM_TYPE") != Namespace.MENTIONS:
        raise ValueError("Not a mention permissions form")
    count = fields.get("mentions#count", "")
    if not count.isascii() or not count.isdecimal():
        raise ValueError("Invalid mention count")
    if "mentions#individual" not in fields:
        raise ValueError("Missing individual mention permission")
    roles: list[tuple[str, str]] = []
    for name, value in fields.items():
        if name == "mentions#count" or not name.startswith("mentions#"):
            continue
        if value not in {"none", "participants", "moderators"}:
            raise ValueError("Invalid minimum mention role")
        roles.append((name.removeprefix("mentions#"), value))
    return MentionPermissions(int(count), tuple(roles))


def parse_mentions(stanza: Message) -> MentionsData | None:
    nodes = stanza.getTags("mention", namespace=Namespace.MENTIONS)
    if not nodes:
        return None
    if len(nodes) > MAX_MENTIONS:
        return MentionsData((), len(nodes))

    mentions: list[Mention] = []
    for node in nodes:
        try:
            mentions.append(_parse_mention(node))
        except (ValueError, TypeError):
            continue
    return MentionsData(tuple(mentions), len(nodes))


def _parse_mention(node: Node) -> Mention:
    jid = node.getAttr("jid")
    occupant_id = node.getAttr("occupantid")
    group = node.getAttr("mentions")
    uri = node.getAttr("uri")
    if jid == "" or occupant_id == "" or group == "":
        raise ValueError("Empty mention target")
    if group is not None and not urlsplit(group).scheme:
        raise ValueError("Mention group must be a URI")
    if uri is not None and not urlsplit(uri).scheme:
        raise ValueError("Mention target URI must be absolute")
    if (
        group in {Namespace.MENTIONS + "#server", Namespace.MENTIONS + "#hats"}
        and uri is None
    ):
        raise ValueError("This mention group requires a target URI")

    begin = node.getAttr("begin")
    end = node.getAttr("end")
    try:
        if begin is None or end is None or not begin.isascii() or not end.isascii():
            raise ValueError("Incomplete mention range")
        if not begin.isdecimal() or not end.isdecimal():
            raise ValueError("Non-integer mention range")
        start, stop = int(begin), int(end)
        if start >= stop:
            raise ValueError("Empty or reversed mention range")
    except ValueError:
        # A bad visual hint must not erase an otherwise valid identity.
        start = stop = None

    modifiers = {
        (child.getNamespace(), child.getName())
        for child in node.getChildren()
        if isinstance(child, Node)
    }
    known = {(Namespace.MENTIONS, "active"), (Namespace.MENTIONS, "noping")}
    unknown = tuple(sorted(f"{{{ns}}}{name}" for ns, name in modifiers - known))
    return Mention(
        jid=JID.from_string(jid) if jid is not None else None,
        occupant_id=occupant_id,
        group=group,
        uri=uri,
        begin=start,
        end=stop,
        language=node.getAttr("hreflang") or None,
        active=(Namespace.MENTIONS, "active") in modifiers,
        noping=(Namespace.MENTIONS, "noping") in modifiers,
        unknown_modifiers=unknown,
    )


def set_mentions(stanza: Message, mentions: Iterable[Mention]) -> None:
    mentions = tuple(mentions)
    if len(mentions) > MAX_MENTIONS:
        raise ValueError("Too many mentions")

    ranges: dict[str | None, list[tuple[int, int]]] = {}
    for mention in mentions:
        if mention.begin is None or mention.end is None:
            continue
        language = mention.language.lower() if mention.language is not None else None
        previous = ranges.setdefault(language, [])
        for begin, end in previous:
            if (
                (begin, end) != (mention.begin, mention.end)
                and begin < mention.end
                and end > mention.begin
            ):
                raise ValueError("Mention ranges must not partially overlap")
        previous.append((mention.begin, mention.end))

    nodes: list[Node] = []
    for mention in mentions:
        if mention.unknown_modifiers:
            raise ValueError("Cannot serialize unsupported mention modifiers")
        attrs: dict[str, str] = {}
        for key, value in (
            ("jid", str(mention.jid) if mention.jid is not None else None),
            ("occupantid", mention.occupant_id),
            ("mentions", mention.group),
            ("uri", mention.uri),
            ("begin", str(mention.begin) if mention.begin is not None else None),
            ("end", str(mention.end) if mention.end is not None else None),
            ("hreflang", mention.language),
        ):
            if value is not None:
                attrs[key] = value
        node = Node(f"{Namespace.MENTIONS} mention", attrs=attrs)
        if mention.active:
            node.addChild("active", namespace=Namespace.MENTIONS)
        if mention.noping:
            node.addChild("noping", namespace=Namespace.MENTIONS)
        # Build and validate the complete replacement before changing the stanza.
        _parse_mention(node)
        nodes.append(node)

    for node in stanza.getTags("mention", namespace=Namespace.MENTIONS):
        stanza.delChild(node)
    for node in nodes:
        stanza.addChild(node=node)


class Mentions(BaseModule):
    def __init__(self, client: Client) -> None:
        BaseModule.__init__(self, client)
        self._client = client
        self.handlers = [
            StanzaHandler(
                name="message",
                callback=self._process_message,
                ns=Namespace.MENTIONS,
                priority=15,
            ),
        ]

    def _process_message(
        self, _client: Client, stanza: Message, properties: MessageProperties
    ) -> None:
        properties.mentions = parse_mentions(stanza)

    @iq_request_task
    def request_permissions(
        self, room_jid: JID
    ) -> Generator[Iq | MucConfigResult | None, Any, None]:
        _task: Any = yield
        response: Iq = yield Iq("get", to=room_jid, queryNS=Namespace.MENTIONS)
        if response.isError():
            raise StanzaError(response)
        query = response.getTag("query", namespace=Namespace.MENTIONS)
        form = (
            query.getTag("x", namespace=Namespace.DATA) if query is not None else None
        )
        if form is None:
            raise MalformedStanzaError("Missing mention permissions form", response)
        try:
            parse_permissions(form)
        except ValueError as error:
            raise MalformedStanzaError(str(error), response) from error
        jid = response.getFrom()
        if jid is None or jid != room_jid:
            raise MalformedStanzaError(
                "Unexpected mention permissions sender", response
            )
        yield MucConfigResult(jid=jid, form=extend_form(form))

    @iq_request_task
    def set_permissions(
        self, room_jid: JID, form: SimpleDataForm
    ) -> Generator[Iq | CommonResult | None, Any, None]:
        _task: Any = yield
        parse_permissions(form)
        request = Iq("set", to=room_jid, queryNS=Namespace.MENTIONS)
        query = request.getTag("query", namespace=Namespace.MENTIONS)
        assert query is not None
        query.addChild(node=form)
        response: Iq = yield request
        yield process_response(response)
