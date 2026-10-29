from test.lib.util import StanzaHandlerTest

from nbxmpp.modules.bookmarks.util import build_conference_node
from nbxmpp.modules.bookmarks.util import parse_bookmark
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import JID
from nbxmpp.simplexml import XML2Node
from nbxmpp.structs import BookmarkData
from nbxmpp.structs import PubSubEventData
from nbxmpp.structs import StanzaHandler


class BookmarkTest(StanzaHandlerTest):

    def test_bookmark_1_parsing(self):
        def _on_message(_con, _stanza, properties):

            data = [
                BookmarkData(
                    jid=JID.from_string("theplay@conference.shakespeare.lit"),
                    name="The Play's the Thing",
                    autojoin=True,
                    password="pass",  # noqa: S106
                    nick="JC",
                ),
                BookmarkData(
                    jid=JID.from_string("second@conference.shakespeare.lit"),
                    name="Second room",
                    autojoin=False,
                    password=None,
                    nick=None,
                ),
            ]

            pubsub_event = PubSubEventData(
                node="storage:bookmarks",
                id="current",
                item=None,
                data=data,
                deleted=False,
                retracted=False,
                purged=False,
            )

            # We cant compare Node objects
            pubsub_event_ = properties.pubsub_event._replace(item=None)
            self.assertEqual(pubsub_event, pubsub_event_)

        event = """
            <message from='test@test.test'>
                <event xmlns='http://jabber.org/protocol/pubsub#event'>
                    <items node='storage:bookmarks'>
                        <item id='current'>
                            <storage xmlns='storage:bookmarks'>
                                <conference name='The Play&apos;s the Thing'
                                            autojoin='true'
                                            jid='theplay@conference.shakespeare.lit'>
                                    <password>pass</password>
                                    <nick>JC</nick>
                                </conference>
                                <conference name='Second room'
                                            autojoin='0'
                                            jid='second@conference.shakespeare.lit'>
                                </conference>
                            </storage>
                        </item>
                    </items>
                </event>
            </message>
        """

        self.dispatcher.register_handler(
            StanzaHandler(
                name="message", callback=_on_message, ns=Namespace.PUBSUB_EVENT
            )
        )

        self.dispatcher.process_data(event)

    def test_bookmark_2_parsing(self):
        def _on_message(_con, _stanza, properties):

            data = BookmarkData(
                jid=JID.from_string("theplay@conference.shakespeare.lit"),
                name="The Play's the Thing",
                autojoin=True,
                password=None,
                nick="JC",
            )

            pubsub_event = PubSubEventData(
                node="urn:xmpp:bookmarks:0",
                id="theplay@conference.shakespeare.lit",
                item=None,
                data=data,
                deleted=False,
                retracted=False,
                purged=False,
            )

            # We cant compare Node objects
            pubsub_event_ = properties.pubsub_event._replace(item=None)
            self.assertEqual(pubsub_event, pubsub_event_)

        event = """
            <message from='test@test.test'>
                <event xmlns='http://jabber.org/protocol/pubsub#event'>
                    <items node='urn:xmpp:bookmarks:0'>
                        <item id='theplay@conference.shakespeare.lit'>
                            <conference xmlns='urn:xmpp:bookmarks:0'
                                        name='The Play&apos;s the Thing'
                                        autojoin='1'>
                                <nick>JC</nick>
                            </conference>
                        </item>
                    </items>
                </event>
            </message>
        """

        self.dispatcher.register_handler(
            StanzaHandler(
                name="message", callback=_on_message, ns=Namespace.PUBSUB_EVENT
            )
        )

        self.dispatcher.process_data(event)

    def test_parse_pinning(self):
        base = """
            <item id='theplay@conference.shakespeare.lit'>
                <conference xmlns='urn:xmpp:bookmarks:1'
                            name='The Play&apos;s the Thing'
                            autojoin='1'>
                    <nick>JC</nick>
                    <extensions>
                    {pinned}
                    </extensions>
                </conference>
            </item>"""
        assert not parse_bookmark(XML2Node(base.format(pinned=""))).pinned
        assert parse_bookmark(XML2Node(base.format(pinned=_PINNED_XML))).pinned

    def test_unpin_removes_pinned_element(self):
        extensions = XML2Node(
            f"<extensions>{_PINNED_XML}{_EXAMPLE_EXTENSION_XML}</extensions>"
        )
        bookmark = BookmarkData(jid=_EXAMPLE_JID, pinned=False, extensions=extensions)
        ext = build_conference_node(bookmark).getTag("extensions")
        assert ext.getTag("pinned", namespace=Namespace.BOOKMARK_PINNING) is None

    def test_unpin_does_not_mutate_input(self):
        extensions = XML2Node(
            f"<extensions>{_PINNED_XML}{_EXAMPLE_EXTENSION_XML}</extensions>"
        )
        bookmark = BookmarkData(jid=_EXAMPLE_JID, pinned=False, extensions=extensions)
        build_conference_node(bookmark)
        assert bookmark.extensions is not None
        assert (
            bookmark.extensions.getTag("pinned", namespace=Namespace.BOOKMARK_PINNING)
            is not None
        )
        assert bookmark.extensions.getTag("other", namespace=_OTHER_NS) is not None

    def test_unpin_only_pinned_leaves_no_extensions(self):
        extensions = XML2Node(f"<extensions>{_PINNED_XML}</extensions>")
        bookmark = BookmarkData(jid=_EXAMPLE_JID, pinned=False, extensions=extensions)
        assert build_conference_node(bookmark).getTag("extensions") is None

    def test_pin_adds_pinned_and_keeps_other_children(self):
        extensions = XML2Node(f"<extensions>{_EXAMPLE_EXTENSION_XML}</extensions>")
        bookmark = BookmarkData(jid=_EXAMPLE_JID, pinned=True, extensions=extensions)
        ext = build_conference_node(bookmark).getTag("extensions")
        assert ext.getTag("pinned", namespace=Namespace.BOOKMARK_PINNING) is not None
        assert ext.getTag("other", namespace=_OTHER_NS) is not None

    def test_pin_twice_adds_only_one_pinned(self):
        extensions = XML2Node(f"<extensions>{_PINNED_XML}</extensions>")
        bookmark = BookmarkData(jid=_EXAMPLE_JID, pinned=True, extensions=extensions)
        ext = build_conference_node(bookmark).getTag("extensions")
        assert len(ext.getTags("pinned", namespace=Namespace.BOOKMARK_PINNING)) == 1

    def test_pin_without_extensions_creates_pinned(self):
        bookmark = BookmarkData(jid=_EXAMPLE_JID, pinned=True, extensions=None)
        ext = build_conference_node(bookmark).getTag("extensions")
        assert ext is not None
        assert ext.getTag("pinned", namespace=Namespace.BOOKMARK_PINNING) is not None


_PINNED_XML = "<pinned xmlns='urn:xmpp:bookmarks-pinning:0'/>"
_OTHER_NS = "urn:example:other:0"
_EXAMPLE_EXTENSION_XML = f"<other xmlns='{_OTHER_NS}'/>"
_EXAMPLE_JID = JID.from_string("room@example.org")
