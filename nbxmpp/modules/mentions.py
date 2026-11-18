# This file is part of nbxmpp.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""XEP-0513 0.1.1: intentional mentions in XEP-0394 markup spans."""

from __future__ import annotations

from typing import TYPE_CHECKING

from collections.abc import Iterable
from urllib.parse import urlsplit

from nbxmpp.modules.base import BaseModule
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Message
from nbxmpp.simplexml import Node
from nbxmpp.structs import Mention
from nbxmpp.structs import MentionsData
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import StanzaHandler

if TYPE_CHECKING:
    from nbxmpp.client import Client


MAX_MENTIONS = 256
MAX_SPANS = 1024
OCCUPANT = Namespace.MENTIONS + "#occupant"
HATS = Namespace.MENTIONS + "#hats"
UNTARGETED = frozenset(
    Namespace.MENTIONS + "#" + suffix
    for suffix in (
        "channel",
        "moderators",
        "participants",
        "visitors",
        "owners",
        "admins",
        "members",
        "none",
    )
)


def _range(span: Node) -> tuple[int, int]:
    start, end = span.getAttr("start"), span.getAttr("end")
    if not start or not end or not start.isascii() or not end.isascii():
        raise ValueError("Missing markup span range")
    if not start.isdecimal() or not end.isdecimal():
        raise ValueError("Invalid markup span range")
    begin, stop = int(start), int(end)
    if begin >= stop:
        raise ValueError("Empty or reversed markup span")
    return begin, stop


def _parse_mention(node: Node, span: Node, markup: Node) -> Mention:
    type_ = node.getAttr("type")
    target = node.getAttr("target")
    if not type_ or not urlsplit(type_).scheme:
        raise ValueError("Mention type must be an absolute URI")
    if type_ in {OCCUPANT, HATS} and not target:
        raise ValueError("Mention target is required")
    if type_ in UNTARGETED and target is not None:
        raise ValueError("This mention type must not have a target")
    if target == "":
        raise ValueError("Empty mention target")
    if type_ == HATS and not urlsplit(target or "").scheme:
        raise ValueError("Hat target must be an absolute URI")
    active = node.getAttr("active")
    if active not in (None, "true", "false", "1", "0"):
        raise ValueError("Invalid active boolean")
    begin, end = _range(span)
    return Mention(
        occupant_id=target if type_ == OCCUPANT else None,
        group=type_ if type_ != OCCUPANT else None,
        uri=target if type_ != OCCUPANT else None,
        begin=begin,
        end=end,
        language=node.getXmlLang() or span.getXmlLang() or markup.getXmlLang(),
        active=active in ("true", "1"),
    )


def parse_mentions(stanza: Message) -> MentionsData | None:
    mentions: list[Mention] = []
    count = span_count = 0
    for markup in stanza.getTags("markup", namespace=Namespace.MARKUP):
        spans = markup.getTags("span", namespace=Namespace.MARKUP)
        span_count += len(spans)
        if span_count > MAX_SPANS:
            return MentionsData((), MAX_MENTIONS + 1)
        ranges: list[tuple[int, int]] = []
        valid: list[tuple[Node, list[Node]]] = []
        malformed = False
        for span in spans:
            nodes = span.getTags("mention", namespace=Namespace.MENTIONS)
            count += len(nodes)
            if count > MAX_MENTIONS:
                return MentionsData((), count)
            try:
                begin, end = _range(span)
                if any(start < end and stop > begin for start, stop in ranges):
                    raise ValueError("Overlapping markup spans")
                ranges.append((begin, end))
                valid.append((span, nodes))
            except ValueError:
                malformed = True
        if malformed:
            continue
        for span, nodes in valid:
            for node in nodes:
                try:
                    mentions.append(_parse_mention(node, span, markup))
                except (ValueError, TypeError):
                    continue
    return MentionsData(tuple(mentions), count) if count else None


def set_mentions(stanza: Message, mentions: Iterable[Mention]) -> None:
    """Replace mention markup atomically, retaining unrelated XEP-0394 styles."""
    mentions = tuple(mentions)
    if len(mentions) > MAX_MENTIONS:
        raise ValueError("Too many mentions")
    # Work on copies so invalid input cannot partly modify an outgoing stanza.
    markups = [
        Node(node=str(markup))
        for markup in stanza.getTags("markup", namespace=Namespace.MARKUP)
    ]
    for markup in markups:
        for span in markup.getTags("span", namespace=Namespace.MARKUP):
            for node in span.getTags("mention", namespace=Namespace.MENTIONS):
                span.delChild(node)
            if not span.getChildren():
                markup.delChild(span)

    for mention in mentions:
        if mention.begin is None or mention.end is None:
            raise ValueError("A mention requires a markup span")
        language = mention.language or stanza.getXmlLang()
        bodies = [
            body
            for body in stanza.getTags("body")
            if (body.getXmlLang() or stanza.getXmlLang()) == language
        ]
        if not bodies or mention.end > len(bodies[0].getData()):
            raise ValueError("Mention range exceeds its corresponding body")
        markup = next(
            (
                node
                for node in markups
                if (node.getXmlLang() or stanza.getXmlLang()) == language
            ),
            None,
        )
        if markup is None:
            markup = Node(f"{Namespace.MARKUP} markup")
            if language is not None:
                markup.setAttr("xml:lang", language)
            markups.append(markup)
        matching_span = None
        for span in markup.getTags("span", namespace=Namespace.MARKUP):
            begin, end = _range(span)
            if (begin, end) == (mention.begin, mention.end):
                matching_span = span
            elif begin < mention.end and end > mention.begin:
                raise ValueError("Markup spans must not overlap")
        if matching_span is None:
            matching_span = markup.addChild(
                "span",
                attrs={"start": str(mention.begin), "end": str(mention.end)},
                namespace=Namespace.MARKUP,
            )
        attrs = {"type": OCCUPANT if mention.occupant_id is not None else mention.group}
        target = mention.occupant_id if mention.occupant_id is not None else mention.uri
        if target is not None:
            attrs["target"] = target
        if mention.active:
            attrs["active"] = "true"
        node = matching_span.addChild(
            "mention", attrs=attrs, namespace=Namespace.MENTIONS
        )
        _parse_mention(node, matching_span, markup)

    for markup in stanza.getTags("markup", namespace=Namespace.MARKUP):
        stanza.delChild(markup)
    for markup in markups:
        if markup.getChildren():
            stanza.addChild(node=markup)


class Mentions(BaseModule):
    def __init__(self, client: Client) -> None:
        BaseModule.__init__(self, client)
        self.handlers = [
            StanzaHandler(
                name="message",
                callback=self._process_message,
                ns=Namespace.MARKUP,
                priority=15,
            ),
        ]

    def _process_message(
        self, _client: Client, stanza: Message, properties: MessageProperties
    ) -> None:
        properties.mentions = parse_mentions(stanza)
