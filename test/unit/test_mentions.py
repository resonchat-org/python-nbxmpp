# This file is part of nbxmpp.
#
# SPDX-License-Identifier: GPL-3.0-or-later

import dataclasses
import unittest
from test.lib.util import StanzaHandlerTest
from unittest.mock import Mock

from nbxmpp.modules.fallback import parse_fallback_indication
from nbxmpp.modules.mentions import MAX_MENTIONS
from nbxmpp.modules.mentions import MAX_SPANS
from nbxmpp.modules.mentions import Mentions
from nbxmpp.modules.mentions import parse_mentions
from nbxmpp.modules.mentions import set_mentions
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.structs import BodyData
from nbxmpp.structs import Mention
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import StanzaHandler


def sample(contents, *, span="start='3' end='8'", language=""):
    return Message(
        node=f"""<message type='groupchat'><body>Hi Alice and Bob</body>
      <markup xmlns='urn:xmpp:markup:0' {language}>
        <span {span}>{contents}</span>
      </markup></message>"""
    )


def occupant(target="alice-id", **kwargs):
    return Mention(occupant_id=target, begin=3, end=8, **kwargs)


class MentionsTest(unittest.TestCase):
    def test_round_trip_and_exact_new_wire_format(self):
        mentions = (
            occupant(active=True),
            occupant("second-id"),
            Mention(
                group=Namespace.MENTIONS + "#hats",
                uri="urn:example:reader",
                begin=13,
                end=16,
            ),
        )
        stanza = Message(body="Hi Alice and Bob")
        set_mentions(stanza, mentions)
        parsed = parse_mentions(Message(node=str(stanza)))
        self.assertEqual(parsed.mentions, mentions)
        self.assertEqual(parsed.count, 3)
        self.assertEqual(stanza.getTags("mention", namespace=Namespace.MENTIONS), [])
        markup = stanza.getTag("markup", namespace=Namespace.MARKUP)
        spans = markup.getTags("span", namespace=Namespace.MARKUP)
        self.assertEqual(len(spans), 2)
        nodes = spans[0].getTags("mention", namespace=Namespace.MENTIONS)
        self.assertEqual(
            nodes[0].getAttrs(),
            {
                "type": Namespace.MENTIONS + "#occupant",
                "target": "alice-id",
                "active": "true",
            },
        )

    def test_old_format_is_not_accepted(self):
        stanza = Message(
            node="""<message><body>Alice</body>
          <mention xmlns='urn:xmpp:mentions:0' occupantid='alice' begin='0' end='5'/>
        </message>"""
        )
        self.assertIsNone(parse_mentions(stanza))
        stanza = sample("<mention xmlns='urn:xmpp:mentions:0' occupantid='alice'/>")
        self.assertEqual(parse_mentions(stanza).mentions, ())

    def test_wrong_namespace_is_not_a_mention(self):
        self.assertIsNone(
            parse_mentions(sample("<mention xmlns='urn:other' type='urn:test'/>"))
        )

    def test_missing_type_and_bad_targets_do_not_drop_message(self):
        contents = """
          <mention xmlns='urn:xmpp:mentions:0'/>
          <mention xmlns='urn:xmpp:mentions:0' type='relative'/>
          <mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant'/>
          <mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#channel' target='other-room'/>
          <mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#hats' target='relative'/>
          <mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='valid'/>
        """
        stanza = sample(contents)
        self.assertEqual(parse_mentions(stanza).mentions, (occupant("valid"),))
        self.assertEqual(parse_mentions(stanza).count, 6)
        self.assertEqual(stanza.getBody(), "Hi Alice and Bob")

    def test_active_uses_xml_boolean_attribute_not_child(self):
        for value, expected in (
            ("true", True),
            ("1", True),
            ("false", False),
            ("0", False),
        ):
            with self.subTest(value=value):
                stanza = sample(
                    f"<mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice' active='{value}'/>"
                )
                self.assertEqual(parse_mentions(stanza).mentions[0].active, expected)
        stanza = sample(
            "<mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice' active='yes'/>"
        )
        self.assertEqual(parse_mentions(stanza).mentions, ())

    def test_unknown_markup_attributes_and_children_are_ignored(self):
        stanza = sample(
            """<mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice' extra='future'>
            <quiet xmlns='urn:custom'/></mention>"""
        )
        self.assertEqual(parse_mentions(stanza).mentions, (occupant("alice"),))

    def test_all_new_role_and_affiliation_types_round_trip(self):
        for suffix in (
            "channel",
            "moderators",
            "participants",
            "visitors",
            "owners",
            "admins",
            "members",
            "none",
        ):
            with self.subTest(suffix=suffix):
                mention = Mention(
                    group=Namespace.MENTIONS + "#" + suffix, begin=0, end=2
                )
                stanza = Message(body="Hi")
                set_mentions(stanza, [mention])
                self.assertEqual(parse_mentions(stanza).mentions, (mention,))

    def test_invalid_span_ranges_are_not_hidden_mentions(self):
        for span in (
            "",
            "start='0'",
            "start='-1' end='4'",
            "start='4' end='4'",
            "start='8' end='3'",
            "start='NaN' end='7'",
            "start='0.5' end='7'",
        ):
            with self.subTest(span=span):
                stanza = sample(
                    "<mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice'/>",
                    span=span,
                )
                self.assertEqual(parse_mentions(stanza).mentions, ())

    def test_replacement_is_atomic(self):
        stanza = Message(body="Hi Alice")
        set_mentions(stanza, [occupant()])
        original = str(stanza)
        for mention in (
            occupant("bad", active=False),
            Mention(group="relative", begin=0, end=2),
            Mention(occupant_id="hidden"),
        ):
            if mention.occupant_id == "bad":
                mention = dataclasses.replace(mention, end=500)
            with self.subTest(mention=mention), self.assertRaises(ValueError):
                set_mentions(stanza, [mention])
            self.assertEqual(str(stanza), original)
        set_mentions(stanza, [])
        self.assertIsNone(parse_mentions(stanza))

    def test_non_mention_markup_survives_replacement(self):
        stanza = sample("<emphasis/>")
        set_mentions(stanza, [occupant()])
        markup = stanza.getTag("markup", namespace=Namespace.MARKUP)
        self.assertEqual(len(markup.getTags("span")), 1)
        self.assertIsNotNone(markup.getTag("span").getTag("emphasis"))
        set_mentions(stanza, [])
        markup = stanza.getTag("markup", namespace=Namespace.MARKUP)
        self.assertIsNotNone(markup.getTag("span").getTag("emphasis"))

    def test_shared_range_is_one_span_partial_overlap_is_rejected(self):
        stanza = Message(body="Hi Alice and Bob")
        shared = [occupant("alice"), occupant("second")]
        set_mentions(stanza, shared)
        self.assertEqual(len(stanza.getTag("markup").getTags("span")), 1)
        with self.assertRaisesRegex(ValueError, "overlap"):
            set_mentions(
                stanza, [*shared, Mention(occupant_id="third", begin=6, end=10)]
            )
        self.assertEqual(parse_mentions(stanza).mentions, tuple(shared))

    def test_inbound_overlapping_spans_are_not_interpreted(self):
        stanza = sample(
            "<mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice'/>"
        )
        stanza.getTag("markup").addChild(
            "span", attrs={"start": "5", "end": "10"}, namespace=Namespace.MARKUP
        ).addChild("emphasis", namespace=Namespace.MARKUP)
        self.assertEqual(parse_mentions(stanza).mentions, ())

    def test_bounded_work_keeps_wire_count(self):
        stanza = sample(
            "".join(
                "<mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice'/>"
                for _ in range(MAX_MENTIONS + 1)
            )
        )
        self.assertEqual(parse_mentions(stanza).mentions, ())
        self.assertEqual(parse_mentions(stanza).count, MAX_MENTIONS + 1)
        with self.assertRaises(ValueError):
            set_mentions(Message(body="Hi Alice"), [occupant()] * (MAX_MENTIONS + 1))

    def test_real_handler(self):
        properties = MessageProperties(JID.from_string("me@example.test"))
        stanza = Message(body="Hi Alice")
        set_mentions(stanza, [occupant()])
        Mentions(Mock())._process_message(Mock(), stanza, properties)
        self.assertEqual(properties.mentions.mentions, (occupant(),))

    def test_models_are_immutable_and_reject_bad_ranges(self):
        for values in (
            {},
            {"occupant_id": ""},
            {"occupant_id": "a", "begin": 1},
            {"occupant_id": "a", "begin": 2, "end": 1},
            {"occupant_id": "a", "begin": 0.5, "end": 2},
            {"occupant_id": "a", "begin": False, "end": 2},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                Mention(**values)
        mention = occupant()
        self.assertEqual(mention.shifted(2).begin, 5)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            mention.begin = 0

    def test_ranges_follow_reply_fallback_removal(self):
        stanza = Message(
            node="""<message><body>&gt; Bob\n\nHi Alice</body>
          <fallback xmlns='urn:xmpp:fallback:0' for='urn:xmpp:reply:0'><body start='0' end='7'/></fallback>
          <markup xmlns='urn:xmpp:markup:0'>
            <span start='10' end='15'><mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice'/></span>
            <span start='2' end='5'><mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='bob'/></span>
          </markup></message>"""
        )
        body = BodyData(
            stanza, parse_fallback_indication(Mock(), stanza), {Namespace.REPLY}
        )
        self.assertEqual(body.get(None), "Hi Alice")
        mentions = body.get_mentions(parse_mentions(stanza)).mentions
        self.assertEqual(mentions[0], occupant("alice"))
        self.assertIsNone(mentions[1].begin)

    def test_language_and_unicode_codepoints(self):
        stanza = Message(body="Hi Alice")
        stanza.addChild("body", attrs={"xml:lang": "ja"}, payload=["\U0001F433 whale"])
        mention = Mention(occupant_id="whale", begin=2, end=7, language="ja")
        set_mentions(stanza, [occupant(), mention])
        self.assertEqual(parse_mentions(stanza).mentions, (occupant(), mention))

    def test_body_selection_drops_out_of_bounds_or_other_language_mentions(self):
        stanza = sample(
            "<mention xmlns='urn:xmpp:mentions:0' "
            "type='urn:xmpp:mentions:0#occupant' target='alice'/>",
            span="start='3' end='500'",
        )
        data = BodyData(stanza).get_mentions(parse_mentions(stanza))
        self.assertEqual(data.mentions, ())
        self.assertEqual(data.count, 1)
        stanza = Message(body="Hi Alice")
        stanza.addChild("body", attrs={"xml:lang": "ja"}, payload=["Hi Alice"])
        set_mentions(stanza, [occupant(language="ja")])
        self.assertEqual(
            BodyData(stanza).get_mentions(parse_mentions(stanza)).mentions, ()
        )

    def test_oversized_span_budget_is_not_actionable(self):
        stanza = Message(body="A" * (MAX_SPANS + 1))
        markup = stanza.addChild("markup", namespace=Namespace.MARKUP)
        for index in range(MAX_SPANS + 1):
            markup.addChild(
                "span",
                attrs={"start": str(index), "end": str(index + 1)},
                namespace=Namespace.MARKUP,
            )
        self.assertEqual(parse_mentions(stanza).mentions, ())
        self.assertGreater(parse_mentions(stanza).count, MAX_MENTIONS)

    def test_serialization_preserves_unrelated_blocks_and_unknown_extensions(self):
        stanza = sample("<emphasis/><future xmlns='urn:example:markup'/>")
        markup = stanza.getTag("markup", namespace=Namespace.MARKUP)
        markup.addChild(
            "bcode", attrs={"start": "9", "end": "12"}, namespace=Namespace.MARKUP
        )
        set_mentions(stanza, [occupant()])
        set_mentions(stanza, [])
        markup = stanza.getTag("markup", namespace=Namespace.MARKUP)
        self.assertIsNotNone(markup.getTag("bcode", namespace=Namespace.MARKUP))
        self.assertIsNotNone(
            markup.getTag("span").getTag("future", namespace="urn:example:markup")
        )


class MentionsDispatcherTest(StanzaHandlerTest):
    def test_live_carbon_and_archive_use_the_same_parser(self):
        received = Mock()

        def on_message(client, stanza, properties):
            received(client, stanza, properties)

        self.dispatcher.register_handler(
            StanzaHandler(name="message", callback=on_message, priority=100)
        )
        message = """<message xmlns='jabber:client' from='room@example.test/Bob' to='test@test.test' type='groupchat'><body>Hello Alice</body>
          <markup xmlns='urn:xmpp:markup:0'><span start='6' end='11'>
            <mention xmlns='urn:xmpp:mentions:0' type='urn:xmpp:mentions:0#occupant' target='alice'/>
          </span></markup></message>"""
        for xml in (
            message,
            "<message xmlns='jabber:client' from='test@test.test'><received xmlns='urn:xmpp:carbons:2'><forwarded xmlns='urn:xmpp:forward:0'>"
            + message
            + "</forwarded></received></message>",
            "<message xmlns='jabber:client' from='room@example.test'><result xmlns='urn:xmpp:mam:2' queryid='query' id='archived'><forwarded xmlns='urn:xmpp:forward:0'><delay xmlns='urn:xmpp:delay' stamp='2026-10-25T12:00:00Z'/>"
            + message
            + "</forwarded></result></message>",
        ):
            with self.subTest(xml=xml):
                received.reset_mock()
                self.dispatcher.dispatch(Message(node=xml))
                received.assert_called_once()
                properties = received.call_args.args[2]
                self.assertEqual(
                    properties.mentions.mentions,
                    (Mention(occupant_id="alice", begin=6, end=11),),
                )
                self.assertEqual(properties.body, "Hello Alice")
