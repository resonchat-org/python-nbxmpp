import unittest
from base64 import b64encode

from nbxmpp.errors import MalformedStanzaError
from nbxmpp.modules.omemo_pq import _make_bundle
from nbxmpp.modules.omemo_pq import _make_devicelist
from nbxmpp.modules.omemo_pq import _parse_bundle
from nbxmpp.modules.omemo_pq import _parse_devicelist
from nbxmpp.modules.omemo_pq import _parse_omemo_pq_message
from nbxmpp.modules.omemo_pq import create_omemo_pq_message
from nbxmpp.modules.omemo_pq import get_key_transport_message
from nbxmpp.modules.omemo_pq import MAX_DEVICES
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Message
from nbxmpp.simplexml import Node
from nbxmpp.structs import OMEMOPQAuth
from nbxmpp.structs import OMEMOPQBundle
from nbxmpp.structs import OMEMOPQMessage

NS = Namespace.OMEMO_PQ
AUTH = OMEMOPQAuth(pq_ik=b"\x11" * 2592, pq_sig=b"\x22" * 4627, ik_sig=b"\x33" * 64)
KEM = b"\x0a" + b"\x44" * 1568


def _b64(data: bytes) -> str:
    return b64encode(data).decode()


def _wire(stanza: Message) -> Message:
    return Message(node=str(stanza))


def _message(header: str, extra: str = "", *, sid: str = "42") -> Message:
    return Message(
        node=f"<message xmlns='jabber:client'><encrypted xmlns='{NS}'>"
        f"<header sid='{sid}'>{header}</header>{extra}</encrypted></message>"
    )


def _bundle(**changes) -> OMEMOPQBundle:
    bundle = OMEMOPQBundle(
        device_id=7,
        ik=b"\x05" + b"\x01" * 32,
        spk={"id": 1, "key": b"\x05" + b"\x02" * 32},
        spk_signature=b"\x03" * 64,
        otpks=[{"id": 5, "key": b"\x05" + b"\x04" * 32, "sig": None}],
        kem_spk={"id": 2, "key": KEM, "sig": b"\x06" * 64},
        kem_otpks=[{"id": 3, "key": KEM, "sig": b"\x07" * 64}],
        pq_ik=AUTH.pq_ik,
        pq_sig=AUTH.pq_sig,
        ik_sig=AUTH.ik_sig,
    )
    return bundle._replace(**changes)


def _item(bundle_node: Node) -> Node:
    return Node(node=f"<item id='current'>{bundle_node}</item>")


class OMEMOPQMessageTest(unittest.TestCase):

    def test_roundtrip(self):
        message = OMEMOPQMessage(
            sid=42,
            keys={
                "bob@ex": {7: (b"k7", True), 8: (b"k8", False)},
                "alice@ex": {9: (b"k9", True)},
            },
            payload=b"payload",
            commit=b"c" * 64,
            pq_auth=AUTH,
        )
        stanza = Message(typ="chat", to="bob@ex")
        create_omemo_pq_message(stanza, message)
        wire = _wire(stanza)

        encrypted = wire.getTag("encrypted", namespace=NS)
        self.assertIsNotNone(encrypted.getTag("commit", namespace=NS))
        self.assertIsNone(encrypted.getTag("header").getTag("commit"))
        self.assertIsNotNone(wire.getTag("encryption", namespace=Namespace.EME))
        self.assertIsNotNone(wire.getTag("store", namespace=Namespace.HINTS))
        self.assertIsNotNone(wire.getBody())

        parsed = _parse_omemo_pq_message(wire)
        self.assertEqual(parsed.sid, 42)
        self.assertEqual(parsed.keys, message.keys)
        self.assertEqual(parsed.payload, b"payload")
        self.assertEqual(parsed.commit, message.commit)
        self.assertEqual(parsed.pq_auth, AUTH)
        self.assertEqual(
            parsed.entries,
            (
                ("bob@ex", 7, b"k7", True),
                ("bob@ex", 8, b"k8", False),
                ("alice@ex", 9, b"k9", True),
            ),
        )

    def test_key_transport_has_no_fallback_body(self):
        message = OMEMOPQMessage(
            sid=42, keys={"bob@ex": {7: (b"k", False)}}, payload=b"p"
        )
        stanza = _wire(get_key_transport_message("chat", "bob@ex", message))
        self.assertIsNone(stanza.getBody())
        self.assertIsNotNone(stanza.getTag("store", namespace=Namespace.HINTS))
        self.assertIsNotNone(stanza.getTag("encryption", namespace=Namespace.EME))

    def test_only_kex_true_is_kex(self):
        parsed = _parse_omemo_pq_message(
            _message(
                "<keys jid='bob@ex'>"
                f"<key rid='1' kex='1'>{_b64(b'a')}</key>"
                f"<key rid='2' kex='True'>{_b64(b'b')}</key>"
                f"<key rid='3' kex='true'>{_b64(b'c')}</key>"
                "</keys>"
            )
        )
        self.assertEqual([kex for *_rest, kex in parsed.entries], [False, False, True])

    def test_invalid_sender_device_id(self):
        for sid in ("0", "-1", "2147483648", "invalid"):
            with self.subTest(sid=sid), self.assertRaises(MalformedStanzaError):
                _parse_omemo_pq_message(
                    _message(
                        "<keys jid='bob@ex'><key rid='1'>YQ==</key></keys>", sid=sid
                    )
                )

    def test_duplicate_rid_keeps_all_entries(self):
        parsed = _parse_omemo_pq_message(
            _message(
                "<keys jid='bob@ex/res'>"
                f"<key rid='1'>{_b64(b'first')}</key>"
                f"<key rid='1' kex='true'>{_b64(b'second')}</key>"
                "</keys>"
            )
        )
        self.assertEqual(parsed.keys, {"bob@ex": {1: (b"first", False)}})
        self.assertEqual(len(parsed.entries), 2)

    def test_keys_outside_keys_or_namespace_are_ignored(self):
        with self.assertRaises(MalformedStanzaError):
            _parse_omemo_pq_message(
                _message(
                    f"<key rid='1'>{_b64(b'a')}</key>"
                    "<keys jid='bob@ex'>"
                    f"<key xmlns='other' rid='2'>{_b64(b'b')}</key>"
                    "</keys>"
                )
            )

    def test_legacy_omemo_is_not_pq(self):
        stanza = Message(
            node="<message xmlns='jabber:client'>"
            "<encrypted xmlns='eu.siacs.conversations.axolotl'>"
            "<header sid='42'><key rid='1'>YQ==</key></header></encrypted></message>"
        )
        with self.assertRaises(MalformedStanzaError):
            _parse_omemo_pq_message(stanza)

    def test_malformed_pq_auth_is_not_returned(self):
        auth = (
            "<pq-auth>"
            f"<pq-ik type='ML-DSA-87'>{_b64(b'x' * 2591)}</pq-ik>"
            f"<pq-sig>{_b64(AUTH.pq_sig)}</pq-sig><ik-sig>{_b64(AUTH.ik_sig)}</ik-sig>"
            "</pq-auth>"
        )
        keys = f"<keys jid='bob@ex'><key rid='1' kex='true'>{_b64(b'a')}</key></keys>"
        with self.assertLogs("nbxmpp.m.omemo_pq", "WARNING"):
            parsed = _parse_omemo_pq_message(_message(keys + auth))
        self.assertIsNone(parsed.pq_auth)

    def test_invalid_key_siblings_do_not_discard_valid_entries(self):
        with self.assertLogs("nbxmpp.m.omemo_pq", "WARNING"):
            parsed = _parse_omemo_pq_message(
                _message(
                    "<keys jid='bob@ex'>"
                    "<key rid='invalid'>YQ==</key>"
                    "<key rid='1'>a</key>"
                    "<key rid='2'>Yg==</key>"
                    "</keys>"
                )
            )
        self.assertEqual(parsed.entries, (("bob@ex", 2, b"b", False),))


