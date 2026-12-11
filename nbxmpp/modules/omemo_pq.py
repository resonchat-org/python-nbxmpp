# Copyright (C) 2026 ResonChat contributors.
#
# This file is part of nbxmpp.
#
# SPDX-License-Identifier: AGPL-3.0-only

"""OMEMO-PQXDH (urn:monocles:omemo-pq:1) wire helpers — parallel to modules.omemo."""

from __future__ import annotations

from typing import Literal
from typing import TYPE_CHECKING

import logging
from collections.abc import Iterable

from nbxmpp.errors import MalformedStanzaError
from nbxmpp.modules.base import BaseModule
from nbxmpp.modules.omemo import cleanup_stanza
from nbxmpp.modules.util import finalize
from nbxmpp.modules.util import raise_if_error
from nbxmpp.namespaces import Namespace
from nbxmpp.protocol import Message
from nbxmpp.protocol import Node
from nbxmpp.protocol import NodeProcessed
from nbxmpp.structs import MessageProperties
from nbxmpp.structs import OMEMOPQAuth
from nbxmpp.structs import OMEMOPQBundle
from nbxmpp.structs import OMEMOPQMessage
from nbxmpp.structs import StanzaHandler
from nbxmpp.task import iq_request_task
from nbxmpp.util import b64decode
from nbxmpp.util import b64encode

if TYPE_CHECKING:
    from nbxmpp.client import Client

MAX_DEVICES = 128
MAX_KEYS_PER_BLOCK = 128

log = logging.getLogger("nbxmpp.m.omemo_pq")


class OMEMOPQ(BaseModule):
    _depends = {
        "publish": "PubSub",
        "request_items": "PubSub",
        "request_item": "PubSub",
    }

    def __init__(self, client: Client) -> None:
        BaseModule.__init__(self, client)
        self._client = client
        self.handlers = [
            StanzaHandler(
                name="message",
                callback=self._process_omemo_pq_devicelist,
                ns=Namespace.PUBSUB_EVENT,
                priority=16,
            ),
            StanzaHandler(
                name="message",
                callback=self._process_omemo_pq_message,
                ns=Namespace.OMEMO_PQ,
                priority=7,
            ),
        ]

    def _process_omemo_pq_message(
        self, _client: Client, stanza: Message, properties: MessageProperties
    ) -> None:
        try:
            properties.omemo_pq = _parse_omemo_pq_message(stanza)
            self._log.info("Received PQ OMEMO2 message")
        except MalformedStanzaError as error:
            self._log.warning(error)
            return

    def _process_omemo_pq_devicelist(
        self, _client: Client, stanza: Message, properties: MessageProperties
    ) -> None:
        if not properties.is_pubsub_event:
            return
        if properties.pubsub_event.node != Namespace.OMEMO_PQ_DEVICES:
            return
        item = properties.pubsub_event.item
        if item is None:
            return
        try:
            devices = _parse_devicelist(item)
        except MalformedStanzaError as error:
            self._log.warning(error)
            raise NodeProcessed
        pubsub_event = properties.pubsub_event._replace(data=devices)
        properties.pubsub_event = pubsub_event

    @iq_request_task
    def set_devicelist(
        self, devicelist: Iterable[int] | None = None, public: bool = True
    ):
        task = yield
        access_model = "open" if public else "presence"
        options = {
            "pubsub#persist_items": "true",
            "pubsub#access_model": access_model,
        }
        result = yield self.publish(
            Namespace.OMEMO_PQ_DEVICES,
            _make_devicelist(devicelist),
            id_="current",
            options=options,
            force_node_options=True,
        )
        yield finalize(task, result)

    @iq_request_task
    def request_devicelist(self, jid: str | None = None):
        task = yield
        items = yield self.request_items(
            Namespace.OMEMO_PQ_DEVICES, max_items=1, jid=jid
        )
        raise_if_error(items)
        if not items:
            yield task.set_result(None)
        yield _parse_devicelist(items[0])

    @iq_request_task
    def set_bundle(self, bundle: OMEMOPQBundle, public: bool = True):
        task = yield
        access_model = "open" if public else "presence"
        # One item per device id; a max_items=1 default would let each device's
        # publish evict the bundles of our other devices.
        options = {
            "pubsub#persist_items": "true",
            "pubsub#access_model": access_model,
            "pubsub#max_items": "max",
        }
        result = yield self.publish(
            Namespace.OMEMO_PQ_BUNDLES,
            _make_bundle(bundle),
            id_=str(bundle.device_id),
            options=options,
            force_node_options=True,
        )
        yield finalize(task, result)

    @iq_request_task
    def request_bundle(self, jid: str, device_id: int):
        task = yield
        item = yield self.request_item(
            Namespace.OMEMO_PQ_BUNDLES, id_=str(device_id), jid=jid
        )
        raise_if_error(item)
        if item is None:
            yield task.set_result(None)
        yield _parse_bundle(item, device_id)


