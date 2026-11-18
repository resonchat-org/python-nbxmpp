# Intentional Mention Markup (XEP-0513)

This development implementation targets
[XEP-0513 0.1.1](https://xmpp.org/extensions/attic/xep-0513-0.1.1.html),
an experimental protocol. It does not parse or emit the incompatible 0.1.0
format. Application policy, discovery and notification UI belong to the client.

## API and Wire Format

`MessageProperties.mentions` contains `MentionsData`, or `None` when no mention
markup was present. `count` includes malformed wire entries and is useful for
local parsing/notification limits; it is not a server permission-form contract.
An empty parsed tuple is distinct from absent metadata.

`Mention` is immutable. An individual target is an `occupant_id`; groups use
`group`, with `uri` carrying the target URI for hats or custom types. `begin`
and `end` describe the containing XEP-0394 span, `language` its body language,
and `active` is the boolean modifier. There is no JID target, `noping` modifier,
server/space mention support or mention permission IQ API.

```python
from nbxmpp.modules.mentions import set_mentions
from nbxmpp.structs import Mention

set_mentions(stanza, [Mention(occupant_id="stable-id", begin=3, end=8)])
```

For a body of `Hi Alice`, this serializes as:

```xml
<markup xmlns='urn:xmpp:markup:0'>
  <span start='3' end='8'>
    <mention xmlns='urn:xmpp:mentions:0'
             type='urn:xmpp:mentions:0#occupant' target='stable-id'/>
  </span>
</markup>
```

Shared ranges use a single span with multiple mention children. Group targets
include channel, roles, plural affiliations (`#owners`, `#admins`, `#members`),
and hats. Unknown type URIs are retained but not interpreted by this library.
Individuals in one-to-one chats and rooms without occupant IDs are not defined
by this revision; clients must not manufacture a JID fallback.

`parse_mentions()` reads markup spans, validates required attributes and boolean
values, and ignores malformed/overlapping markup. Work is capped at 256 mention
elements and 1024 spans. `set_mentions()` constructs and validates the complete
replacement before changing the stanza. It rejects missing/out-of-body ranges
and partial span overlaps, and preserves unrelated XEP-0394 styles and blocks.

Wire ranges count Unicode code points in the original body. Use
`properties.bodies.get_mentions(properties.mentions, language_range)` alongside
`properties.bodies.get(language_range)` for coordinates after fallback removal.
Out-of-body or other-language mentions do not apply to the selected body.
Valid references whose ranges intersect removed fallback content can still be
inspected as range-less references; they cannot be serialized as a new mention
without a new range.

The dispatcher uses the same parser for live messages, carbons and MAM results,
after unwrapping and decryption. It does not infer identity from display names.

## Encryption and Verification

The OMEMO cleanup helper preserves all children matching an allowlist entry.
A client that permits external mention metadata must allowlist `markup` in
`urn:xmpp:markup:0`, not a direct `mention` element. That metadata is visible
and is not authenticated together with a body-only encrypted message. Disclosure
must remain an explicit client policy; this library does not grant consent.

Run `python -m unittest discover`. Tests cover the 0.1.1 wire shape, rejection
of the old shape, targets, active booleans, bounded parsing, shared/overlapping
spans, preservation of unrelated markup, atomic replacement, languages,
fallback ranges, and real live/carbon/MAM dispatch. No external server is used.