class OMEMOPQBundleTest(unittest.TestCase):

    def test_roundtrip(self):
        # Children are written without xmlns and inherit the bundle's.
        bundle = _bundle()
        self.assertEqual(_parse_bundle(_item(_make_bundle(bundle)), 7), bundle)

    def test_foreign_namespace_children_are_ignored(self):
        xml = str(_make_bundle(_bundle())).replace("<spk ", "<spk xmlns='other' ", 1)
        with self.assertRaises(MalformedStanzaError):
            _parse_bundle(Node(node=f"<item>{xml}</item>"), 7)

    def test_kyber_kem_spk_is_refused(self):
        item = _item(
            _make_bundle(
                _bundle(kem_spk={"id": 2, "key": b"\x08" + KEM[1:], "sig": b"s"})
            )
        )
        with self.assertRaises(MalformedStanzaError):
            _parse_bundle(item, 7)

    def test_invalid_optional_prekeys_do_not_discard_bundle(self):
        node = _make_bundle(
            _bundle(
                kem_otpks=[
                    {"id": 3, "key": KEM, "sig": b"\x07" * 64},
                    {"id": 4, "key": b"\x08" + KEM[1:], "sig": b"\x07" * 64},
                ]
            )
        )
        prekeys = node.getTag("kem-prekeys")
        prekeys.addChild(
            "kem-pk", attrs={"id": "5", "type": "Kyber1024", "sig": "AA=="}
        ).addData(_b64(KEM))
        prekeys.addChild("kem-pk", attrs={"id": "6", "sig": "AA=="}).addData("a")
        prekeys.addChild("kem-pk", attrs={"id": "7", "sig": "AA=="}).addData(
            _b64(KEM[:-1])
        )
        ec_prekeys = node.getTag("prekeys")
        ec_prekeys.addChild("pk", attrs={"id": "6"}).addData("a")
        bundle = _parse_bundle(_item(node), 7)
        self.assertEqual(bundle.otpks, _bundle().otpks)
        self.assertEqual([k["id"] for k in bundle.kem_otpks], [3])


class OMEMOPQDevicelistTest(unittest.TestCase):

    def test_parse_validates_and_dedups(self):
        item = Node(
            node=f"<item><devices xmlns='{NS}'>"
            "<device id='5'/><device id='5'/><device id='0'/><device id='2147483648'/>"
            "<device id='\u00b9'/><device id='x'/><device/><device id='6' xmlns='other'/>"
            "<device id='7'/></devices></item>"
        )
        self.assertEqual(_parse_devicelist(item), [5, 7])

    def test_make_caps_and_keeps_order(self):
        devices = list(range(200, 0, -1))
        node = _make_devicelist(devices)
        item = Node(node=f"<item>{node}</item>")
        self.assertEqual(_parse_devicelist(item), devices[:MAX_DEVICES])

    def test_parse_limit_applies_to_valid_unique_devices(self):
        duplicates = "<device id='1'/>" * MAX_DEVICES
        oversized = f"<device id='{'9' * 5000}'/>"
        devices = "".join(f"<device id='{i}'/>" for i in range(2, MAX_DEVICES + 2))
        item = Node(
            node=f"<item><devices xmlns='{NS}'>"
            f"{duplicates}{oversized}{devices}</devices></item>"
        )
        self.assertEqual(_parse_devicelist(item), list(range(1, MAX_DEVICES + 1)))


if __name__ == "__main__":
    unittest.main()