def _b64(node: Node | None, label: str, item: Node) -> bytes:
    if node is None:
        raise MalformedStanzaError(f"missing {label}", item)
    try:
        return b64decode(node.getData())
    except Exception as error:
        raise MalformedStanzaError(f"failed to decode {label}: {error}", item)


def _key_is_kex(kn: Node) -> bool:
    # Exactly kex='true': only those enter the pq-auth transcript (monocles
    # recordKexEntries), so any other spelling must not be a kex either.
    return kn.getAttr("kex") == "true"


def _parse_pq_auth(node: Node) -> OMEMOPQAuth:
    ns = Namespace.OMEMO_PQ
    pq_ik_n = node.getTag("pq-ik", namespace=ns)
    pq_sig_n = node.getTag("pq-sig", namespace=ns)
    ik_sig_n = node.getTag("ik-sig", namespace=ns)
    if pq_ik_n is None or pq_sig_n is None or ik_sig_n is None:
        raise MalformedStanzaError("incomplete pq-auth", node)
    pq_type = pq_ik_n.getAttr("type") or node.getAttr("type")
    if pq_type is not None and pq_type != "ML-DSA-87":
        raise MalformedStanzaError("unsupported pq-auth type", node)
    pq_ik = _b64(pq_ik_n, "pq-ik", node)
    pq_sig = _b64(pq_sig_n, "pq-sig", node)
    ik_sig = _b64(ik_sig_n, "ik-sig", node)
    if len(pq_ik) != 2592 or len(pq_sig) != 4627 or len(ik_sig) != 64:
        raise MalformedStanzaError("pq-auth field length mismatch", node)
    return OMEMOPQAuth(pq_ik=pq_ik, pq_sig=pq_sig, ik_sig=ik_sig)


def _parse_omemo_pq_message(stanza: Message) -> OMEMOPQMessage:
    # Every lookup is namespace-qualified: getTag() without a namespace
    # matches any, which would let a legacy OMEMO <encrypted> parse as PQ.
    ns = Namespace.OMEMO_PQ
    encrypted = stanza.getTag("encrypted", namespace=ns)
    if encrypted is None:
        raise MalformedStanzaError("No encrypted node found", stanza)
    header = encrypted.getTag("header", namespace=ns)
    if header is None:
        raise MalformedStanzaError("header node not found", stanza)
    try:
        sid = int(header.getAttr("sid"))
    except (TypeError, ValueError) as error:
        raise MalformedStanzaError("invalid sid", stanza) from error
    if not 0 < sid < 2**31:
        raise MalformedStanzaError("invalid sid", stanza)

    commit_node = encrypted.getTag("commit", namespace=ns) or header.getTag(
        "commit", namespace=ns
    )
    commit = _b64(commit_node, "commit", stanza) if commit_node is not None else None

    pq_auth = None
    auth_node = header.getTag("pq-auth", namespace=ns)
    if auth_node is not None:
        try:
            pq_auth = _parse_pq_auth(auth_node)
        except MalformedStanzaError as error:
            # Ratchet messages do not need handshake authentication.
            log.warning("Ignoring malformed PQ auth: %s", error)

    keys: dict[str, dict[int, tuple[bytes, bool]]] = {}
    entries: list[tuple[str, int, bytes, bool]] = []
    malformed_keys = 0
    for keys_node in header.getTags("keys", namespace=ns):
        jid_attr = keys_node.getAttr("jid")
        if jid_attr is None:
            continue
        jid = jid_attr.split("/", 1)[0]
        block = keys.setdefault(jid, {})
        candidate_count = 0
        for key_node in keys_node.iterTags("key", namespace=ns):
            try:
                rid = int(key_node.getAttr("rid"))
                if not 0 < rid < 2**31:
                    raise ValueError("invalid recipient device ID")
                data = b64decode(key_node.getData())
            except (TypeError, ValueError):
                malformed_keys += 1
                continue
            kex = _key_is_kex(key_node)
            block.setdefault(rid, (data, kex))
            entries.append((jid, rid, data, kex))
            candidate_count += 1
            if candidate_count == MAX_KEYS_PER_BLOCK:
                break

    if not entries:
        raise MalformedStanzaError("no keys found", stanza)
    if malformed_keys:
        log.warning("Ignored %s malformed PQ key entries", malformed_keys)

    payload = None
    payload_node = encrypted.getTag("payload", namespace=ns)
    if payload_node is not None:
        payload = _b64(payload_node, "payload", stanza)

    return OMEMOPQMessage(
        sid=sid,
        keys=keys,
        payload=payload,
        commit=commit,
        pq_auth=pq_auth,
        entries=tuple(entries),
    )


