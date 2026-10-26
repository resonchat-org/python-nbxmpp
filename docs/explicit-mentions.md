# Explicit Mentions (XEP-0513)

This implementation targets version 0.1.0 of
[XEP-0513](https://xmpp.org/extensions/xep-0513.html), an experimental protocol.
Application policy, recipient discovery, and notification UI remain the client's
responsibility.

## API

`MessageProperties.mentions` contains `MentionsData`, or `None` when no mention
elements were present. `MentionsData.count` is the original number of elements,
including malformed ones: filtering them must not bypass a room's count limit.
An empty parsed tuple is therefore distinct from absent metadata.

`Mention` is immutable and has exactly one target: `occupant_id`, `jid`, or
`group`. Ranges, language, group URI, `active`, and `noping` are separate from
that identity. Unsupported modifiers are retained rather than guessed.

`parse_mentions()` reads direct children in the mentions namespace.
`set_mentions()` validates the entire replacement before changing the stanza.
It rejects unsupported modifiers and partially overlapping ranges, but allows
identical ranges for several recipients. Parsing is limited to 256 elements;
oversized input retains its wire count but produces no actionable targets.
Invalid range hints do not erase otherwise valid targets.

```python
from nbxmpp.modules.mentions import set_mentions
from nbxmpp.structs import Mention

set_mentions(stanza, [Mention(occupant_id="stable-id", begin=3, end=8)])
```

Wire ranges use the original body. Use
`properties.bodies.get_mentions(properties.mentions, language_range)` alongside
`properties.bodies.get(language_range)` to obtain matching display coordinates
after fallback removal. Out-of-bounds ranges, other-language hints, and ranges
inside removed fallbacks become range-less references.

The dispatcher runs the same module after unwrapping live messages, carbons,
and MAM results, and after decryption. The protocol layer does not match names
or infer missing identities.

## Permissions

The `Mentions` module exposes `request_permissions(room_jid)` and
`set_permissions(room_jid, form)`, using the existing IQ task conventions.
Missing/invalid response forms and unexpected senders raise
`MalformedStanzaError`; stanza errors remain `StanzaError`.

`parse_permissions(form)` returns immutable `MentionPermissions`.
`allows(mention, sender_role, original_count)` checks the count and minimum role.
Role/affiliation targets use the `mentions#associations` permission. Unknown or
absent group permissions deny that group. Applications must authenticate room
broadcasts and merge partial forms before parsing a replacement policy.

## Encryption and Verification

The OMEMO cleanup helper preserves **all** children matching its allowlist, not
just the first. Adding mentions to an allowlist leaves them visible and does
not authenticate them with the encrypted body. Clients must make that policy
explicit; nbxmpp does not decide whether disclosure is acceptable.

Run `python -m unittest discover -s test`. Mention tests cover parser bounds,
malformed input, modifiers, language/fallback mapping, permission IQs, atomic
serialization, and actual dispatcher paths for live/carbon/MAM messages. The
OMEMO tests include repeated allowlisted elements. No external server is used.
