# This file is part of nbxmpp.
#
# SPDX-License-Identifier: GPL-3.0-or-later

import dataclasses
import unittest
from test.lib.util import StanzaHandlerTest
from unittest.mock import Mock

from nbxmpp.errors import MalformedStanzaError
from nbxmpp.modules.fallback import parse_fallback_indication
from nbxmpp.modules.mentions import MAX_MENTIONS
from nbxmpp.modules.mentions import Mentions
from nbxmpp.modules.mentions import parse_mentions
from nbxmpp.modules.mentions import parse_permissions
from nbxmpp.modules.mentions import set_mentions
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Iq
from nbxmpp.protocol import JID
from nbxmpp.protocol import Message
from nbxmpp.simplexml import Node
from nbxmpp.structs import BodyData
from nbxmpp.structs import Mention
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import StanzaHandler


class MentionsTest(unittest.TestCase):
    def test_round_trip(self):
        mentions = (
            Mention(occupant_id="alice-id", begin=3, end=8, active=True),
            Mention(jid=JID.from_string("room@example.test/Bob"), noping=True),
            Mention(group=Namespace.MENTIONS + "#channel"),
            Mention(group=Namespace.MENTIONS + "#hats", uri="urn:example:reader"),
            Mention(occupant_id="alice-id", begin=3, end=8, language="ja"),
        )
        stanza = Message(body="Hi Alice")
        set_mentions(stanza, mentions)
        parsed = parse_mentions(Message(node=str(stanza)))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.mentions, mentions)
        self.assertEqual(parsed.count, len(mentions))

    def test_empty_and_wrong_namespace(self):
        stanza = Message(body="Hello")
        self.assertIsNone(parse_mentions(stanza))
        stanza.addChild("mention", attrs={"occupantid": "alice"}, namespace="urn:other")
        self.assertIsNone(parse_mentions(stanza))

    def test_permission_request_validates_form_and_sender(self):
        room = JID.from_string("room@example.test")
        form = """<x xmlns='jabber:x:data' type='form'>
          <field var='FORM_TYPE'><value>urn:xmpp:mentions:0</value></field>
          <field var='mentions#count'><value>2</value></field>
          <field var='mentions#individual'><value>participants</value></field>
        </x>"""
        for sender, payload, valid in (
            (str(room), form, True),
            ("other@example.test", form, False),
            (str(room), "", False),
        ):
            generator = Mentions.request_permissions.__wrapped__(Mentions(Mock()), room)
            next(generator)
            request = generator.send(Mock())
            self.assertEqual(request.getTo(), room)
            response = Iq(
                node=f"""<iq from='{sender}' type='result'>
                <query xmlns='urn:xmpp:mentions:0'>{payload}</query></iq>"""
            )
            if valid:
                result = generator.send(response)
                self.assertEqual(result.jid, room)
                self.assertEqual(parse_permissions(result.form).count, 2)
            else:
                with self.assertRaises(MalformedStanzaError):
                    generator.send(response)

    def test_invalid_targets_do_not_lose_message_or_valid_mentions(self):
        stanza = Message(body="hello")
        for attrs in (
            {},
            {"jid": ""},
            {"jid": "a@b", "occupantid": "id"},
            {"jid": "a@b", "mentions": "urn:group"},
            {"occupantid": ""},
            {"mentions": "relative"},
            {"occupantid": "id", "uri": "urn:group"},
        ):
            stanza.addChild("mention", attrs=attrs, namespace=Namespace.MENTIONS)
        stanza.addChild(
            "mention", attrs={"occupantid": "valid"}, namespace=Namespace.MENTIONS
        )
        data = parse_mentions(stanza)
        self.assertEqual(data.mentions, (Mention(occupant_id="valid"),))
        self.assertEqual(data.count, 8)
        self.assertEqual(stanza.getBody(), "hello")

    def test_invalid_ranges_preserve_identity(self):
        for attrs in (
            {"begin": "0"},
            {"end": "1"},
            {"begin": "-1", "end": "4"},
            {"begin": "4", "end": "4"},
            {"begin": "8", "end": "3"},
            {"begin": "NaN", "end": "7"},
            {"begin": "0.5", "end": "7"},
        ):
            with self.subTest(attrs=attrs):
                stanza = Message(body="Alice")
                stanza.addChild(
                    "mention",
                    attrs={"occupantid": "alice", **attrs},
                    namespace=Namespace.MENTIONS,
                )
                self.assertEqual(
                    parse_mentions(stanza).mentions, (Mention(occupant_id="alice"),)
                )

    def test_unknown_modifiers_are_not_interpreted_as_known_modifiers(self):
        stanza = Message(body="Alice")
        node = stanza.addChild(
            "mention", attrs={"occupantid": "alice"}, namespace=Namespace.MENTIONS
        )
        node.addChild("noping", namespace="urn:other")
        mention = parse_mentions(stanza).mentions[0]
        self.assertFalse(mention.noping)
        self.assertEqual(mention.unknown_modifiers, ("{urn:other}noping",))

    def test_replacement_is_atomic(self):
        stanza = Message(body="Alice")
        set_mentions(stanza, [Mention(occupant_id="original")])
        with self.assertRaises(ValueError):
            set_mentions(stanza, [Mention(group="relative")])
        self.assertEqual(
            parse_mentions(stanza).mentions, (Mention(occupant_id="original"),)
        )
        set_mentions(stanza, [])
        self.assertIsNone(parse_mentions(stanza))

    def test_shared_ranges_are_allowed_but_partial_overlap_is_not(self):
        stanza = Message(body="Alice Bob")
        shared = [
            Mention(occupant_id=target, begin=0, end=5) for target in ("alice", "bob")
        ]
        set_mentions(stanza, shared)
        self.assertEqual(parse_mentions(stanza).mentions, tuple(shared))
        with self.assertRaisesRegex(ValueError, "overlap"):
            set_mentions(
                stanza, [*shared, Mention(occupant_id="charlie", begin=3, end=9)]
            )
        self.assertEqual(parse_mentions(stanza).mentions, tuple(shared))

    def test_bounded_work_keeps_wire_count(self):
        stanza = Message(body="Alice")
        for _ in range(MAX_MENTIONS + 1):
            stanza.addChild(
                "mention", attrs={"occupantid": "alice"}, namespace=Namespace.MENTIONS
            )
        self.assertEqual(parse_mentions(stanza).mentions, ())
        self.assertEqual(parse_mentions(stanza).count, MAX_MENTIONS + 1)
        with self.assertRaises(ValueError):
            set_mentions(Message(), [Mention(occupant_id="alice")] * (MAX_MENTIONS + 1))

    def test_real_handler(self):
        properties = MessageProperties(JID.from_string("me@example.test"))
        stanza = Message(body="Alice")
        set_mentions(stanza, [Mention(occupant_id="alice")])
        module = Mentions(Mock())
        module._process_message(Mock(), stanza, properties)
        self.assertEqual(properties.mentions.mentions, (Mention(occupant_id="alice"),))

    def test_models_reject_inconsistent_ranges(self):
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
        mention = Mention(occupant_id="alice", begin=3, end=8)
        self.assertEqual(mention.shifted(2).begin, 5)
        self.assertEqual(mention.without_range().occupant_id, "alice")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            mention.begin = 0

    def test_text_inside_modifier_does_not_drop_the_message(self):
        stanza = Message(
            node="""<message><body>Alice</body>
          <mention xmlns='urn:xmpp:mentions:0' occupantid='alice'>
            text<quiet xmlns='urn:custom'>text</quiet>
          </mention></message>"""
        )
        self.assertEqual(parse_mentions(stanza).mentions[0].occupant_id, "alice")

    def test_permissions(self):
        form = Node(
            node="""<x xmlns="jabber:x:data" type="form">
          <field var="FORM_TYPE"><value>urn:xmpp:mentions:0</value></field>
          <field var="mentions#count"><value>2</value></field>
          <field var="mentions#individual"><value>participants</value></field>
          <field var="mentions#channel"><value>moderators</value></field>
          <field var="mentions#associations"><value>none</value></field>
        </x>"""
        )
        permissions = parse_permissions(form)
        individual = Mention(occupant_id="alice")
        channel = Mention(group=Namespace.MENTIONS + "#channel")
        self.assertTrue(permissions.allows(individual, "participant", 2))
        self.assertFalse(permissions.allows(individual, "visitor", 1))
        self.assertFalse(permissions.allows(individual, "moderator", 3))
        self.assertFalse(permissions.allows(channel, "participant", 1))
        self.assertTrue(permissions.allows(channel, "moderator", 1))
        self.assertFalse(
            permissions.allows(
                Mention(group=Namespace.MENTIONS + "#owner"), "moderator", 1
            )
        )
        for bad in ("-1", "NaN", "1.5", ""):
            form.getTags("field")[1].setTagData("value", bad)
            with self.assertRaises(ValueError):
                parse_permissions(form)

    def test_ranges_follow_reply_fallback_removal(self):

        stanza = Message(
            node="""<message><body>&gt; Bob\n\nHi Alice</body>
          <fallback xmlns="urn:xmpp:fallback:0" for="urn:xmpp:reply:0">
            <body start="0" end="7" />
          </fallback>
          <mention xmlns="urn:xmpp:mentions:0" occupantid="alice" begin="10" end="15"/>
          <mention xmlns="urn:xmpp:mentions:0" occupantid="bob" begin="2" end="5"/>
        </message>"""
        )
        fallbacks = parse_fallback_indication(Mock(), stanza)
        body = BodyData(stanza, fallbacks, {Namespace.REPLY})
        self.assertEqual(body.get(None), "Hi Alice")
        mentions = body.get_mentions(parse_mentions(stanza)).mentions
        self.assertEqual(mentions[0], Mention(occupant_id="alice", begin=3, end=8))
        self.assertIsNone(mentions[1].begin)

    def test_body_bounds_and_language_do_not_change_target(self):
        stanza = Message(body="Hi Alice")
        body = BodyData(stanza)
        set_mentions(
            stanza,
            [
                Mention(occupant_id="alice", begin=0, end=500),
                Mention(occupant_id="bob", begin=0, end=2, language="ja"),
            ],
        )
        mentions = body.get_mentions(parse_mentions(stanza)).mentions
        self.assertEqual([m.occupant_id for m in mentions], ["alice", "bob"])
        self.assertTrue(all(m.begin is None for m in mentions))


class MentionsDispatcherTest(StanzaHandlerTest):
    def test_live_carbon_and_archive_use_the_same_parser(self):
        received = Mock()

        def on_message(client, stanza, properties):
            received(client, stanza, properties)

        self.dispatcher.register_handler(
            StanzaHandler(name="message", callback=on_message, priority=100)
        )
        message = """<message xmlns='jabber:client' from='room@example.test/Bob'
            to='test@test.test' type='groupchat'><body>Hello Alice</body>
            <mention xmlns='urn:xmpp:mentions:0' occupantid='alice' begin='6' end='11'/>
            </message>"""
        for xml in (
            message,
            """<message xmlns='jabber:client' from='test@test.test'>
              <received xmlns='urn:xmpp:carbons:2'>
                <forwarded xmlns='urn:xmpp:forward:0'>"""
            + message
            + """
                </forwarded></received></message>""",
            """<message xmlns='jabber:client' from='room@example.test'>
              <result xmlns='urn:xmpp:mam:2' queryid='query' id='archived'>
                <forwarded xmlns='urn:xmpp:forward:0'>
                  <delay xmlns='urn:xmpp:delay' stamp='2026-10-25T12:00:00Z'/>
                  """
            + message
            + """
                </forwarded></result></message>""",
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