def _parse_bundle(item: Node | None, device_id: int) -> OMEMOPQBundle:
    if item is None:
        raise MalformedStanzaError("No item in node found", item)
    bundle = item.getTag("bundle", namespace=Namespace.OMEMO_PQ)
    if bundle is None:
        raise MalformedStanzaError("No bundle node found", item)

    def child(name: str) -> Node | None:
        return bundle.getTag(name, namespace=Namespace.OMEMO_PQ)

    spk_node = child("spk")
    spks_node = child("spks")
    ik_node = child("ik")
    if spk_node is None or spks_node is None or ik_node is None:
        raise MalformedStanzaError("incomplete EC bundle material", item)
    try:
        spk_id = int(spk_node.getAttr("id"))
    except Exception:
        raise MalformedStanzaError("invalid spk id", item)
    spk = {"id": spk_id, "key": _decode_ec_key(_b64(spk_node, "spk", item))}
    spk_signature = _b64(spks_node, "spks", item)
    ik = _decode_ec_key(_b64(ik_node, "ik", item))

    otpks = []
    prekeys = child("prekeys")
    if prekeys is not None:
        for pk in prekeys.getTags("pk", namespace=Namespace.OMEMO_PQ):
            try:
                pk_id = int(pk.getAttr("id"))
                key = _decode_ec_key(_b64(pk, "pk", item))
            except (TypeError, ValueError, MalformedStanzaError):
                continue
            if len(key) == 33 and key[0] == 0x05:
                otpks.append({"id": pk_id, "key": key, "sig": None})

    kem_spk_n = child("kem-spk")
    kem_spks_n = child("kem-spks")
    if kem_spk_n is None or kem_spks_n is None:
        raise MalformedStanzaError("missing kem-spk", item)
    if not _has_kem_type(kem_spk_n):
        raise MalformedStanzaError("unsupported kem-spk type", item)
    kem_bytes = _b64(kem_spk_n, "kem-spk", item)
    if not kem_bytes or kem_bytes[0] != 0x0A:
        raise MalformedStanzaError("kem-spk is not ML-KEM-1024 (0x0A)", item)
    try:
        kem_spk_id = int(kem_spk_n.getAttr("id"))
    except Exception:
        raise MalformedStanzaError("invalid kem-spk id", item)
    kem_spk = {
        "id": kem_spk_id,
        "key": kem_bytes,
        "sig": _b64(kem_spks_n, "kem-spks", item),
    }

    kem_otpks = []
    kem_prekeys = child("kem-prekeys")
    if kem_prekeys is not None:
        for pk in kem_prekeys.getTags("kem-pk", namespace=Namespace.OMEMO_PQ):
            if not _has_kem_type(pk):
                continue
            try:
                raw = _b64(pk, "kem-pk", item)
            except MalformedStanzaError:
                continue
            if len(raw) != 1569 or raw[0] != 0x0A:
                continue
            try:
                kid = int(pk.getAttr("id"))
            except Exception:
                continue
            sig_attr = pk.getAttr("sig")
            if sig_attr is None:
                continue
            try:
                sig = b64decode(sig_attr)
            except Exception:
                continue
            kem_otpks.append({"id": kid, "key": raw, "sig": sig})

    pq_ik_n = child("pq-ik")
    pq_sig_n = child("pq-sig")
    ik_sig_n = child("ik-sig")
    if pq_ik_n is None or pq_sig_n is None or ik_sig_n is None:
        raise MalformedStanzaError("missing hybrid identity elements", item)
    pq_type = pq_ik_n.getAttr("type")
    if pq_type is not None and pq_type != "ML-DSA-87":
        raise MalformedStanzaError("unsupported pq-ik type", item)
    pq_ik = _b64(pq_ik_n, "pq-ik", item)
    if len(pq_ik) != 2592:
        raise MalformedStanzaError("pq-ik wrong length", item)

    return OMEMOPQBundle(
        device_id=device_id,
        ik=ik,
        spk=spk,
        spk_signature=spk_signature,
        otpks=otpks,
        kem_spk=kem_spk,
        kem_otpks=kem_otpks,
        pq_ik=pq_ik,
        pq_sig=_b64(pq_sig_n, "pq-sig", item),
        ik_sig=_b64(ik_sig_n, "ik-sig", item),
    )


def _has_kem_type(node: Node) -> bool:
    # The algorithm is fixed; an absent type means ML-KEM-1024 (monocles
    # hasFixedAlgorithm).
    kem_type = node.getAttr("type")
    return kem_type is None or kem_type == "ML-KEM-1024"


def _decode_ec_key(raw: bytes) -> bytes:
    if len(raw) == 32:
        return b"\x05" + raw
    return raw


def _make_bundle(bundle: OMEMOPQBundle) -> Node:
    ns = Namespace.OMEMO_PQ
    node = Node("bundle", attrs={"xmlns": ns, "rev": "4"})

    def add_b64(tag: str, data: bytes, attrs: dict | None = None) -> None:
        child = node.addChild(tag, attrs=attrs or {})
        child.addData(b64encode(data))

    spk_key = bundle.spk["key"]
    if isinstance(spk_key, bytes) and len(spk_key) == 33 and spk_key[0] == 0x05:
        spk_wire = spk_key[1:]
    else:
        spk_wire = spk_key
    add_b64("spk", spk_wire, {"id": str(bundle.spk["id"])})
    add_b64("spks", bundle.spk_signature)
    ik_wire = (
        bundle.ik[1:] if len(bundle.ik) == 33 and bundle.ik[0] == 0x05 else bundle.ik
    )
    add_b64("ik", ik_wire)

    prekeys = node.addChild("prekeys")
    for pk in bundle.otpks:
        key = pk["key"]
        wire = key[1:] if len(key) == 33 and key[0] == 0x05 else key
        child = prekeys.addChild("pk", attrs={"id": str(pk["id"])})
        child.addData(b64encode(wire))

    add_b64("kem-spk", bundle.kem_spk["key"], {"id": str(bundle.kem_spk["id"])})
    kem_signature = bundle.kem_spk["sig"]
    assert isinstance(kem_signature, bytes)
    add_b64("kem-spks", kem_signature)
    kem_prekeys = node.addChild("kem-prekeys")
    for pk in bundle.kem_otpks:
        child = kem_prekeys.addChild(
            "kem-pk",
            attrs={"id": str(pk["id"]), "sig": b64encode(pk["sig"] or b"")},
        )
        child.addData(b64encode(pk["key"]))

    pq = node.addChild("pq-ik", attrs={"type": "ML-DSA-87"})
    pq.addData(b64encode(bundle.pq_ik))
    add_b64("pq-sig", bundle.pq_sig)
    add_b64("ik-sig", bundle.ik_sig)
    return node


def _make_devicelist(devicelist: Iterable[int] | None) -> Node:
    node = Node("devices", attrs={"xmlns": Namespace.OMEMO_PQ})
    for device in list(devicelist or [])[:MAX_DEVICES]:
        node.addChild("device", attrs={"id": str(device)})
    return node


def _parse_devicelist(item: Node) -> list[int]:
    list_node = item.getTag("devices", namespace=Namespace.OMEMO_PQ)
    if list_node is None:
        raise MalformedStanzaError("No devices node found", item)
    devices: dict[int, None] = {}
    for dn in list_node.iterTags("device", namespace=Namespace.OMEMO_PQ):
        _id = dn.getAttr("id")
        if _id is None or not (_id.isascii() and _id.isdigit()):
            continue
        digits = _id.lstrip("0")
        if not 1 <= len(digits) <= 10:
            continue
        device_id = int(digits)
        if device_id < 2**31:
            devices[device_id] = None
            if len(devices) == MAX_DEVICES:
                break
    return list(devices)


def create_omemo_pq_message(
    stanza: Message,
    omemo_message: OMEMOPQMessage,
    store_hint: bool = True,
    fallback_body: bool = True,
    node_whitelist: list[tuple[str, str | None]] | None = None,
) -> None:
    if node_whitelist is not None:
        cleanup_stanza(stanza, node_whitelist)  # type: ignore[arg-type]

    encrypted = Node("encrypted", attrs={"xmlns": Namespace.OMEMO_PQ})
    header = Node("header", attrs={"sid": str(omemo_message.sid)})

    def _bare(j: str) -> str:
        return j.split("/", 1)[0]

    for jid, device_keys in omemo_message.keys.items():
        keys_node = header.addChild("keys", attrs={"jid": _bare(jid)})
        for rid, (key, prekey) in device_keys.items():
            attrs: dict[str, str] = {"rid": str(rid)}
            if prekey:
                attrs["kex"] = "true"
            child = keys_node.addChild("key", attrs=attrs)
            child.addData(b64encode(key))

    if omemo_message.pq_auth is not None:
        auth = header.addChild("pq-auth")
        auth.addChild("pq-ik", attrs={"type": "ML-DSA-87"}).addData(
            b64encode(omemo_message.pq_auth.pq_ik)
        )
        auth.addChild("pq-sig").addData(b64encode(omemo_message.pq_auth.pq_sig))
        auth.addChild("ik-sig").addData(b64encode(omemo_message.pq_auth.ik_sig))

    encrypted.addChild(node=header)
    if omemo_message.payload is not None:
        encrypted.addChild("payload").addData(b64encode(omemo_message.payload))
    if omemo_message.commit is not None:
        encrypted.addChild("commit").addData(b64encode(omemo_message.commit))

    stanza.addChild(node=encrypted)
    stanza.addChild(
        node=Node(
            "encryption",
            attrs={
                "xmlns": Namespace.EME,
                "name": "PQ-OMEMO2",
                "namespace": Namespace.OMEMO_PQ,
            },
        )
    )
    # Monocles: metadata-only (chatstate / marker / receipt / reaction) has no
    # outer <body>; only content messages carry the EME fallback body.
    if fallback_body:
        stanza.setBody(
            "You received a message encrypted with PQ OMEMO2 "
            "but your client doesn't support it."
        )
    if store_hint and stanza.getTag("store", namespace=Namespace.HINTS) is None:
        stanza.addChild(node=Node("store", attrs={"xmlns": Namespace.HINTS}))


def get_key_transport_message(
    typ: Literal["chat", "groupchat"],
    jid: str,
    omemo_message: OMEMOPQMessage,
) -> Message:
    """Build a PQ heal / heartbeat / session-completion stanza (empty SCE).

    No outer EME fallback ``<body>``. ``<store>`` like monocles, so a heal
    reaches a peer that is offline; with no body it never becomes a bubble.
    """
    message = Message(typ=typ, to=jid)
    create_omemo_pq_message(message, omemo_message, fallback_body=False)
    return message
